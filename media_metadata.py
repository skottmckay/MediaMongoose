"""Shared capture-date, GPS, image-warning, video-probing and import-naming helpers."""
import datetime as dt
import json
import math
import os
import re
import subprocess
import warnings
import programs
from contextlib import contextmanager
from contextvars import ContextVar

_image_warning_context = ContextVar("image_warning_context", default=None)
_original_showwarning = warnings.showwarning


def _show_image_warning(message, category, filename, lineno, file=None, line=None):
    context = _image_warning_context.get()
    if context is not None:
        path, operation = context
        message = "%s [%s: %s]" % (message, operation, path)
    _original_showwarning(message, category, filename, lineno, file, line)


# The hook is process-wide; the media context must stay local to each worker.
warnings.showwarning = _show_image_warning


@contextmanager
def image_warnings(path, operation):
    """Include the original media path and operation in warnings, including lazy EXIF reads."""
    token = _image_warning_context.set((os.path.abspath(path), operation))
    try:
        yield
    finally:
        _image_warning_context.reset(token)


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif"}
VIDEO_EXTS = {".avi", ".mov", ".m4v", ".mp4"}
BROWSER_AUDIO_CODECS = {"aac", "mp3"}
MIN_YEAR = 1990
MAX_PATH = 240

EXIF_DATE = re.compile(r"(\d{4}):(\d\d):(\d\d) (\d\d):(\d\d):(\d\d)")
APPLE_LOCAL = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)")
ISO6709 = re.compile(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)")
UTC_OFFSET = re.compile(r"([+-])(\d\d):?(\d\d)")


def load_json(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def source_records(data, source):
    """Read all distinct provider records, including unmigrated import inputs."""
    found = []
    if source in data:
        value = data[source]
        if not isinstance(value, dict):
            raise ValueError("%s provenance must be an object" % source)
        found.append(value)
    records = data.get("import_info", [])
    if not isinstance(records, list):
        raise ValueError("import_info must be a list")
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("import_info entries must be objects")
        if record.get("source") == source and "metadata" in record:
            value = record["metadata"]
            if not isinstance(value, dict):
                raise ValueError("%s source metadata must be an object" % source)
            if value not in found:
                found.append(value)
    return found


def source_metadata(data, source):
    records = source_records(data, source)
    return records[0] if records else {}


def parse_exif_datetime(value):
    """'2005:12:17 20:59:32' -> datetime. Junk such as NUL padding or 0000:00:00 gives None."""
    if not isinstance(value, str):
        return None
    m = EXIF_DATE.fullmatch(value.strip("\x00 "))
    if not m:
        return None
    try:
        return dt.datetime(*map(int, m.groups()))
    except ValueError:
        return None


def parse_utc_offset(value):
    m = UTC_OFFSET.fullmatch(value) if isinstance(value, str) else None
    if not m or int(m[2]) > 14 or int(m[3]) > 59 or (int(m[2]) == 14 and int(m[3])):
        raise ValueError("bad utc_offset %r (expected e.g. -07:00)" % value)
    delta = dt.timedelta(hours=int(m[2]), minutes=int(m[3]))
    return -delta if m[1] == "-" else delta


def parse_capture_datetime(value):
    """ISO capture time, retaining its offset when present; unknown timezone stays naive."""
    if not isinstance(value, str):
        return None
    try:
        when = dt.datetime.fromisoformat(value)
        offset = when.utcoffset()
        if offset is not None and (abs(offset) > dt.timedelta(hours=14)
                                   or offset.total_seconds() % 60):
            return None
        return when
    except ValueError:
        return None


def capture_clock(when):
    """Capture-local clock used for browsing, grouping and path names, not an absolute instant."""
    return when.replace(tzinfo=None)


def match_capture_offset(local, instant, tolerance=2):
    """An independently matched local/UTC pair can recover a missing capture offset."""
    if instant is None or instant.tzinfo is None:
        return None
    utc = instant.astimezone(dt.timezone.utc).replace(tzinfo=None)
    seconds = (capture_clock(local) - utc).total_seconds()
    rounded = round(seconds / 900) * 900
    if abs(seconds - rounded) > tolerance or not -12 * 3600 <= rounded <= 14 * 3600:
        return None
    return dt.timezone(dt.timedelta(seconds=rounded))


def exif_capture(exif):
    detail = exif.get_ifd(0x8769)
    when = parse_exif_datetime(detail.get(0x9003))
    if when is not None and detail.get(0x9011) not in (None, ""):
        offset = parse_utc_offset(detail[0x9011].strip("\x00 "))
        when = when.replace(tzinfo=dt.timezone(offset))
    return when


def _container_time(raw):
    # ffprobe joins duplicate header/metadata creation_time values with ';'; the header is first.
    try:
        return parse_capture_datetime(raw.split(";")[0])
    except (TypeError, ValueError):
        return None


def resolve_video_time(tags, utc_offset=None):
    """Container tags -> (capture time retaining known offsets, date_source, flag) or None.

    AVI creation_time is naive local time. iPhone MOVs carry a local time with offset in
    com.apple.quicktime.creationdate. Other containers can mark local camera times as UTC,
    so a 'Z' is treated as wall-clock unless an explicit utc_offset override says otherwise.
    """
    raw = tags.get("creation_time")
    created = _container_time(raw) if raw else None
    if utc_offset is not None and created:
        utc = created if created.tzinfo else created.replace(tzinfo=dt.timezone.utc)
        return utc.astimezone(dt.timezone(utc_offset)), "video_utc", None
    apple = parse_capture_datetime(tags.get("com.apple.quicktime.creationdate"))
    if apple:
        return apple, "video", None
    if created:
        # Some legacy camera containers label local clocks as UTC. Keep that compatibility
        # behavior, but flag it; cleanup must not treat it as a confirmed instant.
        ambiguous = created.utcoffset() == dt.timedelta(0) if created.tzinfo else False
        return (capture_clock(created) if ambiguous else created), "video", (
            "utc_marker_treated_as_local" if ambiguous else None)
    return None


def make_location(lat, lon, source):
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    if abs(lat) > 90 or abs(lon) > 180 or (lat == 0 and lon == 0):
        return None
    return {"lat": round(lat, 6), "lon": round(lon, 6), "source": source}


def _ref(value, allowed):
    if isinstance(value, bytes):
        value = value.decode("ascii", "ignore")
    value = value.strip("\x00 ").upper() if isinstance(value, str) else ""
    return value if value and value in allowed else None


def _dms_to_degrees(dms):
    d, m, s = (float(x) for x in dms)
    return d + m / 60 + s / 3600


def exif_location(gps):
    """EXIF GPS IFD -> location. Missing N/S/E/W references are assumed to be N and W."""
    if not gps or 2 not in gps or 4 not in gps:
        return None
    try:
        lat, lon = _dms_to_degrees(gps[2]), _dms_to_degrees(gps[4])
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    lat_ref, lon_ref = _ref(gps.get(1), "NS"), _ref(gps.get(3), "EW")
    if lat_ref == "S":
        lat = -lat
    if lon_ref != "E":
        lon = -lon
    assumed = lat_ref is None or lon_ref is None
    return make_location(lat, lon, "exif_assumed_nw" if assumed else "exif")


def parse_iso6709(value):
    """'-28.0733+153.4105+000.000/' (Apple quicktime location) -> location."""
    m = ISO6709.match(value or "")
    return make_location(float(m[1]), float(m[2]), "video") if m else None


def playback_streams(streams):
    """First video and a browser-compatible audio track, or the first audio if none is compatible."""
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    chosen = next((s for s in audio if s.get("codec_name") in BROWSER_AUDIO_CODECS),
                  audio[0] if audio else None)
    return video, chosen


def probe_video(path, ffprobe):
    proc = subprocess.run([ffprobe, "-v", "quiet", "-print_format", "json", "-show_format",
                           "-show_streams", path], capture_output=True, text=True, **programs.subprocess_options())
    if proc.returncode:
        return {"error": "ffprobe exit code %d" % proc.returncode}
    info = json.loads(proc.stdout)
    tags = {}
    streams = info.get("streams", [])
    for stream in streams:
        tags.update({k.lower(): v for k, v in stream.get("tags", {}).items()})
    video, audio = playback_streams(streams)
    tags.update({k.lower(): v for k, v in info.get("format", {}).get("tags", {}).items()})
    try:
        duration = float(info.get("format", {}).get("duration"))
    except (TypeError, ValueError):
        duration = None
    return {"tags": tags, "location": parse_iso6709(tags.get("com.apple.quicktime.location.iso6709")),
            "vcodec": video.get("codec_name") if video else None,
            "acodec": audio.get("codec_name") if audio else None,
            "audio_stream": audio.get("index") if audio else None, "duration": duration, "streams": streams}


def dest_names(dest, filename, when):
    stem, ext = os.path.splitext(filename)
    prefix = when.strftime("%Y%m%d-%H%M%S")
    folder = os.path.join(dest, when.strftime("%Y"), when.strftime("%m"))
    return (os.path.join(folder, "%s.%s%s" % (prefix, stem, ext.lower())),
            os.path.join(folder, "%s.%s.json" % (prefix, stem)))
