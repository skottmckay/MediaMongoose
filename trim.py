"""Cuts a video down to the part between two times (App.trim in server.py swaps it in).

Times are whole seconds, typed as '75' (seconds) or '1:15' (minutes:seconds).

A .mov, .mp4 or .m4v is cut without encoding it again when it can be: its video and sound are copied, from the
last key frame at or before the start, into a file of the same name and format. That takes seconds and leaves
the picture untouched, but a copy can only begin at a key frame, so it starts a little early (an iPhone video has
a key frame about every second; one ffmpeg made, every few seconds), at most MAX_EARLY seconds; it may also run
a few frames past the end.

Otherwise - another format, no key frame close enough before the start, a copy that would keep the whole video,
or a copy that fails its check - the part is encoded again, exactly, as <stem>.mp4. HEVC stays HEVC (x265 CRF
20, keeping 10-bit HDR); anything else becomes H.264 (x264 CRF 18). Both use preset 'fast', about real time for
1080p30. A rotated phone video is stored upright. AAC sound is copied, other sound becomes AAC.

Either way only the video and the sound that plays are kept: extra tracks (an iPhone's spatial audio, motion
data) are dropped, and so is Dolby Vision metadata except in a copied .mp4/.m4v. The date, place and camera tags
are kept as video_convert keeps them, and the result is checked.
"""
import json
import math
import os
import re
import subprocess
import sys
from fractions import Fraction

import programs
from repo_modules import video_convert

COPY_FORMATS = {".mov": "mov", ".mp4": "mp4", ".m4v": "mp4"}  # ffmpeg's own "m4v" muxer writes raw video
MAX_EARLY = 2  # seconds a copy may start before the start asked for; further and the part is encoded again
EDGE = "3"  # seconds decoded at each end of a copy to check it (the rest is the original's video, unchanged)
TIME = re.compile(r"(\d{1,6})(?::(\d{1,2}))?")
HEVC = ["-c:v", "libx265", "-preset", "fast", "-crf", "20", "-tag:v", "hvc1", "-x265-params", "log-level=error"]
H264 = ["-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]


class TrimError(ValueError):
    pass


def parse_time(value):
    """Whole seconds from 75 or '75' (seconds) or '1:15' (minutes:seconds); None when blank."""
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    m = TIME.fullmatch(value.strip()) if isinstance(value, str) else None
    if not m or m[2] is not None and int(m[2]) >= 60:
        raise TrimError("“%s” is not a time: type seconds (75) or minutes:seconds (1:15)" % value)
    return int(m[1]) * 60 + int(m[2]) if m[2] is not None else int(m[1])


def fmt(seconds):
    return "%d:%02d" % divmod(int(seconds), 60)


def span(start, end, duration):
    """(start, end) of the part to keep, in seconds; an end that is blank or past the end of the video is its
    end (the length, which need not be whole seconds)."""
    if not duration:
        raise TrimError("cannot tell how long this video is")
    start = start or 0
    end = duration if end is None or end >= duration else end
    if start >= duration:
        raise TrimError("the start is past the end: the video is %s long" % fmt(duration))
    if end <= start:
        raise TrimError("the end must be after the start")
    if start == 0 and end == duration:
        raise TrimError("that is the whole video, so there is nothing to trim")
    return start, end


def streams(found):
    """ffmpeg -map options for the video and the sound that plays (the track a browser would choose)."""
    audio = found.get("audio_stream")
    return ["-map", "0:v:0", "-map", "0:a:0?" if audio is None else "0:%d" % audio]


def command(ffmpeg, src, out, found, start, end, to_end):
    args = [ffmpeg, "-v", "error", "-y", "-ss", str(start)] + ([] if to_end else ["-to", str(end)])
    args += ["-i", src] + streams(found)
    args += HEVC if found["vcodec"] == "hevc" else H264
    args += ["-c:a", "copy"] if found["acodec"] == "aac" else video_convert.AAC
    return args + video_convert.keep_tags(found) + ["-f", "mp4", out]


def copy_command(ffmpeg, src, out, found, key, end):
    fmt = COPY_FORMATS[os.path.splitext(src)[1].lower()]
    args = [ffmpeg, "-v", "error", "-y"]
    if key:
        # ffmpeg seeks to the key frame at or before -ss and drops one that would then start before 0, so -ss is
        # the key frame's time rounded up, never down
        args += ["-ss", "%d.%06d" % divmod(math.ceil(key * 1000000), 1000000)]
    args += ([] if end == found["duration"] else ["-to", str(end)]) + ["-i", src] + streams(found) + ["-c", "copy"]
    if fmt == "mp4":
        args += ["-strict", "unofficial"]  # keeps Dolby Vision metadata, which the mov muxer cannot write
    return args + video_convert.keep_tags(found) + ["-f", fmt, out]


def keyframe(src, t, ffprobe):
    """Exact seconds (a Fraction) from the beginning of src to its last video key frame at or before t seconds,
    or None if ffprobe cannot tell."""
    def probe(*args):
        proc = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", *args, "-of", "json", src],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              **programs.subprocess_options())
        return json.loads(proc.stdout) if not proc.returncode else {}

    try:
        info = probe("-show_entries", "format=start_time:stream=time_base")
        base, begin = Fraction(info["streams"][0]["time_base"]), Fraction(info["format"]["start_time"])
        # The packets from a little before t to just after it: a seek to near a key frame can land on the one
        # before, so where it lands is not the answer. The times are timestamps, which need not start at 0.
        window = "%.6f%%%.6f" % (begin + max(t - MAX_EARLY - 1, 0), begin + t + 1)
        packets = probe("-read_intervals", window, "-show_entries", "packet=pts,flags").get("packets", [])
        keys = [int(p["pts"]) * base - begin for p in packets if "pts" in p and p["flags"].startswith("K")]
    except (ValueError, KeyError, IndexError, TypeError, ZeroDivisionError):
        return None
    return max((k for k in keys if k <= t), default=None)


def copy_start(src, found, start, end, ffprobe):
    """Where a copy of the part from start to end would begin (see keyframe), or None when the part has to be
    encoded again: src is not .mov/.mp4/.m4v, its key frame is more than MAX_EARLY before start, or a copy would
    keep the whole video."""
    if os.path.splitext(src)[1].lower() not in COPY_FORMATS:
        return None
    key = keyframe(src, start, ffprobe) if start else Fraction(0)
    if key is None or start - key > MAX_EARLY:
        return None
    key = max(key, Fraction(0))
    return None if key == 0 and end == found["duration"] else key


def measure(src, start, end, ffprobe):
    """(probe of src, start, end, copy start) of the part of src to keep (see span and copy_start). Raises
    TrimError."""
    try:
        found = video_convert.probe(src, ffprobe)
    except video_convert.ConversionError as e:
        raise TrimError(str(e)) from None
    start, end = span(start, end, found["duration"])
    return found, start, end, copy_start(src, found, start, end, ffprobe)


def copy_problems(found, path, length, ffmpeg, ffprobe):
    """Problems with the copy at path, which should be `length` seconds of the original probed as `found`."""
    got = video_convert.probe(path, ffprobe)
    problems = []
    if (got["vcodec"], got["acodec"]) != (found["vcodec"], found["acodec"]):
        problems.append("video/sound are %s/%s, original %s/%s" % (got["vcodec"], got["acodec"], found["vcodec"],
                                                                   found["acodec"]))
    if abs((got["duration"] or 0) - length) > max(video_convert.LENGTH_SLACK, 0.02 * length):
        problems.append("length %.2fs, expected %.2fs" % (got["duration"] or 0, length))
    if video_convert.reads_as(got) != video_convert.reads_as(found):
        problems.append("date/place read as %s, original %s" % (video_convert.reads_as(got),
                                                                video_convert.reads_as(found)))
    for edge in (["-t", EDGE], ["-sseof", "-" + EDGE]):
        decode = subprocess.run([ffmpeg, "-v", "error", "-xerror", *edge, "-i", path, "-f", "null", "-"],
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                **programs.subprocess_options())
        if decode.returncode or decode.stderr.strip():
            problems.append("does not decode cleanly: %s" % decode.stderr.strip()[-300:])
            break
    return problems


def write(args, out, check):
    """Runs ffmpeg `args` to write out, then check() -> problems. out is removed if anything fails."""
    try:
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              **programs.subprocess_options())
        if proc.returncode:
            raise TrimError("ffmpeg failed: %s" % proc.stderr.strip()[-300:])
        problems = check()
        if problems:
            raise TrimError("the trimmed video is not right: %s" % "; ".join(problems))
    except BaseException as e:
        if os.path.exists(out):
            os.remove(out)
        if isinstance(e, video_convert.ConversionError):
            raise TrimError(str(e)) from None
        raise


def cut(src, out, found, start, end, key, ffmpeg, ffprobe, encode=True):
    """Writes the part of src from start to end (as measure gave them) to out and checks it: copied from the key
    frame at `key` seconds in src's own format when key is not None, else - or if the copy fails and `encode` -
    encoded again as an .mp4. Returns (where the part written starts, in seconds, whether it is a copy). out is
    removed if anything fails. Raises TrimError."""
    if key is not None:
        try:
            write(copy_command(ffmpeg, src, out, found, key, end), out,
                  lambda: copy_problems(found, out, end - key, ffmpeg, ffprobe))
            return (round(float(key), 3) if key else 0), True
        except TrimError as e:
            if not encode:
                raise
            print("Copying part of %s failed, so it is encoded again: %s" % (src, e), file=sys.stderr)
    write(command(ffmpeg, src, out, found, start, end, end == found["duration"]), out,
          lambda: video_convert.check(dict(found, duration=end - start), out, ffmpeg, ffprobe))
    return start, False
