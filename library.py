"""One date-sorted index over every library root.

Each root is a folder tree of photos and videos. A media file may have a sidecar next to it with the
same name and a '.json' extension instead of the media extension. The index hides the folder structure:
it is a single list ordered by (date taken, root name, path).

Date taken comes from, in order:
  * the sidecar's date_taken;
  * for a file that has no sidecar and is available locally (not an online-only OneDrive
    placeholder, which would be downloaded by reading it): EXIF DateTimeOriginal for images,
    the Apple creation date for videos;
  * the file name ('YYYYMMDD_HHMMSSmmm_iOS' names are UTC, others are taken as local time);
  * the container creation time of a video;
  * the year/month folders, then the modified time.

Sidecars are only created when something needs a stable id or somewhere to keep edits (adding a photo
to a collection, editing its metadata). The id comes from the shared photo_id helper; existing IDs
are preserved when media is edited.
"""
import collections
import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import stat
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass

import pillow_heif
from PIL import Image

import apple_photos
import places
import programs
from capture_dates import valid_date
from json_files import read_sidecar, write_json
from repo_modules import media_metadata as fo, photo_id

pillow_heif.register_heif_opener()

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".heic"}
VIDEO_EXTS = {".mov", ".mp4", ".m4v", ".avi"}
OFFLINE, RECALL_ON_DATA_ACCESS = 0x1000, 0x400000
# RECALL_ON_OPEN (0x40000) is not a cloud state for files: it is set on local library files whose data is
# all on disk. A OneDrive placeholder shows RECALL_ON_DATA_ACCESS (and no data on disk).
OFFLINE_ATTRS = OFFLINE | RECALL_ON_DATA_ACCESS
MAC_DATALESS = getattr(stat, "SF_DATALESS", 0x40000000)
READONLY_FIELDS = ("id", "file", "type", "date_taken", "date_source", "converted_from", "trimmed_from", "panorama_from",
                   "import_info", "metadata_version")
INFERRED_SOURCES = {"flickr", "inferred", "filename_date", "folder", "mtime"}
CACHE_VERSION = 4

IOS_NAME = re.compile(r"^(\d{4})(\d\d)(\d\d)_(\d\d)(\d\d)(\d\d)(?:\d{3})?_iOS", re.I)
NAME_DATETIME = re.compile(r"(?<!\d)((?:19|20)\d\d)[-_.]?(\d\d)[-_.]?(\d\d)[-_ T.]"
                           r"(\d\d)[-_.:]?(\d\d)[-_.:]?(\d\d)(?!\d)")
NAME_DATE = re.compile(r"(?<!\d)((?:19|20)\d\d)[-_.]?(\d\d)[-_.]?(\d\d)(?!\d)")
FOLDER_YEAR = re.compile(r"^((?:19|20)\d\d)(?!\d)")
FOLDER_MONTH = re.compile(r"^(?:(?:19|20)\d\d-)?(\d\d)$")


def kind_of(name):
    ext = os.path.splitext(name)[1].lower()
    return "image" if ext in IMAGE_EXTS else "video" if ext in VIDEO_EXTS else None


@dataclass(slots=True, eq=False)
class Item:
    key: str
    root: str
    root_index: int
    rel: str
    path: str
    kind: str
    size: int
    local: bool
    availability: str
    date: dt.datetime
    date_source: str
    sidecar: str  # existing sidecar path, or None
    sidecar_target: str  # where the sidecar is (or would be) written
    id: str
    title: str
    keys: tuple
    mtime_ns: int
    rotation: int  # degrees clockwise, kept in the sidecar, on top of the file's own orientation

    @property
    def sort_key(self):
        return fo.capture_clock(self.date), self.root.lower(), self.rel.lower()

    @property
    def version(self):
        """Changes whenever the picture shown for this item can (the file is rewritten or rotated in its sidecar),
        so a URL carrying it is never served from the browser's cache of an older picture."""
        return "%x%d" % (self.mtime_ns // 1_000_000, self.rotation // 90)

    @property
    def inferred(self):
        return self.date_source in INFERRED_SOURCES


def item_key(root, rel):
    identity = rel.replace("\\", "/") if os.sep == "\\" else rel
    return hashlib.sha1(("%s\0%s" % (root, identity)).encode("utf-8")).hexdigest()[:16]


def availability(path, st=None):
    """Whether opening `path` is known to be safe without triggering a provider download."""
    if sys.platform == "darwin":
        if st is None:
            try:
                st = os.stat(path)
            except OSError:
                return "unknown"
        if getattr(st, "st_flags", 0) & MAC_DATALESS:
            return "online-only"
        if hasattr(st, "st_file_attributes"):
            return "local" if not st.st_file_attributes & OFFLINE_ATTRS else "online-only"
        import macos
        return macos.availability(path)
    try:
        st = st if st is not None else os.stat(path)
        return "local" if not getattr(st, "st_file_attributes", 0) & OFFLINE_ATTRS else "online-only"
    except OSError:
        return "unknown"


def is_local(path):
    """False for an online-only or indeterminate cloud placeholder (reading could download it)."""
    return availability(path) == "local"


def shell_can_preview(path):
    """True for an OneDrive placeholder (RECALL_ON_DATA_ACCESS), whose thumbnail the Windows shell serves without
    downloading the file. Online-only in any other way (OFFLINE) is untested, so it is not given to the shell."""
    try:
        return bool(getattr(os.stat(path), "st_file_attributes", 0) & RECALL_ON_DATA_ACCESS)
    except OSError:
        return False


# ---- sidecars ------------------------------------------------------------------------------

def can_read_sidecar(path, available=None):
    """Windows may hydrate JSON metadata, never the media; other platforms require known-local sidecars."""
    return sys.platform == "win32" or (available if available is not None else availability(path)) == "local"


def pick_sidecars(names, media, describes=None):
    """For each media file name in one folder: (existing sidecar name or None, name to create).

    A sidecar is '<stem>.json'. If another media file in the folder has the same stem
    (photo.jpg and photo.png) a new sidecar is '<file name>.json' instead, so they cannot clash;
    an existing '<stem>.json' then belongs to the file its 'file' field names (describes(sidecar
    name, media name) decides). `names` is every file name in the folder.
    """
    lower = {n.lower(): n for n in names}
    stems = collections.Counter(os.path.splitext(n)[0].lower() for n in media)
    out = {}
    for name in media:
        stem = os.path.splitext(name)[0]
        by_stem, by_name = lower.get(stem.lower() + ".json"), lower.get(name.lower() + ".json")
        if stems[stem.lower()] == 1:
            existing = by_stem or by_name
            out[name] = (existing, existing or stem + ".json")
        else:
            existing = by_name or (by_stem if by_stem and describes and describes(by_stem, name) else None)
            out[name] = (existing, existing or name + ".json")
    return out


def sidecar_describes(folder, sidecar_name, media_name, available=None):
    path = os.path.join(folder, sidecar_name)
    if not can_read_sidecar(path, available):
        return False
    data = read_sidecar(path)
    return bool(data) and str(data.get("file", "")).lower() == media_name.lower()


# ---- dates ---------------------------------------------------------------------------------

def date_from_name(name):
    """(datetime, source) from a file name, or None. iOS names retain UTC; capture zone is unknown."""
    stem = os.path.splitext(name)[0]
    m = IOS_NAME.match(stem)
    if m:
        try:
            utc = dt.datetime(*map(int, m.groups()), tzinfo=dt.timezone.utc)
            return utc, "filename_utc"
        except (ValueError, OverflowError, OSError):
            return None
    for pattern, source in ((NAME_DATETIME, "filename"), (NAME_DATE, "filename_date")):
        m = pattern.search(stem)
        if m:
            try:
                when = dt.datetime(*map(int, m.groups()))
            except ValueError:
                continue
            if valid_date(when):
                return when, source
    return None


def date_from_folders(rel):
    parts = rel.replace("/", os.sep).split(os.sep)[:-1]
    m = FOLDER_YEAR.match(parts[0]) if parts else None
    if not m:
        return None
    month = 1
    if len(parts) > 1:
        mm = FOLDER_MONTH.match(parts[1])
        if mm and 1 <= int(mm[1]) <= 12:
            month = int(mm[1])
    return dt.datetime(int(m[1]), month, 1)


def rotation_of(data):
    """The sidecar's 'rotation' as 0, 90, 180 or 270 (degrees clockwise); anything else counts as 0."""
    value = data.get("rotation") if data else None
    return value % 360 if isinstance(value, int) and not isinstance(value, bool) and value % 90 == 0 else 0


def clean_text(value):
    if isinstance(value, bytes):
        value = value.decode("utf-8", "ignore")
    return value.strip("\x00 \t\r\n") if isinstance(value, str) else ""


def image_details(image, exif, path):
    detail = exif.get_ifd(0x8769)
    width, height = image.size
    if exif.get(0x0112) in (5, 6, 7, 8):
        width, height = height, width
    result = {"width": width, "height": height}
    for name, value in (("camera_make", exif.get(0x010F)), ("camera_model", exif.get(0x0110)),
                        ("lens", detail.get(0xA434))):
        text = clean_text(value)
        if text:
            result[name] = text
    for name, tag in (("exposure_time", 0x829A), ("aperture", 0x829D), ("iso", 0x8827),
                      ("focal_length", 0x920A)):
        if tag not in detail:
            continue
        try:
            value = float(detail[tag])
            if not math.isfinite(value) or value <= 0:
                raise ValueError("expected a positive finite number")
        except (TypeError, ValueError, ZeroDivisionError, OverflowError) as error:
            print("Could not read image %s for %s: %s" % (name, path, error), file=sys.stderr)
            continue
        result[name] = value
    return result


def probe_image(path, *, include_details=False):
    """Capture metadata, optionally with display details; unreadable files return empty values."""
    try:
        with fo.image_warnings(path, "reading image metadata"), Image.open(path) as im:
            exif = im.getexif()
            result = {"taken": fo.exif_capture(exif),
                      "location": fo.exif_location(exif.get_ifd(0x8825)),
                      "description": clean_text(exif.get(0x010E))}
            if include_details:
                result["details"] = image_details(im, exif, path)
            return result
    except Exception as e:  # a damaged file must not stop the scan; it simply has no EXIF
        print("Could not read image metadata for %s: %s: %s" % (path, type(e).__name__, e), file=sys.stderr)
        return {"taken": None, "location": None, "description": ""}


def probe_video(path, ffprobe):
    if not ffprobe:
        return {"tags": {}, "location": None}
    found = fo.probe_video(path, ffprobe)
    return found if "error" not in found else {"tags": {}, "location": None}


def apple_time(tags):
    return fo.parse_capture_datetime(tags.get("com.apple.quicktime.creationdate"))


def derive_date(path, rel, kind, mtime_ns, local, ffprobe):
    """Date taken for a file without a sidecar -> (datetime, source)."""
    name = os.path.basename(path)
    named = date_from_name(name)
    named_time = named if named and named[1] != "filename_date" else None
    tags = {}
    if local and kind == "image":
        taken = probe_image(path)["taken"]
        if valid_date(taken):
            return taken, "exif"
    if local and kind == "video":
        tags = probe_video(path, ffprobe)["tags"]
        when = apple_time(tags)
        if valid_date(when):
            return when, "video"
    if named_time:
        return named_time
    if tags:
        found = fo.resolve_video_time(tags)
        if found and valid_date(found[0]):
            return found[0], "video"
    if named:
        return named
    when = date_from_folders(rel)
    if when:
        return when, "folder"
    return dt.datetime.fromtimestamp(mtime_ns / 1e9, tz=dt.timezone.utc), "mtime"


def sidecar_date(data):
    when = fo.parse_capture_datetime(data.get("date_taken"))
    return when if valid_date(when) else None


# ---- records (what is cached per file) -----------------------------------------------------

def build_record(job, ffprobe):
    """job -> {'d': iso date, 'ds': date source, 'id', 't': title, 'k': sidecar keys, 'r': rotation}."""
    rec = {"d": None, "ds": None, "id": None, "t": "", "k": [], "r": 0}
    data = read_sidecar(job["sidecar_path"]) if job["sidecar_path"] else None
    if data is not None:
        rec["id"] = str(data["id"]) if data.get("id") not in (None, "") else None
        rec["t"] = data["title"] if isinstance(data.get("title"), str) else ""
        rec["k"] = sorted(data)
        rec["r"] = rotation_of(data)
        when = sidecar_date(data)
        if when:
            rec["d"], rec["ds"] = when.isoformat(timespec="seconds"), str(data.get("date_source") or "sidecar")
    if rec["d"] is None:
        when, source = derive_date(job["path"], job["rel"], job["kind"], job["mtime_ns"], job["local"], ffprobe)
        rec["d"], rec["ds"] = when.isoformat(timespec="seconds"), source
    return rec


def fingerprint(size, mtime_ns, local, sidecar):
    return [size, mtime_ns, local, sidecar]


def keeps_content_date(cached, fp):
    """True when the file only went back to online-only: the date read from its content stays valid, and reading
    the file again would download it."""
    old = cached.get("fp")
    return (bool(old) and bool(old[2]) and not fp[2] and old[:2] == fp[:2] and old[3] == fp[3]
            and cached.get("ds") in ("exif", "video"))


def walk_dir(top):
    """Yields (folder, {file name: (size, mtime_ns, availability)}) without opening file contents."""
    stack = [top]
    while stack:
        folder = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        found = {}
        for e in entries:
            try:
                if e.is_dir():
                    # Photos library packages hold internal copies; Import exports them through Photos instead.
                    if not apple_photos.is_library_name(e.name):
                        stack.append(e.path)
                    continue
                st = e.stat()
            except OSError:
                continue
            found[e.name] = (st.st_size, st.st_mtime_ns, availability(e.path, st))
        yield folder, found


# ---- the index -----------------------------------------------------------------------------

class Index:
    def __init__(self, cfg, ffprobe=None):
        self.cfg = cfg
        self.ffprobe = ffprobe if ffprobe is not None else programs.find("ffprobe")
        self.lock = threading.RLock()
        self.mutation_lock = threading.RLock()
        self.generation = 0
        self.items, self.by_key, self.by_id = [], {}, {}
        self.missing_roots = []
        self.progress = {"state": "idle", "done": 0, "total": 0}

    @property
    def cache_file(self):
        return self.cfg.cache_path(self.cfg.index_name)

    def _load_cache(self):
        try:
            with open(self.cache_file, encoding="utf-8") as f:
                data = json.load(f)
            return data["records"] if data.get("version") == CACHE_VERSION else {}
        except (OSError, ValueError, KeyError):
            return {}

    def _save_cache(self, records):
        os.makedirs(self.cfg.app_dir, exist_ok=True)
        write_json(self.cache_file, {"version": CACHE_VERSION, "records": records})

    @contextmanager
    def mutation(self):
        """Coordinate filesystem changes with publication of a scan snapshot."""
        with self.mutation_lock:
            try:
                yield
            finally:
                self.generation += 1

    def scan(self, workers=8):
        while not self._scan_once(workers):
            pass

    def _scan_once(self, workers):
        with self.mutation_lock:
            generation = self.generation
        self.progress = {"state": "scanning", "done": 0, "total": 0}
        cache, records, jobs, missing = self._load_cache(), {}, [], []
        for root_index, root in enumerate(self.cfg.roots):
            if not os.path.isdir(root.path):
                missing.append(root.name)
                continue
            for folder, found in walk_dir(root.path):
                media = [n for n in found if not n.startswith("._") and kind_of(n)]
                sidecars = pick_sidecars(found, media, lambda s, m, f=folder: sidecar_describes(f, s, m, found[s][2]))
                for name in media:
                    size, mtime_ns, available = found[name]
                    path = os.path.join(folder, name)
                    rel = os.path.relpath(path, root.path)
                    existing, target = sidecars[name]
                    sidecar_readable = bool(existing and can_read_sidecar(os.path.join(folder, existing),
                                                                         found[existing][2]))
                    sidecar_path = os.path.join(folder, existing) if sidecar_readable else None
                    sc = list(found[existing][:2]) if sidecar_readable else None
                    local = available == "local"
                    cache_key = "%s\\%s" % (root.name, rel)
                    jobs.append({"root": root.name, "root_index": root_index, "rel": rel, "path": path,
                                 "kind": kind_of(name), "size": size, "mtime_ns": mtime_ns, "local": local,
                                 "availability": available,
                                 "sidecar_path": sidecar_path, "target": os.path.join(folder, target),
                                 "cache_key": cache_key, "fp": fingerprint(size, mtime_ns, local, sc)})
        todo = []
        for j in jobs:
            cached = cache.get(j["cache_key"])
            if cached and cached.get("fp") == j["fp"]:
                continue
            if cached and keeps_content_date(cached, j["fp"]):
                cached["fp"] = j["fp"]
                continue
            todo.append(j)
        self.progress.update(state="reading", total=len(todo))

        def work(job):
            rec = build_record(job, self.ffprobe)
            rec["fp"] = job["fp"]
            return job["cache_key"], rec

        with ThreadPoolExecutor(workers) as pool:
            for cache_key, rec in pool.map(work, todo):
                cache[cache_key] = rec
                self.progress["done"] += 1
        items = []
        for j in jobs:
            rec = cache[j["cache_key"]]
            records[j["cache_key"]] = rec
            items.append(Item(item_key(j["root"], j["rel"]), j["root"], j["root_index"], j["rel"], j["path"],
                              j["kind"], j["size"], j["local"], j["availability"],
                              dt.datetime.fromisoformat(rec["d"]), rec["ds"],
                              j["sidecar_path"], j["target"], rec["id"], rec["t"], tuple(rec["k"]), j["mtime_ns"],
                              rec.get("r", 0)))
        try:
            self._save_cache(records)
        except OSError:
            pass
        with self.mutation_lock:
            if self.generation != generation:
                return False
            with self.lock:
                self.items = items
                self.missing_roots = missing
                self._rebuild()
        self.progress = {"state": "ready", "done": len(todo), "total": len(todo)}
        return True

    def _rebuild(self):
        self.items.sort(key=lambda i: i.sort_key)
        self.by_key = {i.key: i for i in self.items}
        self.by_id = collections.defaultdict(list)
        for i in self.items:
            if i.id:
                self.by_id[i.id].append(i)

    # ---- queries ----

    def get(self, key):
        return self.by_key.get(key)

    def resolve_ids(self, ids):
        """Collection ids -> (items in date order, number of ids with no file). Identical files
        (same id) appear once, taking the first in index order."""
        found, missing = [], 0
        for photo in dict.fromkeys(ids):
            same = self.by_id.get(photo)
            if same:
                found.append(same[0])
            else:
                missing += 1
        found.sort(key=lambda i: i.sort_key)
        return found, missing

    def fields_seen(self):
        count = collections.Counter()
        for i in self.items:
            count.update(i.keys)
        return count

    def first_taken(self, ids):
        """When the earliest-taken of the photos with these ids was taken, or None if none of them has a file."""
        dates = [same[0].date for same in map(self.by_id.get, ids) if same]
        return min(dates, key=fo.capture_clock) if dates else None

    # ---- changes ----

    def remove(self, keys):
        with self.mutation(), self.lock:
            gone = [self.by_key[k] for k in keys if k in self.by_key]
            drop = {i.key for i in gone}
            self.items = [i for i in self.items if i.key not in drop]
            self._rebuild()
        return gone

    def add(self, items):
        """Puts back items that remove() returned, once their files are back."""
        with self.mutation(), self.lock:
            fresh = []
            for item in dict.fromkeys(items):
                if item.key in self.by_key:
                    continue
                try:
                    self.restat(item)
                except OSError:
                    continue  # not back after all
                fresh.append(item)
            self.items.extend(fresh)
            self._rebuild()
        return fresh

    def restat(self, item):
        """Picks up a change made to the file itself (it was rewritten, e.g. rotated)."""
        with self.mutation(), self.lock:
            st = os.stat(item.path)
            item.size, item.mtime_ns = st.st_size, st.st_mtime_ns
            item.availability = availability(item.path, st)
            item.local = item.availability == "local"

    def replace(self, old, new, data):
        """Puts `new` where `old` was: the same photo in another file (e.g. a trimmed video), described by the
        sidecar data now at new.sidecar_target."""
        with self.mutation(), self.lock:
            self.restat(new)
            self.items = [i for i in self.items if i.key not in (old.key, new.key)] + [new]
            self._apply(new, data)

    def _apply(self, item, data):
        item.id = str(data["id"]) if data.get("id") not in (None, "") else None
        item.title = data["title"] if isinstance(data.get("title"), str) else ""
        item.keys = tuple(sorted(data))
        item.rotation = rotation_of(data)
        when = sidecar_date(data)
        if when:
            item.date, item.date_source = when, str(data.get("date_source") or "sidecar")
        item.sidecar = item.sidecar_target
        self._rebuild()

    def build_sidecar(self, item):
        if availability(item.path) != "local":
            raise ValueError("Open this online-only or provider-unknown item first to download it before creating metadata.")
        if not item.sidecar and os.path.lexists(item.sidecar_target) \
                and not can_read_sidecar(item.sidecar_target):
            raise ValueError("The metadata file is online-only or provider-unknown; download it before editing.")
        digest = photo_id.file_digest(item.path)
        when, source, location, description = item.date, item.date_source, None, ""
        if item.kind == "image":
            probe = probe_image(item.path)
            location, description = probe["location"], probe["description"]
            if valid_date(probe["taken"]):
                when, source = probe["taken"], "exif"
        else:
            probe = probe_video(item.path, self.ffprobe)
            location = probe["location"]
            apple = apple_time(probe["tags"])
            if valid_date(apple):
                when, source = apple, "video"
        return places.normalize_metadata(
            {"id": photo_id.photo_id(digest), "metadata_version": 1, "import_info": [],
             "title": "", "description": description, "type": item.kind,
             "file": os.path.basename(item.path), "date_taken": when.isoformat(timespec="seconds"),
             "date_source": source, "location": location})

    def ensure_sidecar(self, item):
        """Sidecar data for the item, creating the sidecar first if the item has none. Reading and
        hashing the file can be slow (an online-only file is downloaded), so it happens before the lock."""
        with self.mutation_lock:
            if self.by_key.get(item.key) is not item:
                raise ValueError("this item changed; try again")
            if item.sidecar and not can_read_sidecar(item.sidecar):
                raise ValueError("The metadata file is online-only or provider-unknown; download it before editing.")
            existing = read_sidecar(item.sidecar) if item.sidecar else None
            if existing and existing.get("id"):
                return existing
        built = self.build_sidecar(item)
        with self.mutation(), self.lock:
            if self.by_key.get(item.key) is not item:
                raise ValueError("this item changed; try again")
            existing = read_sidecar(item.sidecar) if item.sidecar else None
            if existing and existing.get("id"):
                return existing
            data = {**built, **(existing or {})}
            if not data.get("id"):
                data["id"] = built["id"]
            write_json(item.sidecar_target, data)
            self._apply(item, data)
            return data

    def hydrate_sidecar_for_open(self, item):
        """Downloads and loads an existing sidecar when the user explicitly opens its media."""
        candidate = item.sidecar or item.sidecar_target
        if not candidate or not os.path.lexists(candidate):
            return None
        try:
            with open(candidate, encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            raise ValueError("Could not download or read the metadata file %s: %s"
                             % (os.path.basename(candidate), e)) from e
        if not isinstance(data, dict):
            raise ValueError("The metadata file %s is not a JSON object" % os.path.basename(candidate))
        expected = os.path.basename(item.path).casefold()
        named = str(data.get("file") or "").casefold()
        if named and named != expected:
            return None
        with self.mutation(), self.lock:
            if self.by_key.get(item.key) is not item:
                raise ValueError("this item changed while its metadata was opening; try again")
            self._apply(item, data)
            return data

    def update_meta(self, item, changes, remove=(), locked=READONLY_FIELDS):
        """Sets and removes sidecar fields. The identity and date fields cannot be changed."""
        bad = [k for k in list(changes) + list(remove) if k in locked]
        if bad:
            raise ValueError("read-only field(s): %s" % ", ".join(bad))
        if "location" in changes and changes["location"] is not None and not places.valid_location(changes["location"]):
            raise ValueError("location must contain numeric latitude (lat, -90 to 90) and longitude (lon, -180 to 180)")
        base = self.ensure_sidecar(item)
        with self.mutation(), self.lock:
            if self.by_key.get(item.key) is not item:
                raise ValueError("this item changed; try again")
            data = places.normalize_metadata(read_sidecar(item.sidecar) or base, fill_place=False)
            data.update(changes)
            for k in remove:
                data.pop(k, None)
            data = places.normalize_metadata(data, fill_place="place" not in changes and "place" not in remove)
            write_json(item.sidecar_target, data)
            self._apply(item, data)
            return data
