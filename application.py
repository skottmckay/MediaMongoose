"""Application workflows for the local media viewer."""
import dataclasses
import datetime as dt
import functools
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import collection_store
import capture_dates
import import_metadata
import import_service
import library
import media
import panorama
import places
import recycle
import rotate
import trim
from repo_modules import photo_id, video_convert

PREDEFINED_FIELDS = import_metadata.DESCRIPTIVE_FIELDS
USER_LOCKED = tuple(dict.fromkeys((*library.READONLY_FIELDS, *import_metadata.DATE_FIELDS, "date_history",
                                  *sorted(import_metadata.TECHNICAL_FIELDS | import_metadata.LEGACY_SOURCE_FIELDS))))
UNDO_LIMIT = 50


class NotFound(Exception):
    pass


class Forbidden(Exception):
    pass


class TrimRecoveryError(RuntimeError):
    def __init__(self, message, keep_tmp=False):
        super().__init__(message)
        self.keep_tmp = keep_tmp


def mutates_index(func):
    @functools.wraps(func)
    def wrapped(self, *args, **kwargs):
        with self.index.mutation():
            return func(self, *args, **kwargs)
    return wrapped


def requires(capability):
    def decorate(func):
        @functools.wraps(func)
        def wrapped(self, *args, **kwargs):
            self.require(capability)
            return func(self, *args, **kwargs)
        return wrapped
    return decorate


def trash_all(paths):
    """Move files to native Trash -> {path: error text} for those that could not be moved."""
    if not paths:
        return {}
    there = {p for p in paths if os.path.exists(p)}
    try:
        errors = recycle.trash(paths)
        return errors
    except Exception as e:
        print("Batch move to Trash failed; retrying remaining files individually: %s: %s"
              % (type(e).__name__, e), file=sys.stderr)
    errors = {}
    for path in paths:
        if path in there and not os.path.exists(path):
            continue  # the shell operation moved it
        try:
            failed = recycle.trash(path)
            if failed:
                errors[path] = failed[path]
        except Exception as e:
            errors[path] = "%s: %s" % (type(e).__name__, e)
    return errors


class App:
    def __init__(self, cfg):
        self.cfg = cfg
        self.index = library.Index(cfg)
        self.media = media.Media(cfg)
        self.store = collection_store.CollectionStore(cfg.collections_dir)
        self.scan_lock = threading.Lock()
        self.scan_thread = None
        self.rotate_lock = threading.Lock()
        self.trim_lock = threading.Lock()
        self.panorama_lock = threading.Lock()
        self.undo = []  # deletions and trims, oldest first; see _remember
        self.undo_lock = threading.Lock()
        self.import_lock = threading.Lock()
        self._imports = None

    @property
    def capabilities(self):
        standard = self.cfg.folder is None
        return {**dict.fromkeys(("edit_metadata", "change_date", "rotate", "trim", "panorama",
                                 "collections", "export"), standard),
                "delete": True, "undo": True, "import": standard and bool(self.cfg.root)}

    @property
    def imports(self):
        self.require("import")
        with self.import_lock:
            if self._imports is None:
                self._imports = import_service.ImportJobs(self)
            return self._imports

    def close(self):
        try:
            if self._imports is not None:
                self._imports.close()
            if self.scan_thread is not None:
                self.scan_thread.join()
        finally:
            self.media.close()

    @requires("import")
    def start_import(self, source):
        if self.scan_lock.locked() or self.index.progress["state"] != "ready":
            raise ValueError("Wait for the library scan to finish before importing.")
        return self.imports.start(source)

    def require(self, capability):
        if not self.capabilities[capability]:
            raise Forbidden("%s is unavailable%s." % (capability.replace("_", " ").capitalize(),
                                                      " in Preview" if self.cfg.folder is not None else ""))

    def collections(self):
        """The collections, in the order they are shown: by when their earliest photo was taken."""
        if not self.capabilities["collections"]:
            return []
        return self.store.list(self.index.first_taken, self.index.by_id)

    def start_scan(self):
        if not self.scan_lock.acquire(blocking=False):
            return False
        self.index.progress = {"state": "scanning", "done": 0, "total": 0}

        def run():
            try:
                self.index.scan()
                if self.capabilities["collections"]:
                    self.store.refresh()
            except Exception as e:
                self.index.progress = {"state": "error", "error": "%s: %s" % (type(e).__name__, e)}
            finally:
                self.scan_lock.release()

        self.scan_thread = threading.Thread(target=run, name="library-scan", daemon=True)
        self.scan_thread.start()
        return True

    def item(self, key):
        item = self.index.get(key)
        if not item:
            raise NotFound("no such item")
        return item

    @requires("collections")
    def ids_for(self, items):
        """Photo ids for the items, creating sidecars (and so reading the files) where they are missing."""
        with ThreadPoolExecutor(4) as pool:
            return list(pool.map(lambda i: str(self.index.ensure_sidecar(i)["id"]), items))

    @staticmethod
    def row(i):
        flags = (1 if i.sidecar else 0) | (2 if not i.local else 0) | (4 if i.inferred else 0)
        return [i.key, i.date.isoformat(timespec="seconds"), 1 if i.kind == "video" else 0, i.root_index, flags,
                i.version]

    def listing(self, cid=None):
        cfg_roots = [r.name for r in self.cfg.roots]
        out = {"roots": cfg_roots, "collection": None}
        if cid:
            self.require("collections")
            coll = self.store.get(cid)
            if not coll:
                raise NotFound("no such collection")
            items, missing = self.index.resolve_ids(coll["items"])
            out["collection"] = {"id": cid, "name": coll["name"], "description": coll.get("description", ""),
                                 "count": len(items), "missing": missing}
        else:
            items = self.index.items
        out["items"] = [self.row(i) for i in items]
        return out

    def detail(self, key):
        item = self.item(key)
        item.availability = library.availability(item.path)
        item.local = item.availability == "local"
        meta = library.read_sidecar(item.sidecar) \
            if item.sidecar and library.can_read_sidecar(item.sidecar) else None
        if meta is not None:
            meta = places.normalize_metadata(meta, fill_place=False)
        location = meta.get("location") if meta else None
        embedded = {}
        if item.local:
            if item.kind == "image":
                probe = library.probe_image(item.path, include_details=True)
                embedded = probe.get("details", {})
                if probe["description"]:
                    embedded["description"] = probe["description"]
                if meta is None:
                    location = probe["location"]
            elif meta is None:
                location = library.probe_video(item.path, self.index.ffprobe)["location"]
        place = meta.get("place") if meta else None
        place = place.strip() if isinstance(place, str) else None
        if not place and places.valid_location(location):
            place = places.describe(location["lat"], location["lon"])
        return {"key": item.key, "root": item.root, "rel": item.rel, "path": item.path, "kind": item.kind,
                "size": item.size, "date": item.date.isoformat(timespec="seconds"),
                "date_source": item.date_source, "inferred": item.inferred, "local": item.local,
                "meta": meta, "embedded": embedded, "location": location, "place": place, "id": item.id,
                "availability": item.availability,
                "collections": self.store.containing(item.id) if item.id and self.capabilities["collections"] else [],
                "readonly": list(USER_LOCKED) if self.capabilities["edit_metadata"]
                            else sorted(set(USER_LOCKED) | set(meta or {}))}

    def fields(self):
        seen = self.index.fields_seen()
        names = set(PREDEFINED_FIELDS) | set(USER_LOCKED)
        return {"predefined": [{"name": n} for n in PREDEFINED_FIELDS],
                "seen": [{"name": n, "count": c} for n, c in sorted(seen.items()) if n not in names],
                "readonly": list(USER_LOCKED)}

    @requires("edit_metadata")
    def update_meta(self, key, changes, remove):
        item = self.item(key)
        if not isinstance(changes, dict) or not isinstance(remove, list):
            raise ValueError("expected {set: {...}, remove: [...]}")
        self.index.update_meta(item, changes, remove, locked=USER_LOCKED)
        return self.detail(key)

    # ---- capture date ----

    @staticmethod
    def _capture_date(value):
        if not isinstance(value, str) or not re.fullmatch(
                r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)?", value):
            raise ValueError("Enter a full capture date and time: YYYY-MM-DDTHH:MM:SS, optionally with +/-HH:MM.")
        when = library.fo.parse_capture_datetime(value)
        if not library.valid_date(when):
            raise ValueError("The capture year must be between %d and %d."
                             % (library.fo.MIN_YEAR, dt.date.today().year + 1))
        return when

    def _date_target(self, item, when):
        folder, name = os.path.split(item.rel)
        parts = folder.split(os.sep) if folder else []
        organized = (len(parts) >= 2 and re.fullmatch(r"\d{4}", parts[-2]) is not None
                     and re.fullmatch(r"0[1-9]|1[0-2]", parts[-1]) is not None)
        if organized:
            parts[-2:] = [when.strftime("%Y"), when.strftime("%m")]
            folder = os.path.join(*parts)
        prefix = library.NAME_DATETIME.match(name)
        if prefix:
            try:
                valid_prefix = library.valid_date(dt.datetime(*map(int, prefix.groups())))
            except ValueError:
                valid_prefix = False
            if not valid_prefix:
                prefix = None
        if prefix:
            name = when.strftime("%Y%m%d-%H%M%S") + name[prefix.end():]
        rel = os.path.join(folder, name)
        path = os.path.join(self.cfg.roots[item.root_index].path, rel)
        if path == item.path:
            sidecar = item.sidecar_target
        elif os.path.basename(item.sidecar_target).lower() == os.path.basename(item.path).lower() + ".json":
            sidecar = path + ".json"
        else:
            directory = os.path.dirname(path)
            names = os.listdir(directory) if os.path.isdir(directory) else []
            media_names = [n for n in names if library.kind_of(n) and os.path.join(directory, n) != item.path]
            if name not in media_names:
                media_names.append(name)
            sidecar = os.path.join(directory, library.pick_sidecars(names, media_names)[name][1])
        new = dataclasses.replace(item, key=library.item_key(item.root, rel), rel=rel, path=path,
                                  sidecar=sidecar, sidecar_target=sidecar)
        return new, bool(organized), bool(prefix)

    @requires("change_date")
    def date_options(self, key, value=None):
        item = self.item(key)
        when = item.date if value is None else self._capture_date(value)
        new, organized, prefixed = self._date_target(item, when)
        result = {"date": when.isoformat(timespec="seconds"), "rel": new.rel,
                  "organized": organized, "prefixed": prefixed}
        if value is None:
            data = library.read_sidecar(item.sidecar) if item.sidecar and library.can_read_sidecar(item.sidecar) else {}
            original = library.sidecar_date({"date_taken": (data or {}).get("original_date_taken")})
            embedded = None
            if (original is None or original.tzinfo is None) and library.is_local(item.path):
                if item.kind == "image":
                    embedded = library.probe_image(item.path)["taken"]
                else:
                    found = library.fo.resolve_video_time(library.probe_video(item.path, self.index.ffprobe)["tags"])
                    embedded = found[0] if found else None
                if original is None:
                    original = embedded
                elif (embedded and embedded.tzinfo and
                      library.fo.capture_clock(embedded) == library.fo.capture_clock(original)):
                    original = original.replace(tzinfo=embedded.tzinfo)
            if original and original.tzinfo is None:
                evidence = {**(data or {}), "date_taken": original.isoformat(), "date_source": "sidecar"}
                decision = capture_dates.choose_date(evidence, item.kind, embedded=original, fresh=True)
                if decision["status"] == "candidate":
                    original = capture_dates.parse_date(decision["date"])
            result["original"] = original.isoformat(timespec="seconds") if library.valid_date(original) else None
        return result

    @staticmethod
    def _check_date_target(old, new, data=None):
        if data is not None and import_metadata.archive_relocation_blocked(data, old.path, new.path):
            raise ValueError("Cannot move media with a separate track archive to another month while changing its date.")
        for source, target in ((old.path, new.path), (old.sidecar_target, new.sidecar_target)):
            if os.path.normcase(source) != os.path.normcase(target) and os.path.lexists(target):
                raise ValueError("Cannot change the date: %s already exists." % target)

    @staticmethod
    def _move_date_file(source, target):
        if os.path.lexists(target):
            raise FileExistsError("Cannot move to an existing file: %s" % target)
        if sys.platform == "win32":
            os.rename(source, target)
        else:
            # link() refuses an existing destination, unlike POSIX rename().
            os.link(source, target)
            try:
                os.unlink(source)
            except OSError:
                os.unlink(target)
                raise

    def _save_date(self, old, new, data, before):
        self._check_date_target(old, new, before)
        os.makedirs(os.path.dirname(new.path), exist_ok=True)
        moved, written = [], False
        try:
            for source, target in ((old.path, new.path), (old.sidecar_target, new.sidecar_target)):
                if os.path.normcase(source) != os.path.normcase(target):
                    self._move_date_file(source, target)
                    moved.append((source, target))
            self._write_date_meta(new.sidecar_target, data)
            written = True
            self.index.replace(old, new, data)
        except (OSError, ValueError, KeyError, TypeError) as error:
            recovery = []
            if written:
                try:
                    self._write_date_meta(new.sidecar_target, before)
                except OSError as e:
                    recovery.append("restore metadata at %s: %s" % (new.sidecar_target, e))
            for source, target in reversed(moved):
                try:
                    self._move_date_file(target, source)
                except OSError as e:
                    recovery.append("restore %s: %s" % (source, e))
            if recovery:
                raise RuntimeError("Date change failed: %s; recovery failed: %s"
                                   % (error, "; ".join(recovery))) from error
            raise

    @staticmethod
    def _write_date_meta(path, data):
        for attempt in range(3):
            try:
                library.write_json(path, data)
                return
            except PermissionError as error:
                if attempt == 2:
                    raise
                print("Permission error writing date metadata %s; retry %d/2: %s"
                      % (path, attempt + 1, error), file=sys.stderr, flush=True)
                time.sleep(attempt + 1)

    @requires("change_date")
    @mutates_index
    def change_date(self, key, value, *, source="manual", timezone_source=None, record_undo=True):
        when = self._capture_date(value)
        item = self.item(key)
        if not library.is_local(item.path):
            raise ValueError("Open this online-only or provider-unknown item before changing its date.")
        new, _, _ = self._date_target(item, when)
        self._check_date_target(item, new)
        if when.isoformat(timespec="seconds") == item.date.isoformat(timespec="seconds") and new.path == item.path:
            return {"key": key, "date": when.isoformat(timespec="seconds"), "undo": self.undo_state(), "changed": False}
        before = dict(self.index.ensure_sidecar(item))
        history = before.get("date_history", [])
        previous = before.get("previous_names", [])
        if (not isinstance(history, list) or not isinstance(previous, list)
                or not all(isinstance(name, str) for name in previous)):
            raise ValueError("The date_history and previous_names metadata must be lists.")
        data = {**before, "title": before.get("title", item.title), "file": os.path.basename(new.path),
                "date_taken": when.isoformat(timespec="seconds"), "date_source": source,
                "date_history": history + [{"date_taken": before.get("date_taken", item.date.isoformat(timespec="seconds")),
                                            "date_source": before.get("date_source", item.date_source),
                                            "file": item.rel,
                                            "date_timezone_source": before.get("date_timezone_source")}]}
        if when.tzinfo:
            data["date_timezone_source"] = timezone_source or "manual"
        else:
            data.pop("date_timezone_source", None)
        if before.get("metadata_version") != 1 and os.path.basename(new.path) != os.path.basename(item.path):
            data["previous_names"] = list(dict.fromkeys(previous + [os.path.basename(item.path)]))
        old = dataclasses.replace(item)
        self._save_date(item, new, data, before)
        if record_undo:
            self._remember(None, time.time(), dates=[{"old": old, "new": new, "sidecar": before, "date": data["date_taken"]}])
        return {"key": new.key, "date": data["date_taken"], "undo": self.undo_state(), "changed": True}

    def _undo_date(self, record):
        old, new = record["old"], record["new"]
        current = self.item(new.key)
        data = library.read_sidecar(current.sidecar)
        if (current.path != new.path or current.id != new.id or not data
                or data.get("date_taken") != record["date"]):
            raise ValueError("This item's date or identity changed since the correction.")
        if not library.is_local(current.path):
            raise ValueError("Open this online-only item before undoing its date correction.")
        before = dict(data)
        for field in ("date_taken", "date_source", "file", "date_history", "previous_names", "date_timezone_source"):
            if field in record["sidecar"]:
                data[field] = record["sidecar"][field]
            else:
                data.pop(field, None)
        data.setdefault("date_taken", old.date.isoformat(timespec="seconds"))
        data.setdefault("date_source", old.date_source)
        data.setdefault("file", os.path.basename(old.path))
        target = dataclasses.replace(current, key=old.key, path=old.path, rel=old.rel,
                                     sidecar=old.sidecar_target, sidecar_target=old.sidecar_target)
        self._save_date(current, target, data, before)
        return target.key

    @mutates_index
    def delete(self, keys, group=None):
        """Moves photos (and their metadata files) to the Recycle Bin. Deletions given the same `group` can be undone together."""
        started = time.time()
        deleted, errors, photos, found = [], [], [], []
        for key in keys:
            item = self.index.get(key)
            if item:
                try:
                    self.index.hydrate_sidecar_for_open(item)
                except ValueError as e:
                    errors.append({"key": key, "error": str(e)})
                else:
                    found.append(item)
            else:
                errors.append({"key": key, "error": "no such item"})
        photo_errors = trash_all([i.path for i in found])
        sidecars = {i.key: i.sidecar for i in found  # only once the photo itself has gone
                    if i.path not in photo_errors and i.sidecar and os.path.exists(i.sidecar)}
        sidecar_errors = trash_all(list(sidecars.values()))
        for item in found:
            if item.path in photo_errors:
                errors.append({"key": item.key, "error": photo_errors[item.path]})
                continue
            trashed, sidecar = [item.path], sidecars.get(item.key)
            if sidecar in sidecar_errors:  # the photo is gone even if its metadata file could not be moved
                errors.append({"key": item.key, "error": sidecar_errors[sidecar]})
            elif sidecar:
                trashed.append(sidecar)
            deleted.append(item.key)
            photos.append({"item": item, "files": trashed})
        self.index.remove(deleted)
        orphaned = {p["item"].id for p in photos if p["item"].id and p["item"].id not in self.index.by_id}
        memberships = []
        try:
            if self.capabilities["collections"]:
                for cid in self.store.affected(orphaned):
                    try:
                        record = self.store.detach(cid, orphaned)
                        if record["items"]:
                            memberships.append(record)
                    except (OSError, collection_store.CollectionError) as e:
                        errors.append({"collection": cid, "error": "Photos deleted, but collection cleanup failed: %s" % e})
        finally:
            self._remember(group, started, photos=photos, memberships=memberships)
        return {"deleted": deleted, "errors": errors, "undo": self.undo_state()}

    # ---- undo ----

    def _remember(self, group, started, photos=(), collections=(), trims=(), memberships=(), dates=()):
        """Records deletions, trims and date corrections for Undo, joining the latest matching group.
        Trims and date corrections retain the old/new items and previous sidecar data."""
        if not photos and not collections and not trims and not memberships and not dates:
            return
        with self.undo_lock:
            last = self.undo[-1] if self.undo else None
            if last is None or group is None or last["group"] != group:
                last = {"group": group, "since": started, "photos": [], "collections": [], "trims": [],
                        "memberships": [], "dates": []}
                self.undo.append(last)
                del self.undo[:-UNDO_LIMIT]
            last["since"] = min(last["since"], started)
            last["photos"] += photos
            last["collections"] += collections
            last["trims"] += trims
            last["memberships"] += memberships
            last["dates"] += dates

    @staticmethod
    def _undo_label(batch):
        if batch["dates"]:
            return "Changed date of “%s”" % os.path.basename(batch["dates"][0]["old"].path)
        if batch["trims"]:
            return "Trimmed “%s”" % os.path.basename(batch["trims"][0]["old"].path)
        parts = []
        if batch["collections"]:
            n = len(batch["collections"])
            parts.append("the collection “%s”" % batch["collections"][0]["name"] if n == 1 else "%d collections" % n)
        if batch["photos"]:
            n = len(batch["photos"])
            parts.append("“%s”" % os.path.basename(batch["photos"][0]["files"][0]) if n == 1 else "%d photos" % n)
        return "Deleted " + " and ".join(parts)

    def undo_state(self):
        """What Undo would bring back ({label, count: how many changes can be undone}), or None."""
        with self.undo_lock:
            return {"label": self._undo_label(self.undo[-1]), "count": len(self.undo)} if self.undo else None

    @mutates_index
    def undo_last(self):
        """Takes the latest deletion (or trimmed original) out of the Recycle Bin again. What could not be put back is
        reported, not retried."""
        with self.undo_lock:
            if not self.undo:
                raise NotFound("nothing to undo")
            latest = self.undo[-1]
            if latest["dates"]:
                self.require("change_date")
            if latest["trims"]:
                self.require("trim")
            if latest["collections"] or latest["memberships"]:
                self.require("collections")
            batch = self.undo.pop()
        if batch["dates"]:
            try:
                restored = [self._undo_date(record) for record in reversed(batch["dates"])]
            except (OSError, ValueError, NotFound, RuntimeError):
                with self.undo_lock:
                    self.undo.append(batch)
                raise
            return {"label": self._undo_label(batch), "errors": [], "undo": self.undo_state(),
                    "restored": {"photos": restored, "collections": []}}
        asides = []
        try:
            for t in batch["trims"]:
                asides.append(self._set_aside(t))
        except OSError as e:
            for t, aside in zip(batch["trims"], asides):
                if aside:
                    os.replace(aside, t["new"].path)
            with self.undo_lock:
                self.undo.append(batch)
            raise ValueError("the trim cannot be undone while the trimmed video is in use: %s" % e) from None
        files = [f for p in batch["photos"] for f in p["files"]] + [c["path"] for c in batch["collections"]]
        outcome = recycle.restore(files + [t["old"].path for t in batch["trims"]], batch["since"])
        errors, back, collections = [], [], []
        for p in batch["photos"]:
            media, *sidecars = p["files"]
            name = os.path.basename(media)
            if outcome[media]:
                errors.append("%s: %s" % (name, outcome[media]))
                continue
            for sidecar in sidecars:
                if outcome[sidecar]:
                    errors.append("%s: its metadata file is not back: %s" % (name, outcome[sidecar]))
                    p["item"].sidecar = None
            back.append(p["item"])
        self.index.add(back)
        untrimmed = []
        for t, aside in zip(batch["trims"], asides):
            back_in_place, error = self._untrim(t, outcome[t["old"].path], aside)
            if back_in_place:
                untrimmed.append(t["old"].key)
            if error:
                errors.append(error)
        for c in batch["collections"]:
            if outcome[c["path"]]:
                errors.append("the collection “%s”: %s" % (c["name"], outcome[c["path"]]))
            else:
                collections.append(c["id"])
        if collections:
            self.store.refresh()
        for record in reversed(batch["memberships"]):
            if not any(member["id"] in self.index.by_id for member in record["items"]):
                continue
            try:
                self.store.restore_memberships(record, self.index.by_id)
            except (OSError, collection_store.CollectionError) as e:
                errors.append("collection membership in %s: %s" % (record["id"], e))
        for cid in collections:
            self.collection_edited(cid)
        return {"label": self._undo_label(batch), "errors": errors, "undo": self.undo_state(),
                "restored": {"photos": [i.key for i in back] + untrimmed, "collections": collections}}

    @staticmethod
    def _set_aside(t):
        """Moves a trimmed video out of the way when its original goes back to the same path; returns where to."""
        new, old = t["new"], t["old"]
        if os.path.normcase(new.path) != os.path.normcase(old.path) or not os.path.exists(new.path):
            return None
        aside = "%s.%s.untrim" % (new.path, uuid.uuid4().hex[:8])
        os.replace(new.path, aside)
        return aside

    def _untrim(self, t, failed, aside):
        """Finishes undoing a trim once its original is back from the Recycle Bin (or `failed` says why not): the
        trimmed video is deleted and the sidecar describes the original again. Returns (done, error or None)."""
        old, new = t["old"], t["new"]
        name = os.path.basename(old.path)
        if failed:
            if aside:
                os.replace(aside, new.path)
            return False, "%s: %s" % (name, failed)
        error = None
        doomed = aside if os.path.normcase(new.path) == os.path.normcase(old.path) else new.path
        try:
            if doomed:
                os.remove(doomed)
        except FileNotFoundError:
            pass
        except OSError as e:
            error = "%s fully: the trimmed copy %s could not be deleted: %s" % (name, os.path.basename(new.path), e)
        data = library.read_sidecar(new.sidecar_target)
        if data:
            data["file"] = name
            data.pop("trimmed_from", None)
            if "trimmed_from" in t["sidecar"]:
                data["trimmed_from"] = t["sidecar"]["trimmed_from"]
        else:
            data = t["sidecar"]
        library.write_json(old.sidecar_target, data)
        if os.path.normcase(new.sidecar_target) != os.path.normcase(old.sidecar_target):
            try:
                os.remove(new.sidecar_target)
            except FileNotFoundError:
                pass
        self.index.replace(new, old, data)
        return True, error

    @requires("rotate")
    @mutates_index
    def rotate(self, key):
        """Turns media clockwise, losslessly in the file where supported, otherwise in its sidecar."""
        item = self.item(key)
        with self.rotate_lock:
            local = library.is_local(item.path)
            if item.kind == "video":
                if not (self.media.ffmpeg and self.media.ffprobe):
                    raise ValueError("video rotation needs ffmpeg and ffprobe (see README.md)")
                if not local and not item.id:
                    raise ValueError("Open this online-only video first to download it and create its identity before rotating.")
                if local:
                    self.index.ensure_sidecar(item)  # preserve the identity of the original bytes before remuxing
            if item.date_source == "mtime" and not item.sidecar:
                self.index.ensure_sidecar(item)  # the modified time is this file's only date, and rewriting changes it
            in_file = False
            if local:
                try:
                    if item.kind == "video":
                        rotate.rotate_video(item.path, self.media.ffmpeg, self.media.ffprobe)
                    else:
                        rotate.rotate_file(item.path)
                    in_file = True
                except rotate.Unsupported:
                    pass
            if not in_file:
                self.index.update_meta(item, {"rotation": (item.rotation + 90) % 360})
            self.index.restat(item)
        return {"key": key, "v": item.version, "in_file": in_file, "rotation": item.rotation, "row": self.row(item)}

    @requires("trim")
    def trim(self, key, start, end):
        """Keeps only the part of a video from `start` to `end` (as trim.parse_time reads them; no end is the end of
        the video). The part is copied into a file of the same name, starting at the key frame at or before
        `start`, or else encoded again exactly as <stem>.mp4 (see trim.py); the original goes to the Recycle Bin,
        where Undo takes it back from. The sidecar keeps the id, date and collections, names the file and records
        the original as 'trimmed_from': {"file", "sha256", "start", "end"}, the part kept; trimming again keeps the
        first original and counts its times from it."""
        item = self.item(key)
        if item.kind != "video":
            raise ValueError("only videos can be trimmed")
        start, end = trim.parse_time(start), trim.parse_time(end)
        ffmpeg, ffprobe = self.media.ffmpeg, self.media.ffprobe
        if not (ffmpeg and ffprobe):
            raise ValueError("trimming needs ffmpeg and ffprobe (see README.md)")
        with self.trim_lock:
            if self.index.get(key) is not item:
                raise ValueError("this video was just changed; try again")
            if library.availability(item.path) != "local":
                raise ValueError("Open this online-only or provider-unknown video first to download it before trimming.")
            folder, name = os.path.split(item.path)
            mp4_name = video_convert.mp4_name(name)
            mp4_path = os.path.join(folder, mp4_name)
            mp4_free = os.path.normcase(mp4_path) == os.path.normcase(item.path) or not os.path.exists(mp4_path)
            found, start, end, copy_from = trim.measure(item.path, start, end, ffprobe)
            if copy_from is None and not mp4_free:
                raise ValueError("%s already exists in that folder" % mp4_name)
            before = dict(self.index.ensure_sidecar(item))  # its id is the original's, so collections keep it
            stat = os.stat(item.path)
            stamp = (stat.st_size, stat.st_mtime_ns)
            tmp = "%s.%s.tmp" % (item.path, uuid.uuid4().hex[:8])
            keep_tmp = False
            previous = before.get("trimmed_from")
            try:
                try:
                    start, copied = trim.cut(item.path, tmp, found, start, end, copy_from, ffmpeg, ffprobe,
                                             encode=mp4_free)
                except trim.TrimError as e:
                    if mp4_free:
                        raise
                    raise ValueError("%s; it cannot be encoded again instead, as %s already exists in that folder"
                                     % (e, mp4_name)) from None
                new_name = name if copied else mp4_name
                new_path = os.path.join(folder, new_name)
                digest = previous["sha256"] if previous else photo_id.file_digest(item.path)
                with self.index.mutation():
                    current = self.index.get(key)
                    if (current is None or current.path != item.path or current.id != item.id
                            or current.sidecar_target != item.sidecar_target):
                        raise ValueError("this video was just changed; try again")
                    item = current
                    stat = os.stat(item.path)
                    if (stat.st_size, stat.st_mtime_ns) != stamp:
                        raise ValueError("this video changed while trimming; try again")
                    if os.path.normcase(new_path) != os.path.normcase(item.path) and os.path.exists(new_path):
                        raise ValueError("%s already exists in that folder" % new_name)
                    data = library.read_sidecar(item.sidecar_target)
                    if data is None:
                        raise ValueError("the video's metadata could not be read; try again")
                    if data.get("trimmed_from") != previous:
                        raise ValueError("the video's trim history changed while trimming; try again")
                    original_data = dict(data)
                    offset = previous["start"] if previous else 0
                    data["file"] = new_name
                    data["trimmed_from"] = {"file": previous["file"] if previous else name, "sha256": digest,
                                            "start": round(offset + start, 3), "end": round(offset + end, 3)}
                    sidecar = item.sidecar_target
                    if os.path.basename(sidecar).lower() == (name + ".json").lower():
                        sidecar = os.path.join(folder, new_name + ".json")
                    if (os.path.normcase(sidecar) != os.path.normcase(item.sidecar_target)
                            and os.path.exists(sidecar)):
                        raise ValueError("%s already exists in that folder" % os.path.basename(sidecar))
                    rel = os.path.join(os.path.dirname(item.rel), new_name)
                    new = dataclasses.replace(item, key=library.item_key(item.root, rel), rel=rel, path=new_path,
                                              sidecar=sidecar, sidecar_target=sidecar)
                    self._publish_trim(item, new, tmp, data, original_data, before)
            except TrimRecoveryError as e:
                keep_tmp = e.keep_tmp
                raise
            finally:
                if not keep_tmp and os.path.exists(tmp):
                    os.remove(tmp)
        return {"old": key, "key": new.key, "row": self.row(new), "start": start, "end": end, "copied": copied,
                "undo": self.undo_state()}

    def _publish_trim(self, old, new, tmp, data, original_data, before):
        started = time.time()
        try:
            failures = recycle.trash(old.path)
            if failures:
                raise OSError(failures[old.path])
        except OSError as e:
            raise ValueError("%s could not be moved to Trash (is it open in another program?): %s"
                             % (os.path.basename(old.path), e)) from None
        published = sidecar_written = False
        try:
            os.replace(tmp, new.path)
            published = True
            library.write_json(new.sidecar_target, data)
            sidecar_written = True
            if os.path.normcase(new.sidecar_target) != os.path.normcase(old.sidecar_target):
                os.remove(old.sidecar_target)
            self.index.replace(old, new, data)
            self._remember(None, started, trims=[{"old": old, "new": new, "sidecar": before}])
        except Exception as error:
            aside = "%s.%s.trim-recovery" % (new.path, uuid.uuid4().hex[:8])
            saved_copy = False
            try:
                if published:
                    os.replace(new.path, aside)
                    saved_copy = True
                failure = recycle.restore([old.path], started)[old.path]
                if failure:
                    raise OSError("the original could not be restored from the Recycle Bin: %s" % failure)
                if sidecar_written:
                    library.write_json(old.sidecar_target, original_data)
                    if os.path.normcase(new.sidecar_target) != os.path.normcase(old.sidecar_target):
                        os.remove(new.sidecar_target)
                self.index.replace(new, old, original_data)
                if saved_copy:
                    os.remove(aside)
                    saved_copy = False
            except Exception as recovery_error:
                location = aside if saved_copy else new.path if published else tmp
                if saved_copy and not os.path.exists(new.path):
                    try:
                        os.replace(aside, new.path)
                        location = new.path
                    except OSError as move_error:
                        recovery_error = "%s; could not move the trimmed copy: %s" % (recovery_error, move_error)
                keep_tmp = not published and os.path.exists(tmp)
                suffix = "; the trimmed copy is at %s" % location if os.path.exists(location) else ""
                raise TrimRecoveryError("trim failed: %s; recovery failed: %s%s"
                                        % (error, recovery_error, suffix), keep_tmp=keep_tmp) from error
            raise

    @requires("panorama")
    def create_panorama(self, keys, cid=None):
        if not isinstance(keys, list) or any(not isinstance(key, str) for key in keys):
            raise ValueError("expected a list of photo keys")
        items = panorama.selection([self.item(key) for key in keys])
        if cid and not self.store.get(cid):
            raise NotFound("no such collection")
        if not self.panorama_lock.acquire(blocking=False):
            raise ValueError("A panorama is already being created; wait for it to finish.")
        try:
            originals, stamps = [], []
            for item in items:
                if library.availability(item.path) != "local":
                    raise ValueError("Open this online-only or provider-unknown photo first to download it "
                                     "before creating a panorama: %s" % os.path.basename(item.path))
                paths = [item.path] + ([item.sidecar] if item.sidecar else [])
                stamps.extend((path, os.stat(path)) for path in paths)
                data = library.read_sidecar(item.sidecar) if item.sidecar else self.index.build_sidecar(item)
                if data is None:
                    raise ValueError("Could not read the metadata for %s" % os.path.basename(item.path))
                originals.append(data)
            snapshots = [dataclasses.replace(item) for item in items]
            os.makedirs(self.cfg.temp_dir, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="mediaview-panorama-", dir=self.cfg.temp_dir) as work:
                output = panorama.stitch(snapshots, work)
                digest = photo_id.file_digest(output)
                first = snapshots[0]
                name = "%s.%s.jpg" % (first.date.strftime("%Y%m%d-%H%M%S"), photo_id.photo_id(digest))
                path = os.path.join(os.path.dirname(first.path), name)
                sidecar = os.path.splitext(path)[0] + ".json"
                data = panorama.metadata(snapshots, originals, digest, name)
                panorama.verify_capture(output, data)
                prepared_sidecar = os.path.join(work, "panorama.json")
                library.write_json(prepared_sidecar, data)
                rel = os.path.join(os.path.dirname(first.rel), name)
                new = dataclasses.replace(first, key=library.item_key(first.root, rel), rel=rel, path=path,
                                          sidecar=sidecar, sidecar_target=sidecar, id=data["id"], title=data["title"],
                                          keys=tuple(sorted(data)), rotation=0)
                created, indexed = [], False
                # Keep rescans and viewer edits from racing the short publication step, not the lengthy stitch.
                with self.index.mutation(), self.rotate_lock, self.index.lock:
                    for snapshot in snapshots:
                        current = self.index.get(snapshot.key)
                        if (current is None
                                or (current.path, current.sidecar, current.sidecar_target, current.id,
                                    current.date, current.rotation)
                                != (snapshot.path, snapshot.sidecar, snapshot.sidecar_target, snapshot.id,
                                    snapshot.date, snapshot.rotation)):
                            raise ValueError("A selected photo changed while stitching; select the photos again.")
                    for original_path, before in stamps:
                        after = os.stat(original_path)
                        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                            raise ValueError("A selected photo or its metadata changed while stitching; try again.")
                    try:
                        panorama.publish(prepared_sidecar, sidecar, created)
                        panorama.publish(output, path, created)
                        if self.index.add([new]) != [new]:
                            raise RuntimeError("Could not add the panorama to the index.")
                        indexed = True
                        if cid:
                            self.store.add(cid, [new.id])
                    except Exception:
                        if indexed:
                            self.index.remove([new.key])
                        for published in reversed(created):
                            os.remove(published)
                        raise
            return {"key": new.key, "row": self.row(new)}
        finally:
            self.panorama_lock.release()

    # ---- collections ----

    def _missing_members(self):
        if self.scan_lock.locked() or self.index.progress["state"] != "ready":
            raise ValueError("Wait for the scan to finish before checking missing members")
        if self.index.missing_roots or any(not os.path.isdir(r.path) for r in self.cfg.roots):
            raise ValueError("All media roots must be available; reconnect them and Rescan first")
        self.store.refresh()
        snapshots, missing = [], []
        for summary in self.store.list():
            coll = self.store.get(summary["id"])
            if coll is None:
                raise ValueError("A collection changed; preview the cleanup again")
            snapshots.append(coll)
            ids = [photo for photo in coll["items"] if photo not in self.index.by_id]
            if ids:
                missing.append({"id": summary["id"], "name": coll["name"], "items": ids})
        revision = hashlib.sha256(json.dumps([self.index.generation, snapshots], sort_keys=True).encode()).hexdigest()
        return {"collections": missing, "revision": revision}

    @requires("collections")
    def missing_members(self):
        with self.index.mutation_lock, self.store.lock:
            return self._missing_members()

    @requires("collections")
    @mutates_index
    def prune_missing_members(self, revision):
        with self.store.lock:
            preview = self._missing_members()
            if not isinstance(revision, str) or revision != preview["revision"]:
                raise ValueError("The library or collections changed; preview the cleanup again")
            backup = None
            removed, changed, errors = 0, 0, []
            if preview["collections"]:
                backup = os.path.join(self.cfg.collections_dir, "_backups", uuid.uuid4().hex)
            for coll in preview["collections"]:
                try:
                    record = self.store.detach(coll["id"], coll["items"], backup)
                    removed += len(record["items"])
                    changed += bool(record["items"])
                except (OSError, collection_store.CollectionError) as e:
                    errors.append({"collection": coll["name"], "error": str(e)})
            return {"removed": removed, "collections": changed, "backup": backup, "errors": errors}

    @requires("collections")
    def create_collection(self, name, keys, description=""):
        items = [self.item(key) for key in keys]
        data = self.store.create(name, self.ids_for(items), description)
        self.collection_edited(data["id"])
        return {"id": data["id"], "name": data["name"], "count": len(data["items"])}

    @requires("collections")
    def add_to_collection(self, cid, keys):
        items = [self.item(key) for key in keys]
        added = self.store.add(cid, self.ids_for(items))
        self.collection_edited(cid)
        return {"added": added, "already": len(items) - added}

    @requires("collections")
    def remove_from_collection(self, cid, keys):
        ids = [self.item(key).id for key in keys]
        removed = self.store.remove(cid, [item_id for item_id in ids if item_id])
        self.collection_edited(cid)
        return {"removed": removed}

    @requires("export")
    def export_collection(self, cid, folder):
        if not isinstance(folder, str) or not folder.strip() or not os.path.isabs(folder.strip()):
            raise ValueError("Enter the full path of the destination folder")
        destination = os.path.abspath(folder.strip())
        resolved = os.path.realpath(destination)
        for directory in [r.path for r in self.cfg.roots] + [self.cfg.collections_dir]:
            if Path(resolved).is_relative_to(Path(os.path.realpath(directory))):
                raise ValueError("Choose a destination outside the media roots and collections folder")
        if os.path.exists(destination) and not os.path.isdir(destination):
            raise ValueError("The destination is not a folder")

        with self.index.mutation_lock:
            coll = self.store.get(cid)
            if not coll:
                raise NotFound("no such collection")
            items, missing = self.index.resolve_ids(coll["items"])
            if missing:
                raise ValueError("The collection has %d missing media item(s); rescan or remove them before exporting"
                                 % missing)
            if not items:
                raise ValueError("The collection is empty")

            sources = {}
            for item in items:
                if not item.sidecar or not os.path.isfile(item.sidecar):
                    raise ValueError("Metadata is missing for %s; rescan before exporting" % item.rel)
                for source in (item.path, item.sidecar):
                    name = os.path.basename(source)
                    digest = photo_id.file_digest(source)
                    previous = sources.get(name.casefold())
                    if previous and previous[2] != digest:
                        raise ValueError("The collection contains different files named %s" % name)
                    sources[name.casefold()] = (source, name, digest)

            existing = {name.casefold(): name for name in os.listdir(destination)} \
                if os.path.isdir(destination) else {}
            pending, skipped = [], 0
            for key, (source, name, digest) in sources.items():
                target = os.path.join(destination, existing.get(key, name))
                if key in existing:
                    if os.path.islink(target) or not os.path.isfile(target) or photo_id.file_digest(target) != digest:
                        raise ValueError("A different file already exists at %s; nothing was copied" % target)
                    skipped += 1
                else:
                    pending.append((source, target, digest))

            os.makedirs(destination, exist_ok=True)
            copied = 0
            for source, target, digest in pending:
                created = False
                try:
                    # Exclusive creation also protects files added after the conflict check.
                    with open(target, "xb") as output:
                        created = True
                        with open(source, "rb") as original:
                            shutil.copyfileobj(original, output)
                    if photo_id.file_digest(target) != digest:
                        raise OSError("Copy verification failed: %s" % target)
                    shutil.copystat(source, target)
                    copied += 1
                except OSError as e:
                    if created:
                        os.remove(target)
                    raise OSError("Export stopped after copying %d file(s) to %s. Completed files were kept; "
                                  "retry to skip identical copies. %s" % (copied, destination, e)) from e
            return {"folder": destination, "items": len(items), "copied": copied, "skipped": skipped}

    @requires("collections")
    def rename_collection(self, cid, name, description):
        data = self.store.rename(cid, name, description)
        return {"id": data["id"], "name": data["name"]}

    @requires("collections")
    def collection_thumb(self, cid):
        """Path of the collection's thumbnail (several of its photos in one picture), made now if the collection's
        contents changed since it was last made or a photo it shows is gone."""
        coll = self.store.get(cid)
        if not coll:
            raise NotFound("no such collection")
        signature = hashlib.sha1("\n".join(coll["items"]).encode("utf-8")).hexdigest()[:16]
        path = self.media.collection_thumb(cid, signature, lambda photo: photo in self.index.by_id)
        if path:
            return path
        items, _ = self.index.resolve_ids(coll["items"])
        path = self.media.make_collection_thumb(cid, items, signature)
        if not path:
            raise media.NoPreview("nothing in this collection has a thumbnail")
        return path

    @requires("collections")
    def collection_edited(self, cid):
        """Makes the thumbnail again now, so showing the collections later does not have to."""
        try:
            self.collection_thumb(cid)
        except media.NoPreview:
            pass
        except Exception as e:  # the edit worked; the thumbnail can be retried on request
            print("Could not refresh collection thumbnail %s: %s: %s" % (cid, type(e).__name__, e), file=sys.stderr)

    @requires("collections")
    @mutates_index
    def delete_collection(self, cid, with_photos=False, group=None):
        """Moves the collection to the Recycle Bin and, if asked, the photos in it. The collection is kept when a
        photo could not be deleted, so that it can be tried again."""
        coll = self.store.get(cid)
        if not coll:
            raise NotFound("no such collection")
        group = group or uuid.uuid4().hex  # the photos and the collection are undone together
        started = time.time()
        photos = {"deleted": [], "errors": []}
        if with_photos:
            items, _ = self.index.resolve_ids(coll["items"])
            photos = self.delete([i.key for i in items], group)
        deleted = not photos["errors"]
        if deleted:
            path = self.store.delete(cid)
            self.media.forget_collection_thumb(cid)
            self._remember(group, started, collections=[{"id": cid, "name": coll["name"], "path": path}])
        return {"deleted": cid if deleted else None, "photos": photos, "undo": self.undo_state()}
