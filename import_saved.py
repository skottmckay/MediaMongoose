"""One-off: turn the trip folders in 'Saved pictures' into Collections and link them to the Camera Roll originals.

    python import_saved.py [--config config.json] [--exclude NAME ...] [--apply]

* Every top-level folder of Saved pictures (except the excluded ones) becomes the collection 'saved-<folder>'.
  Its photos get a sidecar (and so an id) when they do not have one yet; loose files get one only if they match.
* A Saved photo with a byte-identical Camera Roll copy shares its id with it. Both get sidecars, the tags of the two
  are merged so they match, and any other field that one has filled in (title, ...) is copied to the other when
  that one has it empty.
* A different file with the same name or taken at the same second is probably an edited copy of a Camera Roll
  photo; when there is exactly one such candidate the two are synced the same way and the Saved sidecar also
  records 'copied_from': <the original's id>.
Without --apply nothing is written. Re-running is safe: collections are topped up, sidecars are kept.
"""
import argparse
import collections
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import collection_store  # noqa: E402
import config  # noqa: E402
import library  # noqa: E402
from repo_modules import photo_id  # noqa: E402

SAVED_ROOT, CAMERA_ROOT = "Saved pictures", "Camera Roll"
DEFAULT_EXCLUDE = ("Receipts", "Apple TV Photo Cache")
SYNC_FIELDS = ("title", "description", "people", "event", "place", "notes", "rating", "favorite", "location")


def trip_of(rel):
    """The top-level folder of a path relative to the root, or None for a loose file."""
    head, sep, _ = rel.replace("/", "\\").partition("\\")
    return head if sep else None


def collection_id(folder):
    return "saved-" + (re.sub(r"[^a-z0-9]+", "-", folder.lower()).strip("-") or "folder")


def stem(item):
    return os.path.splitext(os.path.basename(item.path))[0].lower()


def empty(value):
    return value in (None, "", [], {})


class Digests:
    def __init__(self):
        self.cache = {}

    def __call__(self, item):
        if item.path not in self.cache:
            self.cache[item.path] = photo_id.photo_id(photo_id.file_digest(item.path))
        return self.cache[item.path]


def group_saved(items, exclude):
    """(trip folder -> items, loose items, items in excluded folders)."""
    skip = {e.lower() for e in exclude}
    trips, loose, skipped = collections.defaultdict(list), [], []
    for item in items:
        trip = trip_of(item.rel)
        if trip is None:
            loose.append(item)
        elif trip.lower() in skip:
            skipped.append(item)
        else:
            trips[trip].append(item)
    return dict(trips), loose, skipped


def find_matches(saved, camera, digest):
    """(exact [(saved, camera)], similar [(saved, camera)], saved items that could not be read)."""
    by_stem, by_second = collections.defaultdict(list), collections.defaultdict(list)
    for c in camera:
        if c.local:
            by_stem[stem(c)].append(c)
            by_second[c.date.replace(microsecond=0)].append(c)
    exact, similar, unread = [], [], []
    for s in saved:
        candidates = list({c.key: c for c in by_stem[stem(s)] + by_second[s.date.replace(microsecond=0)]}.values())
        if not candidates:
            continue
        if not s.local:
            unread.append(s)
            continue
        same = [c for c in candidates if digest(c) == digest(s)]
        if same:
            exact.append((s, same[0]))
        elif len(candidates) == 1:
            similar.append((s, candidates[0]))
    return exact, similar, unread


def as_list(value):
    return [] if empty(value) else list(value) if isinstance(value, list) else [value]


def sync_pair(index, a, b):
    """Makes both items' sidecars exist, gives both the merged tags, and copies each other field that only one of
    them has filled in."""
    data_a, data_b = index.ensure_sidecar(a), index.ensure_sidecar(b)
    tags = list(dict.fromkeys(as_list(data_a.get("tags")) + as_list(data_b.get("tags"))))
    for target, data_target, data_source in ((a, data_a, data_b), (b, data_b, data_a)):
        changes = {f: data_source[f] for f in SYNC_FIELDS if empty(data_target.get(f)) and not empty(data_source.get(f))}
        if tags and as_list(data_target.get("tags")) != tags:
            changes["tags"] = tags
        if changes:
            index.update_meta(target, changes)


def apply(index, store, trips, exact, similar):
    created = extended = 0
    for folder, items in sorted(trips.items()):
        ids = [index.ensure_sidecar(i)["id"] for i in items if i.local]
        cid = collection_id(folder)
        if store.get(cid) is None:
            store.create(folder, ids, cid=cid, source="saved:" + folder)
            created += 1
        elif store.add(cid, ids):
            extended += 1
    for saved, camera in exact:
        sync_pair(index, saved, camera)
    for saved, camera in similar:
        sync_pair(index, saved, camera)
        index.update_meta(saved, {"copied_from": index.ensure_sidecar(camera)["id"]})
    return created, extended


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config")
    parser.add_argument("--exclude", nargs="*", default=list(DEFAULT_EXCLUDE), help="folders to leave out")
    parser.add_argument("--apply", action="store_true", help="write sidecars and collections (default: dry run)")
    args = parser.parse_args(argv)

    cfg = config.load(args.config)
    index = library.Index(cfg)
    index.scan()
    saved = [i for i in index.items if i.root == SAVED_ROOT]
    camera = [i for i in index.items if i.root == CAMERA_ROOT]
    trips, loose, skipped = group_saved(saved, args.exclude)
    exact, similar, unread = find_matches(saved, camera, Digests())
    store = collection_store.CollectionStore(cfg.collections_dir)

    print("%d Saved pictures items: %d in %d trip folders, %d loose, %d in excluded folders (%s)" % (
        len(saved), sum(map(len, trips.values())), len(trips), len(loose), len(skipped), ", ".join(args.exclude)))
    for folder, items in sorted(trips.items()):
        offline = sum(not i.local for i in items)
        print("  %-32s %4d photos%s  [%s]" % (folder, len(items), ", %d online-only (skipped)" % offline if offline else "",
                                              "exists" if store.get(collection_id(folder)) else "new"))
    print("Camera Roll matches: %d identical, %d probably edited copies, %d not checked (online-only)" % (
        len(exact), len(similar), len(unread)))
    for label, pairs in (("identical", exact), ("edited?", similar)):
        for s, c in pairs:
            print("  %-9s %s  <->  %s" % (label, s.rel, c.rel))
    if not args.apply:
        print("Dry run: nothing written. Add --apply to create the collections and sidecars in %s." % cfg.collections_dir)
        return 0
    created, extended = apply(index, store, trips, exact, similar)
    print("Created %d collection(s), topped up %d; linked %d identical and %d edited copies." % (
        created, extended, len(exact), len(similar)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
