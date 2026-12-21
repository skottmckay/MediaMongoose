"""Plan a conservative capture-date cleanup; no media changes without --apply.

    python normalize_dates.py --config CONFIG --plan D:\\temp\\dates.json
    python normalize_dates.py --config CONFIG --plan D:\\temp\\dates.json --apply --backup-dir D:\\temp\\date-backup

Close the viewer before applying. Only local media with local, valid sidecars are considered.
The plan records every decision. Applying requires the unchanged plan and a new backup directory
outside media roots and OneDrive. Media bytes and modified times are never changed.
"""
import argparse
import collections
import datetime as dt
import hashlib
import json
import os
import sys
import time
from pathlib import Path

from PIL import Image

import application
import config
import library
import media_metadata as metadata
from json_files import write_json

PLAN_VERSION = 1
LEGACY_PROTECTION_HOURS = 48
MATCH_SECONDS = 2
SMALL_DIFFERENCE_SECONDS = 5 * 60


def _date(value):
    when = metadata.parse_capture_datetime(value)
    return when if library.valid_date(when) else None


def _clock_difference(a, b):
    return abs((metadata.capture_clock(a) - metadata.capture_clock(b)).total_seconds())


def _disagrees(seconds):
    return seconds > MATCH_SECONDS and seconds >= SMALL_DIFFERENCE_SECONDS


def choose_date(data, path, kind, ffprobe=None):
    """Choose the preferred source for differences under five minutes; flag larger conflicts."""
    current = _date(data.get("date_taken"))
    if current is None:
        return {"status": "unresolved", "reason": "missing or invalid sidecar capture date"}
    if data.get("date_source") == "manual":
        return {"status": "protected_manual", "reason": "explicit manual date is authoritative"}
    if kind == "image":
        with metadata.image_warnings(path, "planning capture-date cleanup"), Image.open(path) as image:
            embedded = metadata.exif_capture(image.getexif())
        instant = None
    else:
        if not ffprobe:
            return {"status": "unresolved", "reason": "ffprobe is unavailable"}
        found = metadata.probe_video(path, ffprobe)
        if found.get("error"):
            raise ValueError(found["error"])
        embedded = _date(found["tags"].get("com.apple.quicktime.creationdate"))
        container = _date(found["tags"].get("creation_time", "").split(";")[0])
        instant = container if container and container.tzinfo else None
        if embedded is None and container and container.tzinfo is None:
            embedded = container
    embedded = embedded if library.valid_date(embedded) else None
    original = _date(data.get("original_date_taken"))
    reference = embedded or original
    if reference and _clock_difference(current, reference) > LEGACY_PROTECTION_HOURS * 3600:
        return {"status": "protected_legacy", "reason": "sidecar differs by >48 hours; preserve and review"}
    apple = data.get("iphoto") or {}
    if not isinstance(apple, dict):
        return {"status": "unresolved", "reason": "invalid Apple Photos provenance"}
    apple_time = _date(apple.get("date_taken"))
    ignored_container = None
    if apple_time and apple_time.tzinfo:
        if instant and _disagrees(abs((instant - apple_time).total_seconds())):
            if (kind == "video" and embedded and embedded.tzinfo
                    and not _disagrees(abs((embedded - apple_time).total_seconds()))):
                ignored_container = instant.isoformat()
            else:
                return {"status": "unresolved", "reason": "Apple and container instants disagree"}
        instant = apple_time
    source = "exif" if kind == "image" else "video"
    if embedded and embedded.tzinfo:
        if instant and _disagrees(abs((embedded - instant).total_seconds())):
            return {"status": "unresolved", "reason": "embedded offset and source instant disagree"}
        chosen, zone_source = embedded, "embedded"
    elif embedded or original:
        chosen = embedded or original
        if embedded and original and _disagrees(_clock_difference(embedded, original)):
            return {"status": "unresolved", "reason": "embedded and saved original clocks disagree"}
        offset = metadata.match_capture_offset(chosen, instant, SMALL_DIFFERENCE_SECONDS)
        if offset and _disagrees(abs((chosen.replace(tzinfo=offset) - instant).total_seconds())):
            offset = None
        if instant and offset is None:
            return {"status": "unresolved", "reason": "local/UTC pair does not establish a plausible offset"}
        if offset:
            chosen, zone_source = chosen.replace(tzinfo=offset), "matched_local_utc"
        elif apple_time and apple_time.tzinfo and not _disagrees(_clock_difference(chosen, apple_time)):
            chosen, zone_source = chosen.replace(tzinfo=apple_time.tzinfo), "iphoto"
        elif current.tzinfo and not _disagrees(_clock_difference(chosen, current)):
            chosen, zone_source = chosen.replace(tzinfo=current.tzinfo), data.get("date_timezone_source", "sidecar")
        else:
            zone_source = None
            if _disagrees(_clock_difference(current, chosen)):
                return {"status": "unresolved", "reason": "conflicting local clocks without timezone evidence"}
    elif apple_time and apple_time.tzinfo and apple_time.utcoffset() != dt.timedelta(0):
        chosen, source, zone_source = apple_time, "iphoto", "iphoto"
    else:
        return {"status": "leave_as_is", "reason": "capture-local time unknown; GPS alone requires confirmation"}
    if not embedded and original:
        source = data.get("date_source", "sidecar")
    value = chosen.isoformat(timespec="seconds")
    result = {"status": "candidate", "reason": "preferred capture source; differences under five minutes accepted",
              "date": value, "source": source, "timezone_source": zone_source}
    if ignored_container is not None:
        result["reason"] = "QuickTime and Apple capture times agree; conflicting container creation date ignored"
        result["ignored_container_date"] = ignored_container
    return result


def _inside(root, rel):
    if not isinstance(rel, str) or os.path.isabs(rel):
        raise ValueError("plan paths must be relative")
    root = os.path.realpath(os.path.abspath(root))
    path = os.path.abspath(os.path.join(root, rel))
    if os.path.commonpath([root, os.path.realpath(path)]) != root:
        raise ValueError("plan path leaves its media root: %s" % rel)
    return path


def _outside_roots(path, roots):
    path = os.path.realpath(os.path.abspath(path))
    if any(part.lower() == "onedrive" or part.lower().startswith("onedrive - ") for part in Path(path).parts):
        raise ValueError("plan and backup paths must be outside OneDrive")
    for root in roots:
        base = os.path.realpath(os.path.abspath(root.path))
        if os.path.splitdrive(base)[0].lower() == os.path.splitdrive(path)[0].lower():
            if os.path.commonpath([base, path]) == base:
                raise ValueError("plan and backup paths must be outside media roots")
    return path


def _digest(path):
    return library.photo_id.file_digest(path)


def _item(root, number, rel, path, sidecar, data):
    st = os.stat(path)
    return library.Item(library.item_key(root.name, rel), root.name, number, rel, path, library.kind_of(path),
                        st.st_size, True, "local", _date(data.get("date_taken")), data.get("date_source", "sidecar"),
                        sidecar, sidecar, str(data["id"]), data.get("title", ""), tuple(sorted(data)),
                        st.st_mtime_ns, library.rotation_of(data))


def _app(roots):
    # No scan, index-cache writes or access to live collection/config directories.
    return application.App(config.Config(roots=list(roots), collections_dir=""))


def _write_journal(path, data):
    for attempt in range(3):
        try:
            write_json(path, data)
            return
        except PermissionError as error:
            if attempt == 2:
                raise
            print("Permission error writing cleanup journal %s; retry %d/2: %s"
                  % (path, attempt + 1, error), file=sys.stderr, flush=True)
            time.sleep(attempt + 1)


def make_plan(roots, previous=None):
    expected_roots = [{"name": r.name, "path": os.path.abspath(r.path)} for r in roots]
    if previous is not None and (
            previous.get("version") != PLAN_VERSION or previous.get("roots") != expected_roots):
        raise ValueError("plan version or roots differ; regenerate the plan")
    prior = {(row["root"], row["rel"]): row for row in previous["entries"]} if previous is not None else None
    app = _app(roots)
    entries, seen = [], set()
    try:
        for number, root in enumerate(roots):
            if not os.path.isdir(root.path):
                raise ValueError("media root not found: %s" % root.path)

            def fail(error):
                raise error

            for folder, _, names in os.walk(root.path, onerror=fail):
                media = [n for n in names if not n.startswith("._") and library.kind_of(n)]
                sidecars = library.pick_sidecars(names, media,
                                                lambda s, n: library.is_local(os.path.join(folder, s))
                                                and library.sidecar_describes(folder, s, n))
                for name in sorted(media):
                    path = os.path.join(folder, name)
                    identity = os.path.normcase(os.path.realpath(path))
                    if identity in seen:
                        continue
                    seen.add(identity)
                    row = {"root": number, "rel": os.path.relpath(path, root.path)}
                    if prior is not None:
                        old = prior.get((number, row["rel"]))
                        if old is None:
                            continue
                        if old["status"] != "unresolved":
                            entries.append(dict(old))
                            continue
                    entries.append(row)
                    existing, _ = sidecars[name]
                    sidecar = os.path.join(folder, existing) if existing else None
                    if not library.is_local(path) or (sidecar and not library.is_local(sidecar)):
                        row.update(status="online_only", reason="not known-local; no download attempted")
                        continue
                    if not sidecar:
                        row.update(status="unresolved", reason="no existing sidecar; leave file unchanged")
                        continue
                    try:
                        raw = Path(sidecar).read_bytes()
                        data = json.loads(raw.decode("utf-8-sig"))
                        if not isinstance(data, dict) or not data.get("id"):
                            raise ValueError("sidecar must be an object with an existing id")
                        if data.get("file") and data["file"] != name:
                            raise ValueError("sidecar file field does not match its media")
                        row.update(choose_date(data, path, library.kind_of(name), app.index.ffprobe))
                        if row["status"] != "candidate":
                            continue
                        item = _item(root, number, row["rel"], path, sidecar, data)
                        target, _, _ = app._date_target(item, app._capture_date(row["date"]))
                        app._check_date_target(item, target)
                        row.update(target_rel=target.rel,
                                   sidecar_rel=os.path.relpath(sidecar, root.path),
                                   target_sidecar_rel=os.path.relpath(target.sidecar_target, root.path))
                        if row["date"] == data.get("date_taken") and target.path == item.path:
                            row["status"] = "unchanged"
                            continue
                        row.update(status="change", size=item.size, mtime_ns=item.mtime_ns,
                                   sha256=_digest(path), sidecar_sha256=hashlib.sha256(raw).hexdigest(),
                                   before_date=data["date_taken"])
                    except (OSError, ValueError, TypeError, KeyError) as e:
                        row.update(status="unresolved", reason="%s: %s" % (type(e).__name__, e))
        targets = collections.Counter(
            os.path.normcase(_inside(roots[row["root"]].path, rel))
            for row in entries if row["status"] == "change"
            for rel in (row["target_rel"], row["target_sidecar_rel"]))
        for row in entries:
            if row["status"] == "change" and any(
                    targets[os.path.normcase(_inside(roots[row["root"]].path, row[field]))] > 1
                    for field in ("target_rel", "target_sidecar_rel")):
                row.update(status="unresolved", reason="multiple proposed files share a destination")
        if previous is not None:
            refreshed = {(row["root"], row["rel"]): row for row in entries}
            entries = [refreshed.get((row["root"], row["rel"]), dict(row)) for row in previous["entries"]]
        return {"version": PLAN_VERSION, "roots": expected_roots, "entries": entries}
    finally:
        app.media.close()


def apply_plan(plan, roots, backup_dir):
    if plan.get("version") != PLAN_VERSION or plan.get("roots") != [
            {"name": r.name, "path": os.path.abspath(r.path)} for r in roots]:
        raise ValueError("plan version or roots differ; regenerate the plan")
    backup_dir = _outside_roots(backup_dir, roots)
    if os.path.lexists(backup_dir):
        raise ValueError("use a new backup directory")
    app, prepared, completed = _app(roots), [], []
    journal = {"version": PLAN_VERSION, "roots": plan["roots"], "completed": [], "state": "preflight"}
    try:
        for row in plan["entries"]:
            if row["status"] != "change":
                continue
            root = roots[row["root"]]
            path, sidecar = (_inside(root.path, row[field]) for field in ("rel", "sidecar_rel"))
            if not library.is_local(path) or not library.is_local(sidecar):
                raise ValueError("planned source is no longer local: %s" % path)
            raw = Path(sidecar).read_bytes()
            st = os.stat(path)
            if ((st.st_size, st.st_mtime_ns) != (row["size"], row["mtime_ns"])
                    or _digest(path) != row["sha256"]
                    or hashlib.sha256(raw).hexdigest() != row["sidecar_sha256"]):
                raise ValueError("source changed after planning: %s" % path)
            data = json.loads(raw.decode("utf-8-sig"))
            decision = choose_date(data, path, library.kind_of(path), app.index.ffprobe)
            if any(decision.get(key) != row.get(key) for key in ("date", "source", "timezone_source")):
                raise ValueError("capture-date evidence differs from the plan: %s" % path)
            item = _item(root, row["root"], row["rel"], path, sidecar, data)
            target, _, _ = app._date_target(item, app._capture_date(row["date"]))
            if (target.path != _inside(root.path, row["target_rel"])
                    or target.sidecar_target != _inside(root.path, row["target_sidecar_rel"])):
                raise ValueError("destination differs from plan: %s" % path)
            app._check_date_target(item, target)
            prepared.append((row, item, data, raw))
        destinations = [os.path.normcase(_inside(roots[row["root"]].path, row[field]))
                        for row, _, _, _ in prepared for field in ("target_rel", "target_sidecar_rel")]
        if len(set(destinations)) != len(destinations):
            raise ValueError("plan contains colliding destinations")
        os.makedirs(backup_dir)
        for row, item, data, raw in prepared:
            backup = _inside(backup_dir, os.path.join("sidecars", str(row["root"]), row["sidecar_rel"]))
            os.makedirs(os.path.dirname(backup), exist_ok=True)
            with open(backup, "xb") as f:
                f.write(raw)
        journal["state"] = "applying"
        _write_journal(os.path.join(backup_dir, "journal.json"), journal)
        app.index.items = [item for _, item, _, _ in prepared]
        app.index._rebuild()
        for row, item, data, raw in prepared:
            # Recheck immediately before mutation, not just at batch preflight.
            if (_digest(item.path) != row["sha256"] or Path(item.sidecar).read_bytes() != raw
                    or os.stat(item.path).st_mtime_ns != row["mtime_ns"]):
                raise ValueError("source changed during cleanup: %s" % item.path)
            for attempt in range(3):
                try:
                    result = app.change_date(item.key, row["date"], source=row["source"],
                                             timezone_source=row["timezone_source"], record_undo=False)
                    break
                except PermissionError as error:
                    if (attempt == 2 or not library.is_local(item.path) or not library.is_local(item.sidecar)
                            or Path(item.sidecar).read_bytes() != raw or _digest(item.path) != row["sha256"]
                            or os.stat(item.path).st_mtime_ns != row["mtime_ns"]):
                        raise
                    target, _, _ = app._date_target(item, app._capture_date(row["date"]))
                    app._check_date_target(item, target)
                    print("Permission error changing %s; rollback verified, retry %d/2: %s"
                          % (item.path, attempt + 1, error), file=sys.stderr, flush=True)
                    time.sleep(1)
            new = app.item(result["key"])
            completed.append((row, item, new, data, raw))
            journal["completed"].append(row)
            _write_journal(os.path.join(backup_dir, "journal.json"), journal)
            got = library.read_sidecar(new.sidecar)
            if (not got or got.get("date_taken") != row["date"] or got.get("id") != data["id"]
                    or got.get("file") != os.path.basename(new.path) or _digest(new.path) != row["sha256"]
                    or os.stat(new.path).st_mtime_ns != row["mtime_ns"]):
                raise RuntimeError("verification failed: %s" % new.path)
            if len(completed) % 100 == 0 or len(completed) == len(prepared):
                print("Verified corrections: %d/%d" % (len(completed), len(prepared)), flush=True)
        journal["state"] = "complete"
        _write_journal(os.path.join(backup_dir, "journal.json"), journal)
        return len(completed)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        failures = []
        for row, old, new, data, raw in reversed(completed):
            try:
                current = app.item(new.key)
                before = library.read_sidecar(current.sidecar)
                restored = {**data, "title": data.get("title", "")}
                app._save_date(current, old, restored, before)
                with open(old.sidecar_target, "wb") as f:
                    f.write(raw)
            except (OSError, ValueError, RuntimeError, application.NotFound) as e:
                failures.append("%s: %s" % (old.path, e))
        if os.path.isdir(backup_dir):
            journal.update(state="recovery_failed" if failures else "rolled_back", error=str(error),
                           recovery_errors=failures)
            _write_journal(os.path.join(backup_dir, "journal.json"), journal)
        if failures:
            raise RuntimeError("Cleanup failed: %s; recovery failed: %s. See %s"
                               % (error, "; ".join(failures), backup_dir)) from error
        raise
    finally:
        app.media.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--config")
    source.add_argument("--root", help="an existing media root instead of the viewer config")
    parser.add_argument("--plan", required=True, help="reviewable JSON plan outside media roots and OneDrive")
    parser.add_argument("--apply", action="store_true", help="apply the existing, reviewed plan")
    parser.add_argument("--refresh", action="store_true",
                        help="reconsider unresolved entries in an existing plan without changing media")
    parser.add_argument("--backup-dir", help="required for apply; must be a new non-synced directory")
    args = parser.parse_args(argv)
    if args.apply and args.refresh:
        parser.error("--apply and --refresh cannot be combined")
    cfg = config.Config(roots=[config._directory_root(args.root)]) if args.root else config.load(args.config)
    plan_path = _outside_roots(args.plan, cfg.roots)
    if args.apply:
        if not args.backup_dir:
            parser.error("--apply requires --backup-dir")
        plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
        print("Applied %d corrections; backups and journal: %s"
              % (apply_plan(plan, cfg.roots, args.backup_dir), args.backup_dir))
    else:
        previous = json.loads(Path(plan_path).read_text(encoding="utf-8")) if args.refresh else None
        if os.path.lexists(plan_path) and not args.refresh:
            parser.error("use a new --plan path; existing plans are not overwritten")
        plan = make_plan(cfg.roots, previous)
        if previous is not None:
            backup_path = plan_path + ".before-refresh"
            with open(backup_path, "xb") as backup:
                backup.write(Path(plan_path).read_bytes())
        write_json(plan_path, plan)
        counts = collections.Counter(row["status"] for row in plan["entries"])
        print("Dry run: " + ", ".join("%s=%d" % pair for pair in sorted(counts.items())))
        print("Plan: %s" % plan_path)
        if previous is not None:
            transitions = collections.Counter(
                row["status"] for old, row in zip(previous["entries"], plan["entries"])
                if old["status"] == "unresolved" and row["status"] != "unresolved")
            print("Moved out of unresolved: " + str(sum(transitions.values())) + " " + str(dict(transitions)))
            print("Previous plan backup: %s" % backup_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
