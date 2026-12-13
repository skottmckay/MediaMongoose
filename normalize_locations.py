"""Clean up location/place fields and backfill missing places using offline reverse geocoding.

    python normalize_locations.py [--config PATH]
    python normalize_locations.py [--config PATH] --apply --backup-dir D:\\temp\\location-backup

Only existing media sidecars are read; photos and videos are never opened. Dry run unless --apply is given.
"""
import argparse
import collections
import json
import os
from pathlib import Path

import config
import library
import places
from json_files import write_json


def migrate(roots, backup_dir=None):
    """Return counts; a backup directory enables writing and holds byte-for-byte copies of changed sidecars."""
    counts = collections.Counter(checked=0, changed=0, moved=0, dropped=0, filled=0, unresolved=0)
    if backup_dir:
        backup_dir = os.path.abspath(backup_dir)
        for root in roots:
            root_path = os.path.normcase(os.path.abspath(root.path))
            backup_path = os.path.normcase(backup_dir)
            if os.path.splitdrive(backup_path)[0] == os.path.splitdrive(root_path)[0]:
                if os.path.commonpath([backup_path, root_path]) == root_path:
                    raise ValueError("backup directory must be outside the media roots")

    def fail(error):
        raise error

    seen = set()
    for number, root in enumerate(roots):
        if not os.path.isdir(root.path):
            raise ValueError("media root not found: %s" % root.path)
        for folder, _, names in os.walk(root.path, onerror=fail):
            media = [name for name in names if library.kind_of(name)]
            sidecars = library.pick_sidecars(names, media,
                                            lambda sidecar, name: library.sidecar_describes(folder, sidecar, name))
            for name in sorted({existing for existing, _ in sidecars.values() if existing}):
                path = Path(folder, name)
                identity = os.path.normcase(os.path.abspath(path))
                if identity in seen:
                    continue
                seen.add(identity)
                original = path.read_bytes()
                data = json.loads(original.decode("utf-8-sig"))
                if not isinstance(data, dict):
                    raise ValueError("sidecar must contain an object: %s" % path)
                updated = places.normalize_metadata(data)
                counts["checked"] += 1
                if places.valid_location(updated.get("location")) and not updated.get("place"):
                    counts["unresolved"] += 1
                if updated == data:
                    continue
                counts["changed"] += 1
                if data.get("location") is not None and "location" not in updated:
                    counts["moved" if updated.get("place") != data.get("place") else "dropped"] += 1
                elif updated.get("place") != data.get("place"):
                    counts["filled"] += 1
                if backup_dir:
                    backup = Path(backup_dir, str(number), os.path.relpath(path, root.path))
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    with backup.open("xb") as f:
                        f.write(original)
                    if path.read_bytes() != original:
                        raise RuntimeError("sidecar changed during cleanup: %s" % path)
                    write_json(str(path), updated)
                    if path.read_bytes().decode("utf-8") != json.dumps(updated, indent=2, ensure_ascii=False) + "\n":
                        raise RuntimeError("sidecar verification failed: %s" % path)
    return dict(counts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup-dir", help="required with --apply; keep outside OneDrive and use a new directory")
    args = parser.parse_args(argv)
    if args.apply and not args.backup_dir:
        parser.error("--apply requires --backup-dir")
    cfg = config.load(args.config)
    counts = migrate(cfg.roots, args.backup_dir if args.apply else None)
    print(("Applied" if args.apply else "Dry run") + ": " + ", ".join("%s=%d" % pair for pair in counts.items()))
    return 1 if counts["unresolved"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
