"""Collections: named sets of photos, one JSON file each in the collections folder.

    {"id": "2015-cambodia", "name": "2015 Cambodia Vietnam", "description": "", "created": "...",
     "source": null, "items": ["6c20c6ae4cac0e3f", "2327892738", ...]}

Items are photo ids (the sidecar 'id'), not paths, so a collection survives files being moved or
renamed. Memberships are indexed in memory; refresh picks up external collection-file edits.
"""
import datetime as dt
import os
import re
import threading
import uuid
from collections import defaultdict

from json_files import read_sidecar, write_json
import recycle

VALID_ID = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
INVALID_FILE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class CollectionError(ValueError):
    pass


def slug(name):
    cleaned = re.sub(r"\s+", " ", INVALID_FILE_CHARS.sub("-", name)).strip(" .-")
    return cleaned[:80] or "collection"


class CollectionStore:
    def __init__(self, directory):
        self.directory = directory
        self.lock = threading.RLock()
        self.cache = {}  # path -> ((mtime_ns, size), data)
        self.entries = {}
        self.memberships = defaultdict(set)
        self.refresh()

    def _paths(self):
        if not os.path.isdir(self.directory):
            return []
        return [os.path.join(self.directory, n) for n in sorted(os.listdir(self.directory))
                if n.lower().endswith(".json") and not n.startswith("_")]

    def refresh(self):
        with self.lock:
            return self._refresh()

    def _refresh(self):
        """{id: (path, data)}. Files are only re-read when their size or modified time changes;
        callers must copy `data` before changing it."""
        found, cache = {}, {}
        for path in self._paths():
            try:
                st = os.stat(path)
            except OSError:
                continue
            stamp = (st.st_mtime_ns, st.st_size)
            cached = self.cache.get(path)
            data = cached[1] if cached and cached[0] == stamp else read_sidecar(path)
            cache[path] = (stamp, data)
            if data and isinstance(data.get("items"), list) and data.get("id") and data.get("name"):
                found[str(data["id"])] = (path, data)
        self.cache = cache
        self.entries = found
        self.memberships = defaultdict(set)
        for cid, (_, data) in found.items():
            for photo in data["items"]:
                self.memberships[photo].add(cid)
        return found

    def _forget(self, cid):
        path, data = self.entries.pop(cid)
        self.cache.pop(path, None)
        for photo in data["items"]:
            self.memberships[photo].discard(cid)
            if not self.memberships[photo]:
                del self.memberships[photo]

    def _remember(self, path, data):
        cid = str(data["id"])
        if cid in self.entries:
            self._forget(cid)
        st = os.stat(path)
        self.cache[path] = ((st.st_mtime_ns, st.st_size), data)
        self.entries[cid] = (path, data)
        for photo in data["items"]:
            self.memberships[photo].add(cid)

    def _load(self, cid):
        entry = self.entries.get(cid)
        if entry is None:
            return None
        path, data = entry
        try:
            st = os.stat(path)
        except FileNotFoundError:
            self._forget(cid)
            return None
        if self.cache[path][0] != (st.st_mtime_ns, st.st_size):
            data = read_sidecar(path)
            if not data or str(data.get("id")) != cid or not data.get("name") or not isinstance(data.get("items"), list):
                raise CollectionError("Collection changed or is unreadable; rescan: %s" % path)
            self._remember(path, data)
        return path, data

    def _write(self, path, data):
        write_json(path, data)
        self._remember(path, data)

    def list(self, first_taken=None, available=None):
        """Summaries of the collections, by name. Given first_taken(photo ids), which says when the earliest of those
        photos was taken (or None if it knows none of them), they come by that time instead, with it as 'first',
        and those it knows nothing of last."""
        with self.lock:
            entries = list(self.entries.values())
            summaries = [self._summary(p, d) for p, d in entries]
            if available is not None:
                for summary, (_, data) in zip(summaries, entries):
                    summary["missing"] = sum(photo not in available for photo in data["items"])
            if first_taken is None:
                return sorted(summaries, key=lambda c: c["name"].lower())
            for summary, (_, data) in zip(summaries, entries):
                when = first_taken(data["items"])
                summary["first"] = when.isoformat(timespec="seconds") if when else None
            return sorted(summaries, key=lambda c: (c["first"] is None, c["first"] or "", c["name"].lower()))

    @staticmethod
    def _summary(path, data):
        return {"id": str(data["id"]), "name": data["name"], "description": data.get("description", ""),
                "created": data.get("created"), "source": data.get("source"), "count": len(data["items"])}

    def get(self, cid):
        """The collection's data (including 'items'), or None."""
        with self.lock:
            found = self._load(cid)
            return found[1] if found else None

    def containing(self, photo_id):
        with self.lock:
            return [self._summary(*self.entries[cid]) for cid in sorted(self.memberships.get(photo_id, ()))]

    def affected(self, photo_ids):
        with self.lock:
            return sorted({cid for photo in photo_ids for cid in self.memberships.get(photo, ())})

    def _require(self, cid):
        found = self._load(cid)
        if not found:
            raise CollectionError("no such collection: %s" % cid)
        return found

    def create(self, name, items=(), description="", cid=None, source=None):
        name = (name or "").strip()
        if not name:
            raise CollectionError("a collection needs a name")
        with self.lock:
            existing = self.refresh()
            cid = cid or uuid.uuid4().hex[:12]
            if not VALID_ID.match(cid):
                raise CollectionError("invalid collection id: %r" % cid)
            if cid in existing:
                raise CollectionError("collection %s already exists" % cid)
            taken = {os.path.basename(p).lower() for p, _ in existing.values()}
            base, n = slug(name), 1
            while ("%s%s.json" % (base, "" if n == 1 else "-%d" % n)).lower() in taken:
                n += 1
            path = os.path.join(self.directory, "%s%s.json" % (base, "" if n == 1 else "-%d" % n))
            data = {"id": cid, "name": name, "description": description,
                    "created": dt.datetime.now().isoformat(timespec="seconds"), "source": source,
                    "items": list(dict.fromkeys(str(i) for i in items))}
            self._write(path, data)
            return data

    def add(self, cid, photo_ids):
        """Returns how many ids were new to the collection."""
        with self.lock:
            path, data = self._require(cid)
            have = set(data["items"])
            new = [i for i in dict.fromkeys(str(i) for i in photo_ids) if i not in have]
            if new:
                self._write(path, {**data, "items": data["items"] + new})
            return len(new)

    def remove(self, cid, photo_ids):
        with self.lock:
            path, data = self._require(cid)
            drop = {str(i) for i in photo_ids}
            kept = [i for i in data["items"] if i not in drop]
            removed = len(data["items"]) - len(kept)
            if removed:
                self._write(path, {**data, "items": kept})
            return removed

    def detach(self, cid, photo_ids, backup_dir=None):
        """Remove these memberships once, retaining positions for Undo and optionally an original-file backup."""
        with self.lock:
            path, data = self._require(cid)
            drop = set(photo_ids)
            removed = [{"id": photo, "position": n} for n, photo in enumerate(data["items"]) if photo in drop]
            record = {"id": cid, "path": path, "created": data.get("created"), "items": removed}
            if removed:
                if backup_dir:
                    os.makedirs(backup_dir, exist_ok=True)
                    with open(path, "rb") as f:
                        original = f.read()
                    if read_sidecar(path) != data:
                        raise CollectionError("Collection changed during cleanup: %s" % path)
                    with open(os.path.join(backup_dir, os.path.basename(path)), "xb") as f:
                        f.write(original)
                    with open(path, "rb") as f:
                        if f.read() != original:
                            raise CollectionError("Collection changed during backup: %s" % path)
                self._write(path, {**data, "items": [p for p in data["items"] if p not in drop]})
            return record

    def restore_memberships(self, record, available):
        with self.lock:
            path, data = self._require(record["id"])
            if path != record["path"] or data.get("created") != record["created"]:
                raise CollectionError("The original collection was replaced")
            items = list(data["items"])
            for member in record["items"]:
                if member["id"] in available and member["id"] not in items:
                    items.insert(min(member["position"], len(items)), member["id"])
            if items != data["items"]:
                self._write(path, {**data, "items": items})

    def rename(self, cid, name=None, description=None):
        with self.lock:
            path, data = self._require(cid)
            data = dict(data)
            if name is not None:
                if not name.strip():
                    raise CollectionError("a collection needs a name")
                data["name"] = name.strip()
            if description is not None:
                data["description"] = description
            self._write(path, data)
            return data

    def delete(self, cid):
        """Moves the collection file to the Recycle Bin and returns its path. The photos are not touched."""
        with self.lock:
            path, _ = self._require(cid)
            errors = recycle.trash(path)
            if errors:
                raise OSError(errors[path])
            self._forget(cid)
            return path
