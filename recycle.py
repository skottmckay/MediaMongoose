"""Tracks and restores files moved to the Windows Recycle Bin or macOS Trash.

Windows keeps a deleted file in <drive>\\$Recycle.Bin\\<user id>\\ as $R<id><ext> (the file itself), next to
$I<id><ext>, a small record of the path it came from. Explorer's Restore renames $R back to that path and drops $I,
and so does restore() here. Records are found by their modified time (the moment of deletion), so a large bin is not
a slow one.
"""
import os
import struct
import sys
import time
import threading
import dataclasses
from concurrent.futures import ThreadPoolExecutor

from send2trash import send2trash

SLACK = 5  # seconds: record times can be a little earlier than the moment we noted (FAT times are 2 s coarse)
READ_TRIES, READ_WAIT = 20, 0.1  # a record is often locked for a moment right after Windows writes it
NOT_FOUND = "it is not in the Recycle Bin any more (emptied, or too big for the bin)"
UNREADABLE = "a newer record in the Recycle Bin could not be read, so it was left there; use Restore in the Recycle Bin"
MAC_NOT_FOUND = "it is not in the Trash any more (emptied or moved)"
_MAC_RECORDS = {}
_MAC_LOCK = threading.Lock()


@dataclasses.dataclass(frozen=True)
class MacTrashItem:
    original: str
    stored: str
    deleted_at: float


def trash(paths):
    """Move `paths` natively and record exact macOS Trash destinations for process-local Undo."""
    paths = list(paths) if not isinstance(paths, (str, bytes, os.PathLike)) else [os.fspath(paths)]
    if sys.platform != "darwin":
        send2trash(paths)
        return {}
    import macos
    errors = {}
    for path in paths:
        try:
            stored = macos.trash(path)
        except (OSError, RuntimeError) as e:
            errors[path] = "%s: %s" % (type(e).__name__, e)
            continue
        record = MacTrashItem(path, stored, time.time())
        with _MAC_LOCK:
            _MAC_RECORDS.setdefault(_norm(path), []).append(record)
    return errors


def _record_path(record):
    """The original path stored in a $I record, or None for a layout this does not know."""
    if len(record) < 28:
        return None
    (version,) = struct.unpack_from("<q", record)
    if version == 2:
        (chars,) = struct.unpack_from("<i", record, 24)
        raw = record[28:28 + 2 * chars]
    elif version == 1:
        raw = record[24:24 + 520]
    else:
        return None
    return raw.decode("utf-16-le", "replace").split("\0", 1)[0] or None


def _norm(path):
    return os.path.normcase(os.path.abspath(path))


def _bin_folders(drive):
    """The folders on a drive that hold records: one per user, or the bin itself on FAT-style volumes."""
    top = drive + "\\$Recycle.Bin"
    folders = [top]
    try:
        folders += [e.path for e in os.scandir(top) if e.is_dir() and e.name.startswith("S-")]
    except OSError:
        return []
    return folders


def _read_record(record):
    """(record path, original path or None, whether the record could be read). Reading is retried: a scanner or the
    shell can hold a fresh record for a moment, and skipping it would pick an older copy of the same path."""
    for attempt in range(READ_TRIES):
        try:
            with open(record, "rb") as f:
                return record, _record_path(f.read()), True
        except FileNotFoundError:
            return record, None, True  # taken out of the bin meanwhile
        except OSError:
            if attempt + 1 < READ_TRIES:
                time.sleep(READ_WAIT)
    return record, None, False


def _recent_records(folders, since):
    """[(record path, original path)] for records made at or after `since`, newest first. The original is None for a
    record that could not be read and may be one that is wanted."""
    found = []
    for folder in folders:
        try:
            entries = list(os.scandir(folder))  # another user's folder cannot be listed
        except OSError:
            continue
        for e in entries:
            if e.name.startswith("$I"):
                try:
                    modified = e.stat().st_mtime
                except OSError:
                    continue
                if modified >= since - SLACK:
                    found.append((modified, e.path))
    found.sort(reverse=True)
    out = []
    with ThreadPoolExecutor(8) as pool:  # opening a file takes a few ms here, mostly waiting
        for (modified, _), (record, original, readable) in zip(found, pool.map(_read_record, [p for _, p in found])):
            if original or (not readable and modified >= since):
                out.append((record, original))
    return out


def _put_back(record, stored, path):
    if os.path.lexists(path):
        return "something already exists at that path"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.rename(stored, path)
    except OSError as e:
        return "%s: %s" % (type(e).__name__, e)
    try:
        os.remove(record)
    except OSError:
        pass  # the file is back; a stale record is only clutter
    return None


def _restore_mac(paths, since):
    outcome = {p: MAC_NOT_FOUND for p in paths}
    for path in paths:
        with _MAC_LOCK:
            records = [r for r in _MAC_RECORDS.get(_norm(path), ()) if r.deleted_at >= since]
            record = records[-1] if records else None
        if record is None:
            continue
        if os.path.lexists(path):
            outcome[path] = "something already exists at that path"
            continue
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            os.rename(record.stored, path)
        except FileNotFoundError:
            outcome[path] = MAC_NOT_FOUND
        except OSError as e:
            outcome[path] = "%s: %s" % (type(e).__name__, e)
        else:
            outcome[path] = None
            with _MAC_LOCK:
                kept = list(_MAC_RECORDS.get(_norm(path), ()))
                kept.remove(record)
                if kept:
                    _MAC_RECORDS[_norm(path)] = kept
                else:
                    _MAC_RECORDS.pop(_norm(path), None)
    return outcome


def restore(paths, since):
    """Puts each file back where it was deleted from. `since` is the time.time() from before they were deleted.
    Returns {path: None if it is back, else why not}. A path deleted more than once gets its latest copy back."""
    if sys.platform == "darwin":
        return _restore_mac(paths, since)
    if sys.platform != "win32":
        return {p: "Undo needs Windows or macOS Trash" for p in paths}
    wanted, drives = {}, set()
    for path in paths:
        for spelling in {_norm(path), _norm(os.path.realpath(path))}:  # a mapped or substituted drive can differ
            wanted[spelling] = path
            drives.add(os.path.splitdrive(spelling)[0])
    outcome = {p: NOT_FOUND for p in paths}
    folders = [f for drive in sorted(drives) for f in _bin_folders(drive)]
    unsure = False  # a newer record than the ones seen so far could not be read; it may be a later copy of a wanted path
    for record, original in _recent_records(folders, since):
        if original is None:
            unsure = True
            continue
        path = wanted.get(_norm(original))
        if path is None:
            continue
        stored = os.path.join(os.path.dirname(record), "$R" + os.path.basename(record)[2:])
        if not os.path.lexists(stored):
            continue  # a record left behind after the file was emptied from the bin
        outcome[path] = UNREADABLE if unsure else _put_back(record, stored, path)
        wanted = {k: v for k, v in wanted.items() if v != path}  # older copies of it are not wanted
    if unsure:
        outcome = {p: UNREADABLE if why == NOT_FOUND else why for p, why in outcome.items()}
    return outcome
