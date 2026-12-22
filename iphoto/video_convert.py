"""Checked video conversion helpers for managed Import and playback.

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

The caller supplies separate source and output paths, controls cloud downloads and manages metadata,
publication and recovery. Conversion does not modify or delete the source.
"""
import datetime as dt
import os
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import media_metadata as fo  # noqa: E402
import programs  # noqa: E402

NATIVE_CONTAINERS = {".mp4", ".m4v", ".mov"}
NATIVE_VIDEO = {"h264", "hevc"}
NATIVE_AUDIO = fo.BROWSER_AUDIO_CODECS | {None}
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
