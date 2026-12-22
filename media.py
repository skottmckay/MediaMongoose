"""Thumbnails, browser-friendly copies of media, and ffmpeg helpers. Everything generated is cached
under <app dir>\\cache and is safe to delete.

  * images: JPEG thumbnails (256 or 512 px on the long side); HEIC is converted to a full-size JPEG,
    other formats are served as they are;
  * videos: a thumbnail from the first second; the file itself is served if a browser can play it
    (H.264, or HEVC when the browser says it can, with AAC/MP3 audio, in an MP4/MOV/M4V container),
    otherwise it is converted to an H.264/AAC MP4 in the background.

Thumbnails prefer the cache or the Windows shell (shellthumb.py, only for OneDrive's
RECALL_ON_DATA_ACCESS placeholders). Reading an online-only original requires allow_download=True;
background callers otherwise receive NoPreview.
"""
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from PIL import Image, ImageOps

import library
import programs
import shellthumb
from repo_modules import media_metadata, video_convert

THUMB_SIZES = (256, 512)
TURNS = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}  # PIL turns counter-clockwise
VIDEO_TURNS = {0: "", 90: "transpose=clock,", 180: "hflip,vflip,", 270: "transpose=cclock,"}
COLLECTION_THUMB = (640, 480)
COLLECTION_GAP = 3
COLLECTION_TRIES = 12  # photos looked at to find the (up to four) that have a thumbnail
# cells of the collection thumbnail by number of photos: (left, top, width, height) as fractions of the whole
COLLECTION_LAYOUTS = {1: [(0, 0, 1, 1)],
                      2: [(0, 0, .5, 1), (.5, 0, .5, 1)],
                      3: [(0, 0, .5, 1), (.5, 0, .5, .5), (.5, .5, .5, .5)],
                      4: [(0, 0, .5, .5), (.5, 0, .5, .5), (0, .5, .5, .5), (.5, .5, .5, .5)]}
SHELL_ATTEMPTS, SHELL_PAUSE = 6, 0.5  # the shell needs a moment to extract the first time it is asked
NO_PREVIEW_SECONDS = 300  # how long to remember that the shell has no thumbnail for a file
CONTENT_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif",
                 ".heic": "image/jpeg", ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/mp4",
                 ".avi": "video/mp4"}
playable_natively = video_convert.playable  # (ext, vcodec, acodec, hevc)


def content_type(path_or_ext):
    return CONTENT_TYPES.get(os.path.splitext(path_or_ext)[1].lower() or path_or_ext.lower(),
                             "application/octet-stream")


def tmp_name(path):
    return "%s.%s.tmp" % (path, uuid.uuid4().hex[:8])


class NoPreview(Exception):
    """An online-only file with no thumbnail to be had without downloading it."""


class ConversionCache:
    """One disk budget for completed image/video conversions; cache mtime records last use."""

    def __init__(self, cfg):
        self.limit = cfg.conversion_cache_max_mb * 1024 * 1024
        self.lock = threading.RLock()
        self.active = {}
        self.entries = OrderedDict()
        self.total = 0
        found = []

        def scan_error(error):
            raise error

        for folder, ext in (("heic", ".jpg"), ("video", ".mp4")):
            root = cfg.cache_path("cache", folder)
            if not os.path.exists(root):
                continue
            for directory, _, names in os.walk(root, onerror=scan_error):
                for name in names:
                    path = os.path.join(directory, name)
                    if name.endswith(ext) and not os.path.islink(path):
                        st = os.stat(path)
                        found.append((st.st_mtime_ns, path, st.st_size))
        for _, path, size in sorted(found):
            self.entries[path] = size
            self.total += size
        self.prune()

    @contextmanager
    def protect(self, path, *, prune_on_exit=False):
        with self.lock:
            self.active[path] = self.active.get(path, 0) + 1
        try:
            yield
        finally:
            with self.lock:
                self.active[path] -= 1
                if not self.active[path]:
                    del self.active[path]
                # A freshly prepared video must survive until its first playback request.
                self._prune(keep=None if prune_on_exit else path)

    def used(self, path):
        with self.lock:
            st = os.stat(path)
            os.utime(path, ns=(st.st_atime_ns, time.time_ns()))
            self.total -= self.entries.pop(path, 0)
            self.entries[path] = st.st_size
            self.total += st.st_size
            self._prune()

    def prune(self):
        with self.lock:
            self._prune()

    def _prune(self, keep=None):
        if self.total <= self.limit:
            return
        for path, size in list(self.entries.items()):
            if path == keep or path in self.active:
                continue
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError as error:
                print("Could not evict converted media cache file %s: %s" % (path, error), file=sys.stderr)
                continue
            del self.entries[path]
            self.total -= size
            if self.total <= self.limit:
                break


class Media:
    def __init__(self, cfg, ffmpeg=None, ffprobe=None):
        self.cfg = cfg
        self.ffmpeg = ffmpeg or programs.find("ffmpeg")
        self.ffprobe = ffprobe or programs.find("ffprobe")
        self.slots = threading.BoundedSemaphore(4)
        self.conversions = ConversionCache(cfg)
        self.pool = ThreadPoolExecutor(2)
        self.jobs, self.failed, self.info_cache = {}, {}, {}
        self.no_preview = {}  # cached thumbnail path -> time.monotonic() until which not to ask the shell again
        self.lock = threading.Lock()

    def close(self):
        self.pool.shutdown(wait=True)
        self.conversions.prune()

    def _cached(self, folder, parts, ext):
        digest = hashlib.sha1("|".join(map(str, parts)).encode("utf-8")).hexdigest()
        return self.cfg.cache_path("cache", folder, digest[:2], digest + ext)

    @staticmethod
    def _stamp(item):
        """What identifies the picture this item shows. A rotation kept in the sidecar is part of it, so the
        cached copies of an item that has never been rotated keep their names."""
        st = os.stat(item.path)
        stamp = item.path, st.st_size, st.st_mtime_ns
        return stamp + (item.rotation,) if item.rotation else stamp

    @staticmethod
    def _turn(im, degrees):
        """The image turned clockwise by degrees (0, 90, 180 or 270)."""
        return im.transpose(TURNS[degrees]) if degrees else im

    @contextmanager
    def source(self, item, hevc=False):
        """Keep a conversion alive from lookup through the end of its HTTP response."""
        folder, ext = ("heic", ".jpg") if item.kind == "image" else ("video", ".mp4")
        out = self._cached(folder, self._stamp(item), ext)
        # Video responses can be only one range of a larger playback session.
        with self.conversions.protect(out, prune_on_exit=item.kind == "image"):
            if item.kind == "image":
                path, ctype = self.display_image(item)
                yield "ready", path, ctype
            else:
                state, path = self.video_source(item, hevc)
                yield state, path, "video/mp4"

    # ---- images ----

    def thumbnail(self, item, size=256, *, allow_download=False):
        size = THUMB_SIZES[-1] if size > THUMB_SIZES[0] else THUMB_SIZES[0]
        stamp = self._stamp(item)
        out = self._cached("thumbs", stamp + (size,), ".jpg")
        if os.path.exists(out):
            return out
        if not library.is_local(item.path):
            try:
                return self._online_only_thumbnail(item, stamp, size, out)
            except NoPreview:
                if not allow_download:
                    raise
        with self.slots:
            if not os.path.exists(out):
                os.makedirs(os.path.dirname(out), exist_ok=True)
                tmp = tmp_name(out)
                try:
                    if item.kind == "image":
                        self._image_thumb(item.path, tmp, size, item.rotation)
                    else:
                        self._video_thumb(item.path, tmp, size, item.rotation)
                    os.replace(tmp, out)
                finally:
                    if os.path.exists(tmp):
                        os.remove(tmp)
        return out

    def _online_only_thumbnail(self, item, stamp, size, out):
        """Without reading the file. The stamp is the same as when the file was local, so a thumbnail made then
        is found by the caller. Otherwise: a cached larger one, else the shell's (OneDrive supplies it from the
        cloud), else a cached smaller one."""
        other_size = next(s for s in THUMB_SIZES if s != size)
        other = self._cached("thumbs", stamp + (other_size,), ".jpg")
        if other_size > size and os.path.exists(other):
            return other
        try:
            if not library.shell_can_preview(item.path):
                raise NoPreview("no safe thumbnail is available without downloading this online-only or "
                                "provider-unknown file; open the original first")
            return self._shell_thumbnail(item, size, out)
        except NoPreview:
            if os.path.exists(other):
                return other
            raise

    def _shell_thumbnail(self, item, size, out):
        if self.no_preview.get(out, 0) > time.monotonic():
            raise NoPreview("no preview for an online-only file")
        for attempt in range(SHELL_ATTEMPTS):
            if attempt:
                time.sleep(SHELL_PAUSE)
            try:
                with self.slots:
                    im = shellthumb.image(item.path, size)
                break
            except shellthumb.Unavailable:
                pass
        else:
            self.no_preview[out] = time.monotonic() + NO_PREVIEW_SECONDS
            raise NoPreview("no preview for an online-only file")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        tmp = tmp_name(out)
        try:
            im.thumbnail((size, size), Image.Resampling.BICUBIC)
            self._flatten(self._turn(im, item.rotation)).save(tmp, "JPEG", quality=82)
            os.replace(tmp, out)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        return out

    @staticmethod
    def _flatten(im):
        if im.mode == "RGB":
            return im
        if im.mode in ("RGBA", "LA", "P", "PA"):
            im = im.convert("RGBA")
            background = Image.new("RGB", im.size, (32, 32, 32))
            background.paste(im, mask=im.getchannel("A"))
            return background
        return im.convert("RGB")

    def _image_thumb(self, path, out, size, rotation=0):
        with media_metadata.image_warnings(path, "generating thumbnail"), Image.open(path) as im:
            if im.format == "JPEG":
                im.draft("RGB", (size, size))
            im = ImageOps.exif_transpose(im)
            im.thumbnail((size, size), Image.Resampling.BICUBIC)
            self._flatten(self._turn(im, rotation)).save(out, "JPEG", quality=82)

    def _video_thumb(self, path, out, size, rotation=0):
        scale = VIDEO_TURNS[rotation] + "scale='if(gt(iw,ih),%d,-2)':'if(gt(iw,ih),-2,%d)'" % (size, size)
        for seek in ("1", "0"):
            proc = subprocess.run([self.ffmpeg, "-v", "error", "-y", "-ss", seek, "-i", path, "-frames:v", "1",
                                   "-vf", scale, "-c:v", "mjpeg", "-q:v", "4", "-f", "image2", out],
                                  capture_output=True, **programs.subprocess_options())
            if proc.returncode == 0 and os.path.exists(out) and os.path.getsize(out):
                return
        raise RuntimeError("ffmpeg could not read a frame from %s" % path)

    def display_image(self, item):
        """(path, content type) of a file a browser can show for this image. HEIC, and any image rotated through its
        sidecar, is rendered to a JPEG (cached in the 'heic' folder); the rest is served as it is."""
        if not item.rotation and not item.path.lower().endswith(".heic"):
            return item.path, content_type(item.path)
        out = self._cached("heic", self._stamp(item), ".jpg")
        with self.conversions.protect(out):
            if not os.path.exists(out):
                with self.slots:
                    if not os.path.exists(out):
                        os.makedirs(os.path.dirname(out), exist_ok=True)
                        tmp = tmp_name(out)
                        try:
                            with media_metadata.image_warnings(item.path, "rendering display image"), Image.open(item.path) as im:
                                turned = self._turn(ImageOps.exif_transpose(im), item.rotation)
                                self._flatten(turned).save(tmp, "JPEG", quality=90)
                            os.replace(tmp, out)
                        finally:
                            if os.path.exists(tmp):
                                os.remove(tmp)
            self.conversions.used(out)
        return out, "image/jpeg"

    # ---- collections ----

    def _collection_files(self, cid):
        return self._cached("collections", (cid,), ".jpg"), self._cached("collections", (cid,), ".json")

    def collection_thumb(self, cid, signature, exists):
        """Path of the collection's composite thumbnail if it was made for this signature (the collection's
        contents) and every photo in it can still be found, else None."""
        out, meta = self._collection_files(cid)
        try:
            with open(meta, encoding="utf-8") as f:
                made = json.load(f)
            ok = made["signature"] == signature and os.path.exists(out) and all(exists(i) for i in made["chosen"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return out if ok else None

    def make_collection_thumb(self, cid, items, signature):
        """Composes up to four randomly chosen photos of the collection into one picture and caches it. Returns its
        path, or None if none of the photos has a thumbnail."""
        out, meta = self._collection_files(cid)
        pool = list(items)
        random.shuffle(pool)
        pictures, chosen = [], []
        for item in pool[:COLLECTION_TRIES]:
            if len(pictures) == max(COLLECTION_LAYOUTS):
                break
            try:
                with Image.open(self.thumbnail(item, THUMB_SIZES[-1])) as im:
                    pictures.append(im.convert("RGB"))
            except Exception:  # offline, unreadable or deleted since the scan: another photo will do
                continue
            chosen.append(item.id)
        if not pictures:
            return None
        width, height = COLLECTION_THUMB
        canvas = Image.new("RGB", COLLECTION_THUMB, (24, 24, 24))
        for im, (fx, fy, fw, fh) in zip(pictures, COLLECTION_LAYOUTS[len(pictures)]):
            left, top = round(fx * width) + (COLLECTION_GAP if fx else 0), round(fy * height) + (COLLECTION_GAP if fy else 0)
            canvas.paste(self._cover(im, round((fx + fw) * width) - left, round((fy + fh) * height) - top), (left, top))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        tmp = tmp_name(out)
        try:
            canvas.save(tmp, "JPEG", quality=82)
            os.replace(tmp, out)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        library.write_json(meta, {"signature": signature, "chosen": chosen})
        return out

    def forget_collection_thumb(self, cid):
        for path in self._collection_files(cid):
            try:
                os.remove(path)
            except OSError:
                pass

    @staticmethod
    def _cover(im, width, height):
        """The part of the image that fills width x height after scaling it to cover that box."""
        scale = max(width / im.width, height / im.height)
        im = im.resize((max(width, round(im.width * scale)), max(height, round(im.height * scale))), Image.Resampling.BICUBIC)
        left, top = (im.width - width) // 2, (im.height - height) // 2
        return im.crop((left, top, left + width, top + height))

    # ---- videos ----

    def video_codecs(self, item):
        stamp = self._stamp(item)
        if stamp not in self.info_cache:
            proc = subprocess.run([self.ffprobe, "-v", "error", "-show_entries", "stream=codec_type,codec_name",
                                   "-of", "json", item.path], capture_output=True, text=True,
                                  **programs.subprocess_options())
            streams = json.loads(proc.stdout or "{}").get("streams", []) if proc.returncode == 0 else []
            video, audio = media_metadata.playback_streams(streams)
            self.info_cache[stamp] = (video.get("codec_name") if video else None,
                                      audio.get("codec_name") if audio else None)
        return self.info_cache[stamp]

    def video_source(self, item, hevc=False):
        """('ready', path) when it can be played, ('converting', None) while a converted copy is made,
        or ('error', message)."""
        vcodec, acodec = self.video_codecs(item)
        if not item.rotation and playable_natively(os.path.splitext(item.path)[1], vcodec, acodec, hevc):
            return "ready", item.path
        out = self._cached("video", self._stamp(item), ".mp4")
        with self.conversions.protect(out):
            if os.path.exists(out):
                self.conversions.used(out)
                return "ready", out
            with self.lock:
                if out in self.failed:
                    return "error", self.failed[out]
                if out not in self.jobs:
                    self.jobs[out] = self.pool.submit(self._convert, item.path, out, item.rotation)
        return "converting", None

    def _convert(self, src, out, rotation=0):
        tmp = tmp_name(out)
        try:
            with self.conversions.protect(out):
                os.makedirs(os.path.dirname(out), exist_ok=True)
                found = video_convert.probe(src, self.ffprobe)
                audio = found["audio_stream"]
                proc = subprocess.run(
                    [self.ffmpeg, "-v", "error", "-y", "-i", src, "-map", "0:v:0",
                     "-map", "0:a:0?" if audio is None else "0:%d" % audio,
                     "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                     "-pix_fmt", "yuv420p", "-vf", VIDEO_TURNS[rotation] + "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                     "-c:a", "aac", "-b:a", "128k",
                     "-movflags", "+faststart", "-f", "mp4", tmp], capture_output=True, text=True,
                    **programs.subprocess_options())
                if proc.returncode:
                    raise RuntimeError(proc.stderr.strip()[-300:] or "ffmpeg failed")
                os.replace(tmp, out)
                self.conversions.used(out)
        except Exception as e:
            self.failed[out] = str(e)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
            with self.lock:
                self.jobs.pop(out, None)
