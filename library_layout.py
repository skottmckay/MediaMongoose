"""Read-only validation of a managed library before it is adopted by first-run setup."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re

import collection_store
import import_metadata
import library

OS_FILES = {".DS_Store", "desktop.ini"}


def inspect(directory, app_dir, temp_dir, create=False):
    if not isinstance(directory, str) or not directory.strip() or not os.path.isabs(directory):
        raise ValueError("Enter an absolute library folder path.")
    root = Path(os.path.normpath(directory))
    resolved = root.resolve()
    app = Path(app_dir).resolve()
    scratch = Path(temp_dir).resolve()
    if resolved == Path(resolved.anchor):
        raise ValueError("Choose a library folder, not an entire drive or filesystem.")
    if resolved.is_relative_to(app) or app.is_relative_to(resolved) or scratch.is_relative_to(resolved):
        raise ValueError("Keep the library separate from application settings, caches and temporary files.")
    exists = root.exists()
    if not exists:
        if os.path.lexists(root) or not create:
            raise ValueError("Library folder not found. Select an existing folder or enable Create folder.")
        if not root.parent.is_dir():
            raise ValueError("Create the parent folder first, then choose the new library folder.")
    elif not root.is_dir():
        raise ValueError("The library path is not a folder.")
    writable = root if exists else root.parent
    if not os.access(writable, os.W_OK):
        raise ValueError("The library folder is not writable.")

    snapshot = []

    def remember(path):
        info = path.stat()
        snapshot.append([str(path.relative_to(root)), info.st_size, info.st_mtime_ns])

    def entries(path):
        remember(path)
        found = sorted(path.iterdir(), key=lambda p: p.name)
        for item in found:
            if item.is_symlink() or getattr(os.path, "isjunction", lambda p: False)(item):
                raise ValueError("Linked entries are not supported inside a managed library: %s" % item)
        return [item for item in found if item.name not in OS_FILES and not item.name.startswith("._")]

    def read_object(path):
        if not library.is_local(str(path)):
            raise ValueError("Download this metadata file before using the library: %s. "
                             "Original photos and videos need not be downloaded." % path)
        content = path.read_bytes()
        snapshot.append([str(path.relative_to(root)), hashlib.sha256(content).hexdigest()])
        try:
            value = json.loads(content.decode("utf-8-sig"))
        except (UnicodeError, ValueError) as error:
            raise ValueError("Unreadable metadata in %s: %s" % (path, error)) from error
        if not isinstance(value, dict):
            raise ValueError("Metadata must be an object: %s" % path)
        return value

    def mixed(path, reason):
        raise ValueError("%s: %s. Choose a new empty library folder and import this folder instead, "
                         "or use --folder to preview it." % (path, reason))

    children = entries(root) if exists else []
    media_count, collection_count, missing = 0, 0, 0
    ids, collection_ids = set(), set()
    if children:
        if {p.name for p in children} != {"Media", "Collections"} or not all(p.is_dir() for p in children):
            mixed(root, "expected only Media and Collections folders")
        media_dir, collections_dir = root / "Media", root / "Collections"
        if not os.access(media_dir, os.W_OK) or not os.access(collections_dir, os.W_OK):
            raise ValueError("Both Media and Collections folders must be writable.")
        for year in entries(media_dir):
            if (not year.is_dir() or not re.fullmatch(r"\d{4}", year.name)
                    or not library.fo.MIN_YEAR <= int(year.name) <= dt.date.today().year + 1):
                mixed(year, "expected a year folder")
            for month in entries(year):
                if not month.is_dir() or not re.fullmatch(r"0[1-9]|1[0-2]", month.name):
                    mixed(month, "expected a two-digit month folder")
                files = entries(month)
                if any(not p.is_file() for p in files):
                    mixed(month, "unexpected nested folder")
                remaining_json = {p for p in files if p.suffix == ".json"}
                archives = set()
                for path in files:
                    if path.suffix == ".json":
                        continue
                    if not library.kind_of(path.name) or path.suffix != path.suffix.lower():
                        mixed(path, "expected a timestamped media filename containing its ID")
                    sidecar = path.with_suffix(".json")
                    if sidecar not in remaining_json:
                        mixed(path, "matching metadata is missing or ambiguous")
                    data = read_object(sidecar)
                    try:
                        identity = import_metadata.media_id(data.get("id"))
                        expected, _ = import_metadata.managed_paths(str(root), data.get("date_taken"),
                                                                    identity, path.suffix)
                    except ValueError as error:
                        mixed(path, str(error))
                    if str(path) != expected:
                        mixed(path, "capture date does not match the filename and year/month folders")
                    if (str(data.get("id")) != identity or data.get("file") != path.name
                            or data.get("type") != library.kind_of(path.name)):
                        mixed(path, "metadata identity, filename or media type does not match")
                    if identity in ids:
                        mixed(path, "duplicate media ID")
                    ids.add(identity)
                    remaining_json.remove(sidecar)
                    remember(path)  # stat only: never probe, hash or hydrate original media
                    media_count += 1
                    archive = data.get("extra_tracks_archive")
                    if archive is not None:
                        name = archive.get("file") if isinstance(archive, dict) else None
                        if not isinstance(name, str) or Path(name).name != name or not name.endswith(".json"):
                            mixed(sidecar, "invalid track-archive reference")
                        archives.add(month / name)
                for archive in archives:
                    if archive not in remaining_json:
                        mixed(archive, "referenced track archive is missing")
                    read_object(archive)
                    remaining_json.remove(archive)
                if remaining_json:
                    mixed(sorted(remaining_json)[0], "metadata has no matching media or archive reference")
        for path in entries(collections_dir):
            if path.name == "_backups" and path.is_dir():
                continue
            if not path.is_file() or path.suffix != ".json":
                mixed(path, "unexpected entry in Collections")
            data = read_object(path)
            identity, name, items = data.get("id"), data.get("name"), data.get("items")
            if (not isinstance(identity, str) or not collection_store.VALID_ID.fullmatch(identity)
                    or not isinstance(name, str) or not name.strip() or not isinstance(items, list)
                    or any(not isinstance(item, str) or not item for item in items)):
                mixed(path, "invalid collection ID, name or item list")
            if identity in collection_ids:
                mixed(path, "duplicate collection ID")
            collection_ids.add(identity)
            collection_count += 1
            missing += sum(item not in ids for item in items)
    revision = hashlib.sha256(json.dumps([str(resolved), exists, snapshot], sort_keys=True).encode()).hexdigest()
    return {"root": str(root), "exists": exists, "empty": not children, "media_count": media_count,
            "collection_count": collection_count, "missing_memberships": missing, "revision": revision}
