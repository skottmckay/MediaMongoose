"""Dry-run planner for reorganising a macOS Photos/iPhoto 'Masters' folder.

Works out, for every real media file, where its copy will live
(<dest>\\<YYYY>\\<MM>\\<YYYYMMDD-HHMMSS>.<name>.<ext>), what its sidecar JSON will contain and which
date source was used. Writes a manifest, a skipped-files list, a report, sample sidecars and a plan
snapshot (plan.pickle, used by copy_plan.py) to --out. It never touches --src or --dest.

Rules
  * AppleDouble files (names starting '._') are ignored.
  * Only files with an embedded capture date are kept: EXIF DateTimeOriginal for images, container
    creation time for videos. Files without one are skipped unless <out>\\overrides.json gives a date:
        {"2009/10-Jul-09_2/IMG_1413-Panorama.jpg": {"date_taken": "2009-06-24T10:29:47",
                                                    "date_source": "inferred"}}
    An override also replaces a date that is wrong (e.g. a UTC-only video time converted to local), and
    {"skip": "reason"} leaves a file out (reported as 'skipped_by_override').
    Keys are the source paths as written in sidecars, relative to --src. An override that matches no
    file in the plan is an error.
  * Empty and unreadable files and unsupported types (e.g. .AAE) are skipped and listed.
  * Files byte-identical to a photo already in the --flickr library are skipped (the libraries are
    merged later). Files identical to each other are copied once and every source path is recorded.
  * Folder names are not interpreted; they are only kept in 'source_paths'.
  * id is the content id from photo_id.py.
  * --sidecars all (default) writes a sidecar for every file. --sidecars needed writes one only where it
    holds something the file does not: a description, a location or an override. The viewer reads the
    date from the file's own EXIF when there is no sidecar. An override may add "original_date_taken"
    (the date the file itself carries) and it is kept in the sidecar after date_source.
  * A planned destination that already exists with a different size is an error (a re-run would skip it).
  * A video browsers cannot play (see video_convert.py: e.g. Motion-JPEG .avi, PCM audio) is planned as
    <stem>.mp4 and converted by copy_plan.py; its sidecar records the original as
    "converted_from": {"file", "sha256"} after source_paths. A source identical to the original of a
    converted Flickr video (named by such a sidecar), or of a video trimmed in the viewer ("trimmed_from"),
    counts as already in Flickr.
"""
import argparse
import collections
import csv
import datetime as dt
import json
import os
import pickle
import re
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import media_metadata as fo  # noqa: E402
import photo_id  # noqa: E402
import video_convert  # noqa: E402
from PIL import Image  # noqa: E402

IMAGE_EXTS = fo.IMAGE_EXTS
VIDEO_EXTS = fo.VIDEO_EXTS | {".mpg"}
MAX_PATH = fo.MAX_PATH
KEEP_TAGS = ("creation_time", "com.apple.quicktime.creationdate")
INVALID_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
SIDECAR_KEYS = ("id", "title", "description", "type", "file", "date_taken", "date_source",
                "location", "source_paths")
OPTIONAL_KEYS = ("original_date_taken", "converted_from")


@dataclass
class Source:
    rel: str
    path: str
    size: int
    mtime: float

    @property
    def name(self):
        return os.path.basename(self.path)

    @property
    def ext(self):
        return os.path.splitext(self.path)[1].lower()


@dataclass
class Item:
    id: str
    digest: str
    kind: str
    src: str
    sources: list
    size: int
    dest_media: str
    dest_sidecar: str
    when: dt.datetime
    date_source: str
    location: dict
    flags: list
    sidecar: dict
    has_sidecar: bool = True
    convert: bool = False  # copy_plan converts it to the .mp4 dest_media instead of copying


@dataclass
class Plan:
    items: list = field(default_factory=list)
    skipped: list = field(default_factory=list)   # dicts: rel, reason, detail, size
    ignored: int = 0                              # '._' files
    errors: list = field(default_factory=list)
    notes: dict = field(default_factory=dict)


def norm_rel(rel):
    """Source path as written in sidecars: '/' separators; the private-use character that macOS
    and SMB use for a '/' inside a folder name (U+F022) becomes '-'."""
    return rel.replace("\\", "/").replace("\uf022", "-")


def kind_of(ext):
    return "image" if ext in IMAGE_EXTS else "video" if ext in VIDEO_EXTS else None


def scan(src):
    files, ignored = [], 0
    for root, _dirs, names in os.walk(src):
        for name in names:
            if name.startswith("._"):
                ignored += 1
                continue
            path = os.path.join(root, name)
            st = os.stat(path)
            files.append(Source(os.path.relpath(path, src), path, st.st_size, st.st_mtime))
    return sorted(files, key=lambda s: norm_rel(s.rel)), ignored


# ---- probing -------------------------------------------------------------------------------

def clean_text(value):
    if isinstance(value, bytes):
        value = value.decode("utf-8", "ignore")
    return value.strip("\x00 \t\r\n") if isinstance(value, str) else ""


def probe_image(path):
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            taken = fo.parse_exif_datetime(exif.get_ifd(0x8769).get(0x9003))
            return {"taken": taken.isoformat() if taken else None,
                    "location": fo.exif_location(exif.get_ifd(0x8825)),
                    "description": clean_text(exif.get(0x010E))}
    except Exception as e:  # an odd file must not abort the plan; it is skipped and reported
        return {"error": "%s: %s" % (type(e).__name__, e)}


def probe_video(path, ffprobe):
    found = fo.probe_video(path, ffprobe)
    if "error" in found:
        return found
    return {"tags": {k: v for k, v in found["tags"].items() if k in KEEP_TAGS},
            "location": found["location"], "vcodec": found["vcodec"], "acodec": found["acodec"],
            "audio_stream": found["audio_stream"]}


def probe_source(path, size, kind, ffprobe):
    rec = {"size": size}
    if size == 0:
        rec["error"] = "empty file"
        return rec
    rec["digest"] = photo_id.file_digest(path)
    rec.update(probe_image(path) if kind == "image" else probe_video(path, ffprobe))
    return rec


def load_cache(path):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_cache(path, cache):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cache, f)


def run_parallel(jobs, workers, label, log):
    """jobs: {key: callable}. Returns {key: result}."""
    results = {}
    with ThreadPoolExecutor(workers) as pool:
        futures = {pool.submit(fn): key for key, fn in jobs.items()}
        for i, fut in enumerate(as_completed(futures), 1):
            results[futures[fut]] = fut.result()
            if i % 500 == 0:
                log("  %s %d/%d" % (label, i, len(jobs)))
    return results


def flickr_media(lib):
    """size -> [path] for every media file in the Flickr library."""
    sizes = collections.defaultdict(list)
    for root, _dirs, names in os.walk(lib):
        for name in names:
            if not name.endswith((".json", ".tmp")):
                path = os.path.join(root, name)
                sizes[os.path.getsize(path)].append(path)
    return sizes


def converted_originals(lib):
    """SHA-256 of an original -> the video it became, from the sidecars of videos that were converted to .mp4
    ('converted_from') or trimmed in the viewer ('trimmed_from', see trim.py; a copied trim keeps its
    .mov/.m4v name)."""
    found = {}
    for root, _dirs, names in os.walk(lib):
        for name in names:
            if os.path.splitext(name)[1].lower() in VIDEO_EXTS:
                sidecar = video_convert.find_sidecar(root, name)[1] or {}
                for field in ("converted_from", "trimmed_from"):
                    digest = (sidecar.get(field) or {}).get("sha256")
                    if digest:
                        found.setdefault(digest, os.path.relpath(os.path.join(root, name), lib))
    return found


def needs_conversion(kind, ext, rec):
    return kind == "video" and not video_convert.playable(ext, rec.get("vcodec"), rec.get("acodec"))


# ---- plan ----------------------------------------------------------------------------------

def resolve_date(kind, rec, override):
    """Returns (datetime, date_source, flags) or (None, reason_detail, [])."""
    if override:
        return (dt.datetime.fromisoformat(override["date_taken"]),
                override.get("date_source", "inferred"), ["date_override"])
    flags = []
    if kind == "video":
        found = fo.resolve_video_time(rec.get("tags", {}))
        if not found:
            return None, "no container creation time", []
        when, source, flag = found
        flags += [flag] if flag else []
    else:
        when, source = (dt.datetime.fromisoformat(rec["taken"]), "exif") if rec.get("taken") else (None, None)
        if not when:
            return None, "no EXIF DateTimeOriginal", []
    if not fo.MIN_YEAR <= when.year <= dt.date.today().year:
        return None, "implausible date %s" % when.isoformat(), []
    return when, source, flags


def build_plan(src, dest, flickr, overrides, ffprobe, cache=None, workers=8, log=print, sidecars="all"):
    plan = Plan()
    cache = {} if cache is None else cache
    sources, plan.ignored = scan(src)

    def skip(s, reason, detail=""):
        plan.skipped.append({"rel": norm_rel(s.rel), "reason": reason, "detail": detail, "size": s.size})

    jobs, kinds = {}, {}
    for s in sources:
        kind = kinds[s.rel] = kind_of(s.ext)
        if kind is None:
            skip(s, "unsupported_type", s.ext)
            continue
        hit = cache.get(s.rel)
        fresh = hit and hit["size"] == s.size and hit["mtime"] == s.mtime
        if fresh and kind == "video" and not hit.get("error") and (
                "vcodec" not in hit or "audio_stream" not in hit):
            fresh = False  # cached before compatible audio-track selection
        if not fresh:
            jobs[s.rel] = lambda s=s, kind=kind: {**probe_source(s.path, s.size, kind, ffprobe), "mtime": s.mtime}
    media_count = sum(1 for k in kinds.values() if k)
    log("probing %d of %d media files (%d cached)" % (len(jobs), media_count, media_count - len(jobs)))
    cache.update(run_parallel(jobs, workers, "probed", log))

    groups = collections.defaultdict(list)
    for s in sources:
        if kinds[s.rel] is None:
            continue
        rec = cache[s.rel]
        if rec.get("error"):
            skip(s, "empty_file" if s.size == 0 else "unreadable", rec["error"])
        else:
            groups[rec["digest"]].append(s)

    sizes = flickr_media(flickr) if os.path.isdir(flickr) else {}
    need = {p for g in groups.values() for p in sizes.get(g[0].size, [])}
    fjobs = {}
    for p in need:
        st = os.stat(p)
        hit = cache.get("flickr:" + p)
        if not (hit and hit["size"] == st.st_size and hit["mtime"] == st.st_mtime):
            fjobs["flickr:" + p] = lambda p=p, st=st: {"size": st.st_size, "mtime": st.st_mtime,
                                                      "digest": photo_id.file_digest(p)}
    log("hashing %d Flickr files with a matching size" % len(fjobs))
    cache.update(run_parallel(fjobs, workers, "hashed", log))
    in_flickr = {}
    for p in need:
        in_flickr.setdefault(cache["flickr:" + p]["digest"], os.path.relpath(p, flickr))
    if os.path.isdir(flickr):
        for digest, rel in converted_originals(flickr).items():
            in_flickr.setdefault(digest, rel)

    taken_names = {}
    used_overrides = set()
    for digest, members in sorted(groups.items(), key=lambda kv: norm_rel(kv[1][0].rel)):
        members.sort(key=lambda s: norm_rel(s.rel))
        first = members[0]
        kind, rec = kinds[first.rel], cache[first.rel]
        if digest in in_flickr:
            for s in members:
                skip(s, "in_flickr", in_flickr[digest])
            continue
        override = next((overrides[norm_rel(s.rel)] for s in members if norm_rel(s.rel) in overrides), None)
        used_overrides.update(norm_rel(s.rel) for s in members if norm_rel(s.rel) in overrides)
        if override and override.get("skip"):
            for s in members:
                skip(s, "skipped_by_override", override["skip"])
            continue
        when, source, flags = resolve_date(kind, rec, override)
        if when is None:
            for s in members:
                skip(s, "no_date", source)
            continue
        if len(members) > 1:
            flags.append("duplicate_sources")
        top_year = first.rel.split(os.sep)[0]
        if top_year.isdigit() and int(top_year) != when.year:
            flags.append("folder_year_differs")

        item_id = photo_id.photo_id(digest)
        original = first.name.replace("\uf022", "-")
        convert = needs_conversion(kind, first.ext, rec)
        filename = video_convert.mp4_name(original) if convert else original
        stem, ext = os.path.splitext(filename)
        media, sidecar_path = fo.dest_names(dest, filename, when)
        if media.casefold() in taken_names:
            flags.append("renamed_name_collision")
            media, sidecar_path = fo.dest_names(dest, "%s_%s%s" % (stem, item_id[:8], ext), when)
        taken_names[media.casefold()] = digest
        sidecar = {
            "id": item_id,
            "title": stem,
            "description": rec.get("description") or "",
            "type": kind,
            "file": os.path.basename(media),
            "date_taken": when.isoformat(),
            "date_source": source,
        }
        if override and override.get("original_date_taken"):
            sidecar["original_date_taken"] = override["original_date_taken"]
        sidecar["location"] = rec.get("location")
        sidecar["source_paths"] = [norm_rel(s.rel) for s in members]
        if convert:
            sidecar["converted_from"] = {"file": original, "sha256": digest}
            flags.append("converted")
        has_sidecar = sidecars == "all" or bool(override or rec.get("description") or rec.get("location"))
        plan.items.append(Item(item_id, digest, kind, first.path, [s.path for s in members], first.size,
                               media, sidecar_path, when, source, rec.get("location"), flags, sidecar,
                               has_sidecar, convert))

    ids = collections.Counter(i.id for i in plan.items)
    plan.errors += ["id clash between different files: %s" % k for k, n in ids.items() if n > 1]
    for i in plan.items:
        if len(i.dest_sidecar) > MAX_PATH:
            plan.errors.append("path too long (%d): %s" % (len(i.dest_sidecar), i.dest_sidecar))
        if INVALID_NAME.search(os.path.basename(i.dest_media)):
            plan.errors.append("invalid file name: %s" % i.dest_media)
        if [k for k in i.sidecar if k not in OPTIONAL_KEYS] != list(SIDECAR_KEYS):
            plan.errors.append("unexpected sidecar keys: %s" % i.dest_media)
        for path in [i.dest_media] + ([i.dest_sidecar] if i.has_sidecar else []):
            if not os.path.exists(path):
                continue
            # media already there is from an interrupted run (a converted file's size cannot be predicted)
            if path != i.dest_media or not (i.convert or os.path.getsize(path) == i.size):
                plan.errors.append("destination already exists: %s" % path)
    unused = set(overrides) - used_overrides
    plan.errors += ["override matches no file in the plan: %s" % k for k in sorted(unused)]
    plan.notes = {"scanned": len(sources), "flickr_files": sum(len(v) for v in sizes.values()), "dest": dest,
                  "preexisting": existing_files({os.path.dirname(i.dest_media) for i in plan.items})}
    plan.items.sort(key=lambda i: (i.when, i.dest_media))
    return plan


def existing_files(folders):
    """Files already in the destination folders when the plan was made (other libraries share the
    destination root), so that verification does not count them as strays."""
    return sorted(os.path.normcase(os.path.join(f, n)) for f in folders if os.path.isdir(f)
                  for n in os.listdir(f))


# ---- reporting -----------------------------------------------------------------------------

def build_report(plan, args):
    count = lambda it: dict(sorted(collections.Counter(it).items(), key=lambda kv: (-kv[1], str(kv[0]))))
    reasons = collections.Counter(s["reason"] for s in plan.skipped)
    L = ["DRY RUN - nothing under %s was created or modified" % args.dest, ""]
    L.append("== inputs")
    L.append("'._' files ignored: %d" % plan.ignored)
    L.append("real files scanned: %d" % plan.notes["scanned"])
    L.append("to copy: %d media files (%s), covering %d source files" % (
        len(plan.items), count(i.kind for i in plan.items), sum(len(i.sources) for i in plan.items)))
    L.append("skipped: %d  %s" % (len(plan.skipped), dict(reasons)))
    L.append("sidecars to write: %d of %d" % (sum(i.has_sidecar for i in plan.items), len(plan.items)))
    L.append("")
    L.append("== dates")
    L.append("by source: %s" % count(i.date_source for i in plan.items))
    L.append("flags: %s" % count(f for i in plan.items for f in i.flags))
    for flag in ("utc_marker_treated_as_local", "renamed_name_collision"):
        L.append("  %s: %s" % (flag, [i.sidecar["source_paths"][0] for i in plan.items if flag in i.flags][:60]))
    L.append("  date_override:")
    for i in plan.items:
        if "date_override" in i.flags:
            L.append("    %s -> %s (%s)" % (i.sidecar["source_paths"][0], i.when.isoformat(), i.date_source))
    L.append("")
    L.append("== duplicates")
    dupes = [i for i in plan.items if len(i.sources) > 1]
    L.append("identical groups copied once: %d" % len(dupes))
    for i in dupes:
        L.append("  %s <- %s" % (i.id, i.sidecar["source_paths"]))
    L.append("")
    L.append("== already in the Flickr library (skipped)")
    L.append("%d files; %d Flickr media files scanned" % (reasons["in_flickr"], plan.notes["flickr_files"]))
    L.append("")
    L.append("== videos converted to .mp4 (browsers cannot play them as they are)")
    converted = [i for i in plan.items if i.convert]
    L.append("%d files, %.1f MB" % (len(converted), sum(i.size for i in converted) / 1e6))
    for i in converted[:60]:
        L.append("  %s -> %s" % (i.sidecar["source_paths"][0], os.path.basename(i.dest_media)))
    L.append("")
    L.append("== locations")
    L.append("by source: %s" % count((i.location or {}).get("source", "none") for i in plan.items))
    L.append("descriptions kept: %s" % [(i.sidecar["source_paths"][0], i.sidecar["description"])
                                        for i in plan.items if i.sidecar["description"]])
    L.append("")
    L.append("== layout")
    L.append("per year: %s" % sorted(collections.Counter(i.when.year for i in plan.items).items()))
    L.append("longest destination path: %d chars (limit %d)" % (
        max((len(i.dest_sidecar) for i in plan.items), default=0), MAX_PATH))
    L.append("")
    L.append("== skipped (not in Flickr)  [full list: skipped.csv]")
    for reason in sorted(reasons):
        if reason != "in_flickr":
            L.append("%s: %d" % (reason, reasons[reason]))
            for s in [s for s in plan.skipped if s["reason"] == reason][:12]:
                L.append("    %s  (%s)" % (s["rel"], s["detail"]))
    L.append("")
    L.append("== errors: %d" % len(plan.errors))
    L.extend("  " + e for e in plan.errors[:50])
    return L


def pick_samples(items):
    picks = {}
    for i in items:
        keys = ["%s/date:%s" % (i.kind, i.date_source), "location:%s" % (i.location or {}).get("source", "none")]
        keys += ["flag:" + f for f in i.flags]
        if i.sidecar["description"]:
            keys.append("has_description")
        for key in keys:
            picks.setdefault(key, i)
    return {k: {"media": i.dest_media, "sidecar": i.dest_sidecar, "content": i.sidecar}
            for k, i in sorted(picks.items())}


def write_outputs(plan, report, out):
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "manifest.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "type", "src", "extra_sources", "dest_media", "date_taken", "date_source",
                    "location_source", "lat", "lon", "flags", "sidecar"])
        for i in plan.items:
            loc = i.location or {}
            w.writerow([i.id, i.kind, i.sidecar["source_paths"][0], len(i.sources) - 1, i.dest_media,
                        i.when.isoformat(), i.date_source, loc.get("source", ""), loc.get("lat", ""),
                        loc.get("lon", ""), ";".join(i.flags), "yes" if i.has_sidecar else "no"])
    with open(os.path.join(out, "skipped.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["src", "reason", "detail", "size"])
        w.writerows([s["rel"], s["reason"], s["detail"], s["size"]] for s in plan.skipped)
    with open(os.path.join(out, "sample_sidecars.json"), "w", encoding="utf-8") as f:
        json.dump(pick_samples(plan.items), f, indent=1, ensure_ascii=False)
    with open(os.path.join(out, "report.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")
    with open(os.path.join(out, "plan.pickle"), "wb") as f:
        pickle.dump(plan, f)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", default=r"X:\Pictures\Photos Library.photoslibrary\Masters")
    ap.add_argument("--dest", default=r"D:\AllThePhotos")
    ap.add_argument("--flickr", default=r"D:\OneDrive\Pictures\Flickr")
    ap.add_argument("--out", default=r"D:\AllThePhotos\iPhoto_plan")
    ap.add_argument("--sidecars", choices=("all", "needed"), default="all",
                    help="all: a sidecar for every file; needed: only where it adds something (see above)")
    ap.add_argument("--overrides", help="default: <out>\\overrides.json")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args(argv)

    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        ap.error("ffprobe not found on PATH")
    overrides_path = args.overrides or os.path.join(args.out, "overrides.json")
    overrides = fo.load_json(overrides_path) if os.path.exists(overrides_path) else {}
    cache_path = os.path.join(args.out, "probe_cache.json")
    cache = load_cache(cache_path)

    plan = build_plan(args.src, args.dest, args.flickr, overrides, ffprobe, cache, args.workers,
                      sidecars=args.sidecars)
    save_cache(cache_path, cache)
    report = build_report(plan, args)
    write_outputs(plan, report, args.out)
    print("\n".join(report))
    return 1 if plan.errors else 0


if __name__ == "__main__":
    import plan as _module  # so plan.pickle refers to plan.Item, not __main__.Item
    sys.exit(_module.main())
