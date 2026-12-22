"""Turns videos that browsers cannot play into .mp4 files they can, keeping the date and place they carry.

A browser plays a video as it is when the file is .mp4, .m4v or .mov with H.264 or HEVC video and AAC, MP3 or
no audio (HEVC needs a browser that supports it, as Edge on Windows does). Anything else - the Motion-JPEG
.avi/.mov clips of old cameras, PCM audio - is converted to <stem>.mp4:
  * H.264/HEVC video with other audio: the video is copied untouched and only the audio becomes AAC;
  * any other video: H.264 at CRF 18 (preset slow), visually near-identical to the original, and AAC audio.
The container creation time is written once, as the wall-clock time the original shows (an AVI's time has no
time zone; readers here take a 'Z' time as local, see media_metadata.resolve_video_time). iPhone tags (place,
creation date, camera) are kept. Extra data tracks (e.g. iPhone motion metadata) are dropped.
When a video has multiple audio tracks, a compatible AAC/MP3 track is selected if present; an optional
APAC spatial track does not make an otherwise playable video need conversion. Conversions retain the
selected audio as one AAC track, not the extra spatial audio track.

A converted file is checked before it is used: H.264/HEVC video, AAC audio if the original had sound, the same
length, the same date and place as read from the original, and a full decode without errors. It is written
under a temporary name and renamed when complete, and gets the original's modified time.

    python video_convert.py <folder>...           list what would be converted; nothing is changed
    python video_convert.py <folder>... --apply   convert in place: <stem>.mp4 is written next to the
                                                  original, its sidecar updated and the original moved to
                                                  the Recycle Bin

The sidecar of a converted file (<stem>.json, or <name>.json which becomes <stem>.mp4.json) names the new file
in 'file' and records the original as 'converted_from': {"file": <original name>, "sha256": <its SHA-256>},
so plan.py still recognises a copy of the original as a duplicate. A file without a sidecar does not get one.
OneDrive online-only files are listed and left alone: converting them would download them.
plan.py and copy_plan.py use the same conversion when merging a folder.
"""
import argparse
import datetime as dt
import os
import shutil
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import media_metadata as fo  # noqa: E402
from json_files import write_json  # noqa: E402
import photo_id  # noqa: E402
import programs  # noqa: E402

NATIVE_CONTAINERS = {".mp4", ".m4v", ".mov"}
NATIVE_VIDEO = {"h264", "hevc"}
NATIVE_AUDIO = fo.BROWSER_AUDIO_CODECS | {None}
VIDEO_EXTS = fo.VIDEO_EXTS | {".mpg"}
ONLINE_ONLY = 0x1000 | 0x400000  # OFFLINE | RECALL_ON_DATA_ACCESS (RECALL_ON_OPEN is set on local files too)
H264 = ["-c:v", "libx264", "-preset", "slow", "-crf", "18", "-pix_fmt", "yuv420p",
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]
AAC = ["-c:a", "aac", "-b:a", "160k"]
LENGTH_SLACK = 0.5  # seconds a converted file's length may differ by (or 2% of a long clip)


class ConversionError(Exception):
    pass


def playable(ext, vcodec, acodec, hevc=True):
    """True when a browser plays the file as it is. hevc: whether the browser decodes HEVC."""
    ok = hevc if vcodec == "hevc" else vcodec == "h264"
    return ext.lower() in NATIVE_CONTAINERS and ok and acodec in NATIVE_AUDIO


def mp4_name(name):
    return os.path.splitext(name)[0] + ".mp4"


def tools(ffmpeg=None, ffprobe=None):
    ffmpeg, ffprobe = ffmpeg or programs.find("ffmpeg"), ffprobe or programs.find("ffprobe")
    if not (ffmpeg and ffprobe):
        raise ConversionError("ffmpeg and ffprobe were not found; install FFmpeg and restart the viewer")
    return ffmpeg, ffprobe


def probe(path, ffprobe):
    found = fo.probe_video(path, ffprobe)
    if "error" in found:
        raise ConversionError("cannot read %s: %s" % (path, found["error"]))
    return found


def reads_as(found):
    """The date and place the tools here read from a video's tags."""
    when = fo.resolve_video_time(found["tags"])
    return (when[0] if when else None), found["location"]


def command(ffmpeg, src, out, found):
    audio = found.get("audio_stream")
    args = [ffmpeg, "-v", "error", "-y", "-i", src, "-map", "0:v:0",
            "-map", "0:a:0?" if audio is None else "0:%d" % audio]
    if found["vcodec"] in NATIVE_VIDEO:
        args += ["-c:v", "copy"] + (["-tag:v", "hvc1"] if found["vcodec"] == "hevc" else [])
    else:
        args += H264
    return args + AAC + keep_tags(found) + ["-f", "mp4", out]


def keep_tags(found):
    """ffmpeg output options that carry the date, place and camera of the probed original into an .mp4."""
    args = ["-map_metadata", "0"]
    raw = found["tags"].get("creation_time")
    created = fo.resolve_video_time({"creation_time": raw}) if raw else None
    if created:
        # Without this ffmpeg reads an AVI's zone-less time as local and stores it as UTC (shifting it)
        clock = created[0]
        utc = clock.astimezone(dt.timezone.utc) if clock.tzinfo else clock
        args += ["-metadata", "creation_time=%sZ" % utc.replace(tzinfo=None).isoformat()]
        if clock.tzinfo and not found["tags"].get("com.apple.quicktime.creationdate"):
            args += ["-metadata", "com.apple.quicktime.creationdate=%s" % clock.isoformat()]
    flags = "+faststart"
    if ((created and created[0].tzinfo)
            or any(k.startswith("com.apple.quicktime.") or k == "location" for k in found["tags"])):
        flags += "+use_metadata_tags"  # keeps a phone's place (and an iPhone's creation date and camera)
        args += ["-metadata", "major_brand=", "-metadata", "minor_version=", "-metadata", "compatible_brands="]
    return args + ["-movflags", flags]


def check(found, path, ffmpeg, ffprobe):
    """Problems with the converted file at path, compared with the original's probe `found`."""
    got = probe(path, ffprobe)
    problems = []
    if got["vcodec"] not in NATIVE_VIDEO:
        problems.append("video is %s" % got["vcodec"])
    if got["acodec"] != (None if found["acodec"] is None else "aac"):
        problems.append("audio is %s (original %s)" % (got["acodec"], found["acodec"]))
    if found["duration"] and abs((got["duration"] or 0) - found["duration"]) > max(LENGTH_SLACK, 0.02 * found["duration"]):
        problems.append("length %.2fs, original %.2fs" % (got["duration"] or 0, found["duration"]))
    if reads_as(got) != reads_as(found):
        problems.append("date/place read as %s, original %s" % (reads_as(got), reads_as(found)))
    decode = subprocess.run([ffmpeg, "-v", "error", "-xerror", "-i", path, "-f", "null", "-"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            **programs.subprocess_options())
    if decode.returncode or decode.stderr.strip():
        problems.append("does not decode cleanly: %s" % decode.stderr.strip()[-300:])
    return problems


def convert(src, out, ffmpeg=None, ffprobe=None, found=None):
    """Writes the converted copy of src to out, which must not exist. out appears only once it is complete and
    checked, with src's modified time. Raises ConversionError."""
    ffmpeg, ffprobe = tools(ffmpeg, ffprobe)
    found = found or probe(src, ffprobe)
    if os.path.exists(out):
        raise ConversionError("%s already exists" % out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = "%s.%s.tmp" % (out, uuid.uuid4().hex[:8])
    try:
        proc = subprocess.run(command(ffmpeg, src, tmp, found), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", **programs.subprocess_options())
        if proc.returncode:
            raise ConversionError("ffmpeg failed on %s: %s" % (src, proc.stderr.strip()[-300:]))
        problems = check(found, tmp, ffmpeg, ffprobe)
        if problems:
            raise ConversionError("%s: %s" % (src, "; ".join(problems)))
        st = os.stat(src)
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


# ---- converting a library folder in place ----------------------------------------------------

def find_sidecar(folder, name):
    """(sidecar file name, its content) for media `name`, or (None, None): <name>.json or <stem>.json whose
    'file' (if any) names it, as the viewer pairs them."""
    lower = {n.lower(): n for n in os.listdir(folder)}
    for candidate in (name + ".json", os.path.splitext(name)[0] + ".json"):
        hit = lower.get(candidate.lower())
        if hit:
            data = fo.load_json(os.path.join(folder, hit))
            if str(data.get("file", name)).lower() == name.lower():
                return hit, data
    return None, None


def relink_sidecar(folder, sidecar, data, old, new, digest):
    """Points the sidecar at the converted file and records the original; keeps its modified time."""
    path = os.path.join(folder, sidecar)
    st = os.stat(path)
    if "file" in data:
        data["file"] = new
    data["converted_from"] = {"file": old, "sha256": digest}
    target = os.path.join(folder, new + ".json") if sidecar.lower() == (old + ".json").lower() else path
    write_json(target, data)
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
    if target != path:
        os.remove(path)
    return os.path.basename(target)


def convert_in_place(path, ffmpeg=None, ffprobe=None, delete=None):
    """Converts path to <stem>.mp4 beside it, updates its sidecar and deletes the original (to the Recycle Bin
    unless `delete` is given). Returns a summary dict."""
    ffmpeg, ffprobe = tools(ffmpeg, ffprobe)
    folder, name = os.path.split(path)
    new = mp4_name(name)
    if new.lower() == name.lower():
        raise ConversionError("%s is already named .mp4; convert it by hand" % path)
    sidecar, data = find_sidecar(folder, name)
    digest = photo_id.file_digest(path)
    size, started = os.path.getsize(path), time.time()
    convert(path, os.path.join(folder, new), ffmpeg, ffprobe)
    new_sidecar = relink_sidecar(folder, sidecar, data, name, new, digest) if sidecar else None
    if delete is None:
        from send2trash import send2trash as delete
    delete(path)
    return {"path": path, "new": new, "sidecar": new_sidecar, "size": size,
            "new_size": os.path.getsize(os.path.join(folder, new)), "seconds": time.time() - started}


def candidates(folders, ffprobe):
    """Yields (path, probe or None, reason) for each video under the folders that needs converting
    (reason None) or cannot be looked at ('online-only' / an error)."""
    for top in folders:
        for root, dirs, names in os.walk(top):
            dirs.sort()
            for name in sorted(names):
                ext = os.path.splitext(name)[1].lower()
                if ext not in VIDEO_EXTS:
                    continue
                path = os.path.join(root, name)
                if getattr(os.stat(path), "st_file_attributes", 0) & ONLINE_ONLY:
                    yield path, None, "online-only"
                    continue
                try:
                    found = probe(path, ffprobe)
                except ConversionError as e:
                    yield path, None, str(e)
                    continue
                if not playable(ext, found["vcodec"], found["acodec"]):
                    yield path, found, None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folders", nargs="+")
    ap.add_argument("--apply", action="store_true", help="convert (default: only list)")
    ap.add_argument("--workers", type=int, default=2, help="conversions at a time (ffmpeg is multi-threaded)")
    args = ap.parse_args(argv)
    try:
        ffmpeg, ffprobe = tools()
    except ConversionError as e:
        ap.error(str(e))

    todo, skipped = [], []
    for path, found, reason in candidates(args.folders, ffprobe):
        if reason:
            skipped.append((path, reason))
            continue
        todo.append(path)
        folder, name = os.path.split(path)
        sidecar = find_sidecar(folder, name)[0]
        clash = " ALREADY EXISTS" if os.path.exists(os.path.join(folder, mp4_name(name))) else ""
        print("%-9s %s/%s %6.1f MB %6.1fs  sidecar: %s  -> %s%s" % (
            "audio" if found["vcodec"] in NATIVE_VIDEO else "re-encode", found["vcodec"], found["acodec"],
            os.path.getsize(path) / 1e6, found["duration"] or 0, sidecar or "-", mp4_name(name), clash))
        print("          %s" % path)
    for path, reason in skipped:
        print("skipped (%s): %s" % (reason, path))
    total = sum(os.path.getsize(p) for p in todo)
    print("%d to convert (%.2f GB), %d skipped" % (len(todo), total / 1e9, len(skipped)))
    if not args.apply or not todo:
        return 0

    done, failed = [], []
    with ThreadPoolExecutor(args.workers) as pool:
        futures = {pool.submit(convert_in_place, p, ffmpeg, ffprobe): p for p in todo}
        for n, fut in enumerate(as_completed(futures), 1):
            try:
                r = fut.result()
            except Exception as e:  # one bad file must not stop the rest; its original is left in place
                failed.append((futures[fut], e))
                print("[%d/%d] FAILED %s: %s" % (n, len(todo), futures[fut], e), flush=True)
                continue
            done.append(r)
            print("[%d/%d] %s -> %s  %.1f -> %.1f MB  %.0fs" % (n, len(todo), os.path.basename(r["path"]), r["new"],
                  r["size"] / 1e6, r["new_size"] / 1e6, r["seconds"]), flush=True)
    print("converted %d: %.2f GB -> %.2f GB; failed %d" % (
        len(done), sum(r["size"] for r in done) / 1e9, sum(r["new_size"] for r in done) / 1e9, len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
