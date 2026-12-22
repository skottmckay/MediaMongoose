"""Turns media 90 degrees clockwise inside the file, where that loses nothing.

JPEG: only the EXIF Orientation tag changes; the compressed pixels are not touched. If the tag is missing it is
added by writing a copy of the first IFD (with the tag) at the end of the EXIF block and pointing the TIFF header at
it, so every offset inside the existing EXIF (maker notes, GPS, thumbnail) stays valid.
PNG: the pixels are transposed and saved again, which is lossless; the palette, transparency, colour profile,
resolution and text chunks are carried over.

Anything else (HEIC, GIF, odd files) raises Unsupported, and the caller records the rotation in the sidecar instead.
The file is replaced atomically, so a failure leaves the original untouched.

MOV/MP4/M4V: FFmpeg copies all streams and changes only the video display rotation. Stream hashes, codecs,
duration and capture metadata are checked before replacing the original.
"""
import json
import math
import os
import re
import struct
import subprocess
import time
import uuid

from PIL import Image, ImageChops
from PIL.PngImagePlugin import PngInfo

import programs
from repo_modules import media_metadata, video_convert

ORIENTATION = 0x0112
# EXIF orientation after turning the displayed picture 90 degrees clockwise (1 = as stored, 6 = stored turned 90 cw, ...)
CLOCKWISE = {1: 6, 2: 7, 3: 8, 4: 5, 5: 2, 6: 3, 7: 4, 8: 1}
SHORT = 3
MAX_SEGMENT = 0xFFFF  # a JPEG segment's length field counts itself, so its data is at most 65533 bytes
VIDEO_FORMATS = {".mov": "mov", ".mp4": "mp4", ".m4v": "mp4"}


class Unsupported(Exception):
    pass


class VideoRotationError(ValueError):
    pass


def _video_run(args):
    proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          **programs.subprocess_options())
    if proc.returncode:
        raise VideoRotationError("Video rotation failed: %s" % (proc.stderr.strip()[-1000:] or "tool failed"))
    return proc.stdout


def _video_info(path, ffprobe):
    try:
        info = json.loads(_video_run([ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", path]))
        stream = next(s for s in info["streams"] if s.get("codec_type") == "video")
        display = next((s for s in stream.get("side_data_list", []) if s.get("side_data_type") == "Display Matrix"), {})
        angle = float(display.get("rotation", stream.get("tags", {}).get("rotate", 0)))
        if not math.isfinite(angle):
            raise ValueError("invalid display rotation")
    except (ValueError, KeyError, StopIteration, TypeError) as e:
        raise VideoRotationError("Cannot read the video's display rotation: %s" % e) from e
    matrix = [int(value) for line in display.get("displaymatrix", "").splitlines()
              for value in re.findall(r"-?\d+", line.partition(":")[2])]
    # The input rotation option replaces the matrix; keep flips, scaling and translation in a sidecar instead.
    if matrix and (len(matrix) != 9 or matrix[0] * matrix[4] - matrix[1] * matrix[3] <= 0
                   or any(matrix[n] for n in (2, 5, 6, 7)) or matrix[8] != 1 << 30
                   or abs(matrix[0] ** 2 + matrix[1] ** 2 - (1 << 32)) > 131072
                   or abs(matrix[3] ** 2 + matrix[4] ** 2 - (1 << 32)) > 131072):
        raise Unsupported("a video with a nonstandard display matrix keeps its rotation in the sidecar")
    return info, angle


def _stream_hashes(path, ffmpeg):
    output = _video_run([ffmpeg, "-v", "error", "-i", path, "-map", "0", "-c", "copy",
                         "-f", "streamhash", "-hash", "sha256", "-"])
    # FFmpeg 9 appends display-matrix side-data checksums to the packet hash line. That data is the one thing
    # rotation intentionally changes; the packet bytes and codec extradata must still match.
    return "\n".join(line.partition(", S=")[0] for line in output.splitlines())


def rotate_video(path, ffmpeg, ffprobe):
    """Lossless clockwise display rotation, checked before atomic replacement; unsupported containers use a sidecar."""
    fmt = VIDEO_FORMATS.get(os.path.splitext(path)[1].lower())
    if not fmt:
        raise Unsupported("this video container cannot store display rotation")
    info, angle = _video_info(path, ffprobe)
    target = (angle - 90) % 360
    found = video_convert.probe(path, ffprobe)
    before = os.stat(path)
    hashes = _stream_hashes(path, ffmpeg)
    tmp = "%s.%s.rotating.tmp" % (path, uuid.uuid4().hex[:8])
    try:
        args = [ffmpeg, "-v", "error", "-y", "-display_rotation:v:0", str(target), "-i", path,
                "-map", "0", "-c", "copy", *video_convert.keep_tags(found)]
        if fmt == "mp4":
            args += ["-strict", "unofficial"]
        _video_run(args + ["-f", fmt, tmp])
        got, rotation = _video_info(tmp, ffprobe)
        if abs((rotation - target + 180) % 360 - 180) > 0.01:
            raise VideoRotationError("FFmpeg did not save the requested display rotation; update FFmpeg.")
        fields = ("codec_type", "codec_name", "width", "height", "pix_fmt", "sample_rate", "channels", "channel_layout")

        def streams(data):
            return [(tuple(s.get(k) for k in fields),
                     [d for d in s.get("side_data_list", []) if d.get("side_data_type") != "Display Matrix"])
                    for s in data["streams"]]

        if streams(got) != streams(info) or _stream_hashes(tmp, ffmpeg) != hashes:
            raise VideoRotationError("The rotated video's streams changed; the original was kept.")
        checked = video_convert.probe(tmp, ffprobe)
        if video_convert.reads_as(checked) != video_convert.reads_as(found):
            raise VideoRotationError("The rotated video's capture date or location changed; the original was kept.")
        if (found["duration"] is not None and
                abs((checked["duration"] or 0) - found["duration"]) > video_convert.LENGTH_SLACK):
            raise VideoRotationError("The rotated video's duration changed; the original was kept.")
        for key, value in found["tags"].items():
            if key.startswith("com.apple.quicktime.") and checked["tags"].get(key) != value:
                raise VideoRotationError("The rotated video's %s metadata changed; the original was kept." % key)
        current = os.stat(path)
        if (current.st_size, current.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise VideoRotationError("The video changed while rotating; try again.")
        _replace(tmp, path)
    except video_convert.ConversionError as e:
        raise VideoRotationError(str(e)) from e
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _segments(data):
    """(marker, start, end) of each JPEG segment before the image data; start is the 0xFF of the marker."""
    if data[:2] != b"\xff\xd8":
        raise Unsupported("not a JPEG")
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            raise Unsupported("damaged JPEG headers")
        marker = data[pos + 1]
        if marker == 0xFF:
            pos += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            pos += 2
            continue
        if marker in (0xDA, 0xD9):
            return
        (length,) = struct.unpack(">H", data[pos + 2:pos + 4])
        end = pos + 2 + length
        if length < 2 or end > len(data):
            raise Unsupported("damaged JPEG headers")
        yield marker, pos, end
        pos = end


def _segment(payload):
    if len(payload) + 2 > MAX_SEGMENT:
        raise Unsupported("the EXIF block would be too large")
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


def rotate_jpeg_bytes(data):
    """The JPEG with its orientation turned 90 degrees clockwise."""
    segments = list(_segments(data))
    exif = next(((s, e) for m, s, e in segments if m == 0xE1 and data[s + 4:s + 10] == b"Exif\0\0"), None)
    if exif is None:
        after_jfif = segments[0][2] if segments and segments[0][0] == 0xE0 else 2
        tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", 1) + _entry("<", CLOCKWISE[1]) + struct.pack("<I", 0)
        return data[:after_jfif] + _segment(b"Exif\0\0" + tiff) + data[after_jfif:]
    start, end = exif
    tiff = bytearray(data[start + 10:end])
    if tiff[:2] not in (b"II", b"MM") or len(tiff) < 8:
        raise Unsupported("unreadable EXIF")
    order = "<" if tiff[:2] == b"II" else ">"
    (ifd,) = struct.unpack(order + "I", tiff[4:8])
    if ifd < 8 or ifd + 2 > len(tiff):
        raise Unsupported("unreadable EXIF")
    (count,) = struct.unpack(order + "H", tiff[ifd:ifd + 2])
    entries_end = ifd + 2 + 12 * count
    if entries_end + 4 > len(tiff):
        raise Unsupported("unreadable EXIF")
    for n in range(count):
        at = ifd + 2 + 12 * n
        tag, kind, items = struct.unpack(order + "HHI", tiff[at:at + 8])
        if tag != ORIENTATION:
            continue
        if kind != SHORT or items != 1:
            raise Unsupported("unusual orientation tag")
        (old,) = struct.unpack(order + "H", tiff[at + 8:at + 10])
        tiff[at + 8:at + 10] = struct.pack(order + "H", CLOCKWISE.get(old, CLOCKWISE[1]))
        return data[:start + 10] + bytes(tiff) + data[end:]
    if any(m == 0xE2 and data[s + 4:s + 8] == b"MPF\0" for m, s, _ in segments):
        raise Unsupported("a multi-picture file keeps offsets that would move")
    if len(tiff) % 2:
        tiff.append(0)
    entries = [tiff[ifd + 2 + 12 * n:ifd + 14 + 12 * n] for n in range(count)]
    entries.append(_entry(order, CLOCKWISE[1]))
    entries.sort(key=lambda e: struct.unpack(order + "H", e[:2])[0])
    new_ifd = len(tiff)
    tiff[4:8] = struct.pack(order + "I", new_ifd)
    tiff += struct.pack(order + "H", len(entries)) + b"".join(entries) + tiff[entries_end:entries_end + 4]
    # the segment is rebuilt around the grown block; everything after it moves along unchanged
    return data[:start] + _segment(b"Exif\0\0" + bytes(tiff)) + data[end:]


def _entry(order, value):
    return struct.pack(order + "HHI", ORIENTATION, SHORT, 1) + struct.pack(order + "H", value) + b"\0\0"


def _rotate_png(path, out):
    try:
        with media_metadata.image_warnings(path, "rotating PNG"), Image.open(path) as im:
            if im.format != "PNG" or getattr(im, "n_frames", 1) > 1:
                raise Unsupported("not a still PNG")
            im.load()
            if im.getexif():
                raise Unsupported("PNG with EXIF")  # it holds the date taken and maybe an orientation
            rotated = im.transpose(Image.Transpose.ROTATE_270)
            options = {name: im.info[name] for name in ("icc_profile", "transparency", "dpi") if im.info.get(name) is not None}
            text = PngInfo()
            for key, value in im.info.items():
                if isinstance(key, str) and isinstance(value, str):
                    text.add_text(key, value)
            rotated.save(out, "PNG", pnginfo=text, **options)
            with Image.open(out) as check:
                if check.mode != rotated.mode or check.size != rotated.size or ImageChops.difference(
                        check.convert("RGBA"), rotated.convert("RGBA")).getbbox():
                    raise Unsupported("the rotated PNG did not match")
    except Unsupported:
        raise
    except Exception as e:  # PIL reports damaged or unusual files in several ways
        raise Unsupported("%s: %s" % (type(e).__name__, e)) from e


def _replace(tmp, path):
    for attempt in range(10):  # the browser may still have the file open for a moment
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.1)


def rotate_file(path):
    """Rotates the image file 90 degrees clockwise in place. Raises Unsupported if it cannot be done losslessly."""
    ext = os.path.splitext(path)[1].lower()
    tmp = path + ".rotating.tmp"
    try:
        if ext in (".jpg", ".jpeg"):
            with open(path, "rb") as f:
                data = f.read()
            try:
                rotated = rotate_jpeg_bytes(data)
            except (struct.error, IndexError) as e:
                raise Unsupported("damaged JPEG") from e
            with open(tmp, "wb") as f:
                f.write(rotated)
        elif ext == ".png":
            _rotate_png(path, tmp)
        else:
            raise Unsupported("%s files cannot be rotated in place" % (ext or "these"))
        _replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
