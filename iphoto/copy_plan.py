"""Copy step: copies the media in plan.pickle (made by plan.py) into the <YYYY>\\<MM> layout.

For every item it writes the sidecar JSON (unless the plan says the file needs none), copies the media
next to it and sets the modified time of both files to date_taken. A video browsers cannot play is
converted to .mp4 instead of copied (video_convert.py; needs ffmpeg). The source is never moved or modified.
Everything is verified afterwards:
sidecar content, file sizes, modified times, that the sources are still in place and, with
--verify-hash, that every copied file's SHA-256 equals the digest taken when it was planned (a converted
file is checked by video_convert when it is made, and its size and hash are not compared).

Re-running (or resuming after an interruption) skips files that are already in place, because each
file is copied to a .tmp name and renamed only when complete. --sample N copies about N items; use it
with a scratch --dest to try the script out.
"""
import argparse
import os
import pickle
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import media_metadata as fo  # noqa: E402
from json_files import write_json  # noqa: E402
import photo_id  # noqa: E402
import plan as plan_module  # noqa: E402,F401  (pickle needs plan.Item / plan.Plan importable)
import video_convert  # noqa: E402


def copy_media(src, dest):
    """Copy through a temporary sibling; existing destinations must be verified by the caller."""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.exists(dest):
        return False
    tmp = dest + ".tmp"
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return True


def apply_item(item):
    if item.has_sidecar:
        write_json(item.dest_sidecar, item.sidecar)
    if not getattr(item, "convert", False):
        copy_media(item.src, item.dest_media)
    elif not os.path.exists(item.dest_media):
        video_convert.convert(item.src, item.dest_media)
    stamp = item.when.timestamp()
    for path in (item.dest_media, item.dest_sidecar):
        if os.path.exists(path):
            os.utime(path, (stamp, stamp))


def apply_items(items, log=print):
    for n, item in enumerate(items, 1):
        apply_item(item)
        if n % 250 == 0:
            log("  %d/%d" % (n, len(items)))


def verify(items, full, check_hash, preexisting=()):
    problems = []
    for i in items:
        if not os.path.isfile(i.dest_media):
            problems.append("missing media: " + i.dest_media)
        elif getattr(i, "convert", False):
            pass
        elif os.path.getsize(i.dest_media) != i.size:
            problems.append("size differs from source: " + i.dest_media)
        elif check_hash and photo_id.file_digest(i.dest_media) != i.digest:
            problems.append("content differs from source: " + i.dest_media)
        for src in i.sources:
            if not os.path.isfile(src) or os.path.getsize(src) != i.size:
                problems.append("source changed or missing: " + src)
        if not i.has_sidecar:
            if os.path.exists(i.dest_sidecar):
                problems.append("unplanned sidecar: " + i.dest_sidecar)
            if os.path.exists(i.dest_media) and abs(os.path.getmtime(i.dest_media) - i.when.timestamp()) > 2:
                problems.append("mtime is not date_taken: " + i.dest_media)
            continue
        if not os.path.isfile(i.dest_sidecar):
            problems.append("missing sidecar: " + i.dest_sidecar)
            continue
        try:
            content = fo.load_json(i.dest_sidecar)
        except ValueError as e:
            problems.append("unparseable sidecar %s: %s" % (i.dest_sidecar, e))
            continue
        if content != i.sidecar:
            problems.append("sidecar content differs from plan: " + i.dest_sidecar)
        if content.get("file") != os.path.basename(i.dest_media):
            problems.append("sidecar 'file' does not name its media: " + i.dest_sidecar)
        for path in (i.dest_media, i.dest_sidecar):
            if os.path.exists(path) and abs(os.path.getmtime(path) - i.when.timestamp()) > 2:
                problems.append("mtime is not date_taken: " + path)
    if not full:
        return problems

    # Only the folders the plan writes into: the destination root may hold other libraries.
    planned = {os.path.normcase(p) for i in items for p in (i.dest_media, i.dest_sidecar) if p != i.dest_sidecar or i.has_sidecar}
    actual = set()
    for folder in {os.path.dirname(i.dest_media) for i in items}:
        actual.update(os.path.normcase(os.path.join(folder, f)) for f in os.listdir(folder))
    actual -= set(preexisting)
    problems += ["planned but absent: " + p for p in sorted(planned - actual)[:20]]
    problems += ["present but not planned: " + p for p in sorted(actual - planned)[:20]]
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=r"D:\AllThePhotos\iPhoto_plan", help="folder holding plan.pickle")
    ap.add_argument("--dest", help="default: the destination the plan was made for")
    ap.add_argument("--sample", type=int, help="only copy about this many items (for trial runs)")
    ap.add_argument("--verify-hash", action="store_true", help="re-hash every copied file")
    args = ap.parse_args(argv)

    with open(os.path.join(args.out, "plan.pickle"), "rb") as f:
        plan = pickle.load(f)
    if plan.errors:
        print("plan has %d errors, nothing copied" % len(plan.errors))
        return 1
    items = plan.items
    if any(getattr(i, "convert", False) for i in items) and not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        print("the plan converts videos: ffmpeg and ffprobe must be on PATH; nothing copied")
        return 1
    planned_dest = plan.notes["dest"]
    dest = args.dest or planned_dest
    preexisting = plan.notes.get("preexisting", ())
    if dest != planned_dest:  # re-root the plan for a trial destination
        preexisting = ()
        for i in items:
            i.dest_media = os.path.join(dest, os.path.relpath(i.dest_media, planned_dest))
            i.dest_sidecar = os.path.join(dest, os.path.relpath(i.dest_sidecar, planned_dest))
    full = not args.sample
    if args.sample:
        items = items[::max(1, len(items) // args.sample)]
    print("copying %d media files%s -> %s" % (len(items), "" if full else " (sample)", dest))

    apply_items(items)
    problems = verify(items, full, args.verify_hash, preexisting)
    print("verification: %s" % ("OK" if not problems else "%d problems" % len(problems)))
    print("\n".join("  " + p for p in problems[:50]))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
