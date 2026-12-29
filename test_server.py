import errno
import datetime as dt
import io
import json
import os
import posixpath
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import warnings
from contextlib import redirect_stderr
from pathlib import Path
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pillow_heif  # noqa: E402
from PIL import Image  # noqa: E402

import application  # noqa: E402
import collection_store  # noqa: E402
import config  # noqa: E402
import library  # noqa: E402
import media  # noqa: E402
import panorama  # noqa: E402
import photo_id  # noqa: E402  (iphoto, on the path through library)
import recycle  # noqa: E402
import rotate  # noqa: E402
import server  # noqa: E402
import shellthumb  # noqa: E402
import trim  # noqa: E402
import video_convert  # noqa: E402  (iphoto, on the path through library)
import warm_thumbnails  # noqa: E402
from test_library import write_jpeg, write_warning_jpeg  # noqa: E402

pillow_heif.register_heif_opener()

FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")
GPS = {"lat": -27.47, "lon": 153.02, "source": "exif"}
NO_SUCH_KEY = "0123456789abcdef"


def poll(check, timeout):
    """The first truthy result of check(), polled until the timeout."""
    end = time.monotonic() + timeout
    while True:
        result = check()
        if result:
            return result
        if time.monotonic() > end:
            raise AssertionError("timed out after %s s" % timeout)
        time.sleep(0.1)


class Viewer:
    """A temporary library served by the real server on a free port. Both Recycle Bin calls
    (photos in server.py, collection files in collection_store.py) move files to self.trash instead."""

    def __init__(self, *roots):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        base = self.tmp.name
        self.roots = {name: os.path.join(base, "library", name) for name in roots or ("Main",)}
        self.trash = os.path.join(base, "trash")
        self.trashed, self.trash_calls, self.cannot_trash = [], [], set()
        self.restore_calls, self.cannot_restore = [], set()
        for path in (*self.roots.values(), self.trash):
            os.makedirs(path)
        self.cfg = config.Config([config.Root(n, p) for n, p in self.roots.items()],
                                 os.path.join(base, "collections"), app_dir=os.path.join(base, "app"))
        self.patches, self.server, self.thread = [], None, None

    def path(self, rel, root=None):
        return os.path.join(self.roots[root or next(iter(self.roots))], *rel.split("/"))

    def key(self, rel, root=None):
        return library.item_key(root or next(iter(self.roots)), rel)

    def jpeg(self, rel, taken=None, colour=(1, 2, 3), root=None):
        write_jpeg(self.path(rel, root), taken, colour)

    def heic(self, rel, root=None):
        os.makedirs(os.path.dirname(self.path(rel, root)), exist_ok=True)
        Image.new("RGB", (64, 64), (10, 200, 30)).save(self.path(rel, root), format="HEIF")

    def video(self, rel, codec, root=None):
        os.makedirs(os.path.dirname(self.path(rel, root)), exist_ok=True)
        pix_fmt = "yuvj420p" if codec == "mjpeg" else "yuv420p"  # mjpeg wants full-range colour
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=1:size=64x64:rate=5",
                        "-pix_fmt", pix_fmt, "-c:v", codec, self.path(rel, root)], check=True, capture_output=True)

    def fake_trash(self, paths):
        """Keeps every file deleted, as the Recycle Bin does: another of the same name is stored as <name>.<n>. Takes
        one path or a list, as send2trash does; a list stops at the first file in cannot_trash, with those before it
        moved."""
        paths = [paths] if isinstance(paths, str) else list(paths)
        self.trash_calls.append(paths)
        for path in paths:
            if path in self.cannot_trash:
                raise OSError("in use: " + path)
            name = os.path.basename(path)
            stored, n = os.path.join(self.trash, name), 1
            while os.path.exists(stored):
                stored, n = os.path.join(self.trash, "%s.%d" % (name, n)), n + 1
            shutil.move(path, stored)
            self.trashed.append(path)
        return {}

    def fake_restore(self, paths, since):
        """recycle.restore, taking files back out of self.trash (the latest of a name first)."""
        self.restore_calls.append((list(paths), since))
        result = {}
        for path in paths:
            name = os.path.basename(path)
            stored, n = os.path.join(self.trash, name), 1
            while os.path.exists(os.path.join(self.trash, "%s.%d" % (name, n))):
                stored, n = os.path.join(self.trash, "%s.%d" % (name, n)), n + 1
            if path in self.cannot_restore or not os.path.exists(stored):
                result[path] = recycle.NOT_FOUND
            else:
                shutil.move(stored, path)
                result[path] = None
        return result

    def start(self):
        patches = [mock.patch.object(recycle, "trash", self.fake_trash)]
        patches.append(mock.patch.object(recycle, "restore", self.fake_restore))
        patches.append(mock.patch.object(server.Handler, "log_message", lambda *args: None))  # expected 4xx noise
        for patch in patches:
            patch.start()
            self.patches.append(patch)
        self.server = server.make_server(self.cfg, port=0, scan=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

        def ready():
            state = self.json("GET", "/api/status")[1]
            if state["state"] == "error":
                raise AssertionError("scan failed: %s" % state)
            return state["state"] == "ready"

        poll(ready, 20)

    def close(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(5)
            self.server = None
        while self.patches:
            self.patches.pop().stop()
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        """(status, headers, body bytes). Sends 'X-Viewer: 1' unless other headers are given."""
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"X-Viewer": "1"} if headers is None else headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers, e.read()

    def json(self, method, path, body=None, headers=None):
        status, _, payload = self.request(method, path, body, headers)
        return status, json.loads(payload)

    def rows(self, collection=None):
        status, listing = self.json("GET", "/api/index" + ("?collection=" + collection if collection else ""))
        assert status == 200, listing
        return listing["items"]

    def keys(self, collection=None):
        return [row[0] for row in self.rows(collection)]


class ConversionCacheTests(unittest.TestCase):
    def setUp(self):
        self.v = Viewer()
        self.addCleanup(self.v.close)
        self.v.cfg.conversion_cache_max_mb = 1

    def cached(self, folder, name, size, modified=1):
        path = self.v.cfg.cache_path("cache", folder, "ab", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.truncate(size)
        os.utime(path, (modified, modified))
        return path

    def conversion_bytes(self):
        return sum(os.path.getsize(os.path.join(directory, name))
                   for folder in ("heic", "video")
                   for directory, _, names in os.walk(self.v.cfg.cache_path("cache", folder))
                   for name in names if name.endswith((".jpg", ".mp4")))

    def test_startup_enforces_combined_budget_without_touching_other_data(self):
        old = self.cached("heic", "old.jpg", 600_000, 1)
        recent = self.cached("video", "recent.mp4", 600_000, 2)
        keep = [self.cached("thumbs", "thumb.jpg", 2_000_000),
                self.cached("collections", "cover.jpg", 2_000_000),
                self.cached("video", "unfinished.tmp", 100)]
        self.v.jpeg("original.jpg")
        for path in (self.v.cfg.cache_path("config.json"), self.v.cfg.cache_path("index_cache.json"),
                     os.path.join(self.v.cfg.collections_dir, "trip.json"), self.v.path("original.json")):
            library.write_json(path, {"keep": "unchanged"})
            keep.append(path)
        original = {path: Path(path).read_bytes() for path in (*keep, self.v.path("original.jpg"))}

        httpd = server.make_server(self.v.cfg, port=0, scan=False)
        self.addCleanup(httpd.server_close)

        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(recent))
        self.assertLessEqual(self.conversion_bytes(), 1024 * 1024)
        self.assertEqual({path: Path(path).read_bytes() for path in original}, original)

    def test_cache_hit_changes_eviction_order_and_survives_restart(self):
        first = self.cached("heic", "first.jpg", 400_000, 1)
        second = self.cached("video", "second.mp4", 400_000, 2)
        cache = media.ConversionCache(self.v.cfg)
        with cache.protect(first):
            cache.used(first)

        cache = media.ConversionCache(self.v.cfg)
        third = self.cached("video", "third.mp4", 400_000, 3)
        with cache.protect(third):
            cache.used(third)

        self.assertTrue(os.path.exists(first))
        self.assertFalse(os.path.exists(second))
        self.assertTrue(os.path.exists(third))
        self.assertLessEqual(self.conversion_bytes(), 1024 * 1024)

    def test_active_responses_are_protected_until_the_last_reader_finishes(self):
        first = self.cached("heic", "first.jpg", 700_000)
        cache = media.ConversionCache(self.v.cfg)
        second = self.v.cfg.cache_path("cache", "video", "ab", "second.mp4")
        with cache.protect(second):
            with cache.protect(first, prune_on_exit=True):
                with cache.protect(first, prune_on_exit=True):
                    self.cached("video", "second.mp4", 700_000)
                    cache.used(second)
                self.assertTrue(os.path.exists(first))
                self.assertTrue(os.path.exists(second))

        self.assertFalse(os.path.exists(first))
        self.assertTrue(os.path.exists(second))
        self.assertLessEqual(self.conversion_bytes(), 1024 * 1024)

    def test_new_display_conversion_evicts_old_video_and_a_hit_refreshes_last_use(self):
        old = self.cached("video", "old.mp4", 1024 * 1024)
        self.v.heic("photo.heic")
        self.v.start()
        item = self.v.server.app.item(self.v.key("photo.heic"))
        reader = self.v.server.app.media
        out = reader._cached("heic", reader._stamp(item), ".jpg")

        status, _, body = self.v.request("GET", "/media/" + item.key)

        self.assertEqual(status, 200)
        with Image.open(io.BytesIO(body)) as image:
            self.assertEqual(image.size, (64, 64))
        self.assertFalse(os.path.exists(old))
        self.assertLessEqual(self.conversion_bytes(), 1024 * 1024)
        os.utime(out, (1, 1))
        with mock.patch.object(media.Image, "open", side_effect=AssertionError("cache hit decoded the original")):
            self.assertEqual(self.v.request("GET", "/media/" + item.key)[0], 200)
        self.assertGreater(os.stat(out).st_mtime, 1)

    def test_oversized_display_image_is_served_then_removed(self):
        path = self.v.path("large.jpg")
        Image.effect_noise((2048, 2048), 100).convert("RGB").save(path, "JPEG", quality=95)
        library.write_json(self.v.path("large.json"), {"id": "large-photo", "rotation": 90})
        original = Path(path).read_bytes()
        self.v.start()

        status, _, body = self.v.request("GET", "/media/" + self.v.key("large.jpg"))

        self.assertEqual(status, 200)
        self.assertGreater(len(body), 1024 * 1024)
        with Image.open(io.BytesIO(body)) as image:
            self.assertEqual(image.size, (2048, 2048))
        poll(lambda: self.conversion_bytes() == 0, 5)
        self.assertEqual(Path(path).read_bytes(), original)

    @unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe not on PATH")
    def test_background_video_conversion_shares_budget_and_supports_ranges(self):
        old = self.cached("heic", "old.jpg", 1024 * 1024)
        self.v.video("clip.avi", "mjpeg")
        self.v.start()
        key = self.v.key("clip.avi")
        result = poll(lambda: (reply if (reply := self.v.json("GET", "/api/prepare/" + key)[1])["state"]
                               != "converting" else None), 20)
        self.assertEqual(result["state"], "ready", result)

        status, headers, body = self.v.request("GET", "/media/" + key, headers={"Range": "bytes=0-31"})

        self.assertEqual((status, len(body)), (206, 32))
        self.assertTrue(headers["Content-Range"].startswith("bytes 0-31/"))
        self.assertFalse(os.path.exists(old))
        self.assertLessEqual(self.conversion_bytes(), 1024 * 1024)

    @unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe not on PATH")
    def test_oversized_video_survives_range_requests_but_yields_to_another_conversion(self):
        self.v.video("clip.avi", "mjpeg")
        self.v.heic("photo.heic")
        self.v.start()
        key = self.v.key("clip.avi")
        result = poll(lambda: (reply if (reply := self.v.json("GET", "/api/prepare/" + key)[1])["state"]
                               != "converting" else None), 20)
        self.assertEqual(result["state"], "ready", result)
        reader = self.v.server.app.media
        _, out = reader.video_source(self.v.server.app.item(key))
        with open(out, "ab") as file:
            file.truncate(2 * 1024 * 1024)

        for start in (0, 100):
            with self.subTest(start=start):
                status, _, body = self.v.request("GET", "/media/" + key,
                                                headers={"Range": "bytes=%d-%d" % (start, start + 31)})
                self.assertEqual((status, len(body)), (206, 32))
                self.assertTrue(os.path.exists(out))

        self.assertEqual(self.v.request("GET", "/media/" + self.v.key("photo.heic"))[0], 200)
        poll(lambda: not os.path.exists(out), 5)
        self.assertLessEqual(self.conversion_bytes(), 1024 * 1024)

    def test_eviction_failure_is_reported_and_can_be_retried(self):
        old = self.cached("heic", "old.jpg", 700_000)
        cache = media.ConversionCache(self.v.cfg)
        new = self.cached("video", "new.mp4", 700_000)
        output = io.StringIO()
        with redirect_stderr(output), \
                mock.patch.object(media.os, "remove", side_effect=PermissionError("file in use")), cache.protect(new):
            cache.used(new)

        self.assertIn(old, output.getvalue())
        self.assertIn("file in use", output.getvalue())
        self.assertTrue(os.path.exists(old))
        self.assertTrue(os.path.exists(new))
        cache.prune()
        self.assertFalse(os.path.exists(old))
        self.assertLessEqual(self.conversion_bytes(), 1024 * 1024)

    def test_failed_bind_does_not_run_startup_cleanup(self):
        self.v.start()
        path = self.cached("heic", "oversized.jpg", 2 * 1024 * 1024)
        with self.assertRaises(OSError):
            server.make_server(self.v.cfg, port=self.v.server.server_address[1], scan=False)
        self.assertTrue(os.path.exists(path))


class ImageWarningTests(unittest.TestCase):
    def test_thumbnail_and_display_warnings_identify_the_original_image(self):
        viewer = Viewer()
        self.addCleanup(viewer.close)
        path = viewer.path("warning.jpg")
        write_warning_jpeg(path)
        library.write_json(viewer.path("warning.json"),
                           {"id": "warning-photo", "date_taken": "2013-03-31T12:00:00", "rotation": 90})
        viewer.start()

        for route, operation in (("thumb", "generating thumbnail"), ("media", "rendering display image")):
            with self.subTest(operation=operation):
                output = io.StringIO()
                with warnings.catch_warnings(), redirect_stderr(output):
                    warnings.simplefilter("always")
                    status, headers, body = viewer.request("GET", "/%s/%s" % (route, viewer.key("warning.jpg")))

                self.assertEqual((status, headers["Content-Type"]), (200, "image/jpeg"))
                with Image.open(io.BytesIO(body)) as image:
                    self.assertEqual(image.size, (8, 8))
                self.assertIn(path, output.getvalue())
                self.assertIn(operation, output.getvalue())
                self.assertIn("Metadata Warning, tag 274 had too many entries: 3, expected 1", output.getvalue())


class ReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v = v = Viewer("Main", "Extra")
        try:
            v.jpeg("a.jpg", "2012:01:02 03:04:05", (1, 1, 1))
            v.jpeg("gps/b.jpg", "2015:06:07 08:09:10", (2, 2, 2))
            library.write_json(v.path("gps/b.json"),
                               {"id": "b-id", "title": "", "description": "", "type": "image", "file": "b.jpg",
                                "date_taken": "2015-06-07T08:09:10", "date_source": "exif", "location": GPS})
            v.heic("2013/c.heic", root="Extra")
            cls.rows = [[v.key("a.jpg"), "2012-01-02T03:04:05", 0, 0, 0],
                        [v.key("2013/c.heic", "Extra"), "2013-01-01T00:00:00", 0, 1, 4],  # date from the folder
                        [v.key("gps/b.jpg"), "2015-06-07T08:09:10", 0, 0, 1]]  # has a sidecar
            if FFMPEG:
                v.video("2016/a.mp4", "libx264", root="Extra")
                v.video("2017/b.avi", "mjpeg", root="Extra")
                cls.rows += [[v.key("2016/a.mp4", "Extra"), "2016-01-01T00:00:00", 1, 1, 4],
                             [v.key("2017/b.avi", "Extra"), "2017-01-01T00:00:00", 1, 1, 4]]
            v.start()
        except BaseException:
            v.close()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.v.close()

    def key(self, rel, root=None):
        return self.v.key(rel, root)

    def image(self, path):
        status, headers, body = self.v.request("GET", path)
        self.assertEqual((status, headers["Content-Type"]), (200, "image/jpeg"), path)
        with Image.open(io.BytesIO(body)) as im:
            self.assertEqual(im.format, "JPEG")

    # ---- listing and files

    def test_index_rows_are_in_date_order(self):
        status, listing = self.v.json("GET", "/api/index")

        self.assertEqual(status, 200)
        self.assertEqual(listing["roots"], ["Main", "Extra"])
        self.assertIsNone(listing["collection"])
        self.assertEqual([row[:5] for row in listing["items"]], self.rows)
        self.assertTrue(all(isinstance(row[5], str) and row[5] for row in listing["items"]))  # the version token

    def test_thumbnails_are_jpegs_for_jpeg_and_heic(self):
        self.image("/thumb/" + self.key("a.jpg"))
        self.image("/thumb/" + self.key("2013/c.heic", "Extra"))

    @unittest.skipUnless(FFMPEG, "ffmpeg not on PATH")
    def test_video_thumbnail_is_a_jpeg(self):
        self.image("/thumb/" + self.key("2016/a.mp4", "Extra"))

    def test_heic_is_served_as_jpeg(self):
        self.image("/media/" + self.key("2013/c.heic", "Extra"))

    def test_whole_image_is_served(self):
        status, headers, body = self.v.request("GET", "/media/" + self.key("a.jpg"))

        self.assertEqual((status, headers["Accept-Ranges"]), (200, "bytes"))
        with open(self.v.path("a.jpg"), "rb") as f:
            self.assertEqual(body, f.read())

    def test_range_request_gets_partial_content(self):
        status, headers, body = self.v.request("GET", "/media/" + self.key("a.jpg"), headers={"Range": "bytes=0-9"})

        size = os.path.getsize(self.v.path("a.jpg"))
        self.assertEqual(status, 206)
        self.assertEqual(headers["Content-Range"], "bytes 0-9/%d" % size)
        with open(self.v.path("a.jpg"), "rb") as f:
            self.assertEqual(body, f.read(10))

    def test_unsatisfiable_range_is_416(self):
        status, headers, _ = self.v.request("GET", "/media/" + self.key("a.jpg"), headers={"Range": "bytes=99999999-"})

        self.assertEqual(status, 416)
        self.assertEqual(headers["Content-Range"], "bytes */%d" % os.path.getsize(self.v.path("a.jpg")))

    # ---- video

    @unittest.skipUnless(FFMPEG, "ffmpeg not on PATH")
    def test_h264_mp4_is_served_directly(self):
        key = self.key("2016/a.mp4", "Extra")

        status, state = self.v.json("GET", "/api/prepare/" + key)
        self.assertEqual((status, state["state"], state["codec"]), (200, "ready", "h264"))
        status, headers, body = self.v.request("GET", "/media/%s?hevc=0" % key)

        self.assertEqual((status, headers["Content-Type"]), (200, "video/mp4"))
        with open(self.v.path("2016/a.mp4", "Extra"), "rb") as f:
            self.assertEqual(body, f.read())

    @unittest.skipUnless(FFMPEG, "ffmpeg not on PATH")
    def test_optional_spatial_audio_does_not_force_conversion(self):
        item = self.v.server.app.index.get(self.key("2016/a.mp4", "Extra"))
        for codecs in [("aac", "apple_apac"), ("apple_apac", "aac")]:
            with self.subTest(codecs=codecs):
                streams = [{"codec_type": "video", "codec_name": "hevc"}]
                streams += [{"codec_type": "audio", "codec_name": codec} for codec in codecs]
                proc = mock.Mock(returncode=0, stdout=json.dumps({"streams": streams}))
                reader = media.Media(self.v.cfg)
                try:
                    with mock.patch.object(media.subprocess, "run", return_value=proc):
                        self.assertEqual(reader.video_codecs(item), ("hevc", "aac"))
                        self.assertEqual(reader.video_source(item, hevc=True), ("ready", item.path))
                    self.assertEqual(reader.jobs, {})
                finally:
                    reader.pool.shutdown()

    @unittest.skipUnless(FFMPEG, "ffmpeg not on PATH")
    def test_cached_conversion_maps_the_compatible_audio_track(self):
        item = self.v.server.app.index.get(self.key("2016/a.mp4", "Extra"))
        reader = media.Media(self.v.cfg)
        out = reader._cached("video", ("compatible-audio-test",), ".mp4")
        streams = [{"index": 0, "codec_type": "video", "codec_name": "hevc"},
                   {"index": 1, "codec_type": "audio", "codec_name": "apple_apac"},
                   {"index": 2, "codec_type": "audio", "codec_name": "aac"}]
        commands = []

        def run(args, **kwargs):
            commands.append(args)
            if args[0] == reader.ffprobe:
                return mock.Mock(returncode=0, stdout=json.dumps({"streams": streams}))
            with open(args[-1], "wb") as f:
                f.write(b"converted fixture")
            return mock.Mock(returncode=0, stderr="")

        try:
            with mock.patch.object(media.subprocess, "run", side_effect=run):
                reader._convert(item.path, out)
            self.assertNotIn(out, reader.failed)
            self.assertEqual([commands[-1][i + 1] for i, arg in enumerate(commands[-1]) if arg == "-map"],
                             ["0:v:0", "0:2"])
        finally:
            reader.pool.shutdown()

    @unittest.skipUnless(FFMPEG, "ffmpeg not on PATH")
    def test_avi_is_converted_in_the_background(self):
        key = self.key("2017/b.avi", "Extra")

        def finished():
            state = self.v.json("GET", "/api/prepare/" + key)[1]
            return state if state["state"] != "converting" else None

        self.assertEqual(self.v.json("GET", "/api/prepare/" + key)[1]["state"], "converting")
        state = poll(finished, 30)
        status, headers, body = self.v.request("GET", "/media/%s?hevc=0" % key)

        self.assertEqual(state["state"], "ready", state)
        self.assertNotIn(state["codec"], (None, "h264", "hevc"))  # the original's, not the converted copy's
        self.assertEqual((status, headers["Content-Type"]), (200, "video/mp4"))
        self.assertGreater(len(body), 0)

    # ---- security

    def test_other_host_names_are_forbidden(self):
        status, _, _ = self.v.request("GET", "/api/status", headers={"X-Viewer": "1", "Host": "evil.example"})

        self.assertEqual(status, 403)

    def test_changes_need_the_viewer_header(self):
        key = self.key("a.jpg")
        for method, path in (("POST", "/api/delete"), ("PUT", "/api/item/%s/meta" % key),
                             ("DELETE", "/api/collections/x")):
            with self.subTest(method=method, path=path):
                self.assertEqual(self.v.request(method, path, body={"keys": [key]}, headers={})[0], 403)
        self.assertEqual(self.v.json("POST", "/api/delete", {"keys": []})[0], 200)

    # ---- item details

    def test_item_with_a_location_has_a_place(self):
        status, item = self.v.json("GET", "/api/item/" + self.key("gps/b.jpg"))

        self.assertEqual(status, 200)
        self.assertEqual((item["id"], item["location"], item["meta"]["location"]), ("b-id", GPS, GPS))
        self.assertIsInstance(item["place"], str)
        self.assertIn("Australia", item["place"])
        self.assertIn("date_taken", item["readonly"])
        self.assertEqual(item["collections"], [])

    def test_item_without_a_sidecar_or_location(self):
        _, item = self.v.json("GET", "/api/item/" + self.key("a.jpg"))

        self.assertEqual((item["meta"], item["location"], item["place"], item["id"]), (None, None, None, None))
        self.assertEqual(item["date"], "2012-01-02T03:04:05")


class WindowsSidecarTests(unittest.TestCase):
    def test_detail_and_metadata_edit_keep_online_only_sidecar_identity(self):
        v = Viewer()
        self.addCleanup(v.close)
        v.jpeg("photo.jpg")
        path, sidecar = v.path("photo.jpg"), v.path("photo.json")
        data = {"id": "existing-id", "file": "photo.jpg", "date_taken": "2010-02-03T04:05:06",
                "title": "Keep me"}
        library.write_json(sidecar, data)
        real = library.availability

        def state(candidate, st=None):
            return "online-only" if candidate in (path, sidecar) else real(candidate, st)

        with mock.patch.object(library, "can_read_sidecar", return_value=True), \
                mock.patch.object(library, "availability", side_effect=state), \
                mock.patch.object(library, "probe_image") as probe, \
                mock.patch.object(photo_id, "file_digest") as digest:
            v.start()
            coll = v.server.app.store.create("Existing collection", ["existing-id"])
            status, detail = v.json("GET", "/api/item/" + v.key("photo.jpg"))
            self.assertEqual(status, 200, detail)
            self.assertEqual(detail["meta"], data)
            self.assertEqual((detail["id"], detail["date"], detail["local"]),
                             ("existing-id", data["date_taken"], False))
            self.assertEqual([c["id"] for c in detail["collections"]], [coll["id"]])
            status, detail = v.json("PUT", "/api/item/%s/meta" % v.key("photo.jpg"),
                                    {"set": {"title": "Edited"}})
            self.assertEqual(status, 200, detail)
            self.assertEqual(detail["meta"], {**data, "title": "Edited"})
            self.assertEqual(v.keys(coll["id"]), [v.key("photo.jpg")])
        probe.assert_not_called()
        digest.assert_not_called()


class MacOpenedSidecarTests(unittest.TestCase):
    def test_opening_an_online_image_downloads_and_applies_its_sidecar(self):
        v = Viewer()
        self.addCleanup(v.close)
        v.jpeg("photo.jpg")
        path, sidecar = v.path("photo.jpg"), v.path("photo.json")
        data = {"id": "existing-id", "file": "photo.jpg", "date_taken": "2010-02-03T04:05:06",
                "title": "Downloaded metadata", "rotation": 90}
        library.write_json(sidecar, data)
        real = library.availability

        def state(candidate, st=None):
            return "online-only" if candidate in (path, sidecar) else real(candidate, st)

        with mock.patch.object(library.sys, "platform", "darwin"), \
                mock.patch.object(library, "availability", side_effect=state):
            v.start()
            item = v.server.app.item(v.key("photo.jpg"))
            self.assertEqual((item.id, item.sidecar, item.local), (None, None, False))

            status, _, _ = v.request("GET", "/media/" + item.key)

        self.assertEqual(status, 200)
        self.assertEqual((item.id, item.title, item.rotation, item.sidecar),
                         ("existing-id", "Downloaded metadata", 90, sidecar))

    def test_opening_reports_an_unreadable_existing_sidecar_instead_of_replacing_it(self):
        v = Viewer()
        self.addCleanup(v.close)
        v.jpeg("photo.jpg")
        path, sidecar = v.path("photo.jpg"), v.path("photo.json")
        with open(sidecar, "w", encoding="utf-8") as f:
            f.write("{broken")
        real = library.availability

        with mock.patch.object(library.sys, "platform", "darwin"), \
                mock.patch.object(library, "availability",
                                  side_effect=lambda candidate, st=None:
                                  "online-only" if candidate in (path, sidecar) else real(candidate, st)):
            v.start()
            status, result = v.json("GET", "/media/" + v.key("photo.jpg"))

        self.assertEqual(status, 400, result)
        self.assertIn("Could not download or read the metadata file", result["error"])
        self.assertEqual(os.path.exists(sidecar), True)

    def test_deleting_an_online_pair_hydrates_and_moves_its_existing_sidecar(self):
        v = Viewer()
        self.addCleanup(v.close)
        v.jpeg("photo.jpg")
        path, sidecar = v.path("photo.jpg"), v.path("photo.json")
        data = {"id": "existing-id", "file": "photo.jpg", "date_taken": "2010-02-03T04:05:06"}
        library.write_json(sidecar, data)
        real = library.availability

        def state(candidate, st=None):
            return "online-only" if candidate in (path, sidecar) else real(candidate, st)

        with mock.patch.object(library.sys, "platform", "darwin"), \
                mock.patch.object(library, "availability", side_effect=state):
            v.start()
            item = v.server.app.item(v.key("photo.jpg"))
            self.assertIsNone(item.sidecar)
            status, result = v.json("POST", "/api/delete", {"keys": [item.key]})

        self.assertEqual((status, result["errors"]), (200, []), result)
        self.assertEqual(result["deleted"], [item.key])
        self.assertEqual(sorted(os.listdir(v.trash)), ["photo.jpg", "photo.json"])


class OnlineOnlyTests(unittest.TestCase):
    """Prefer cached/shell previews, with downloads allowed only for browser thumbnail requests.
    The shell and the file attributes are faked."""

    @classmethod
    def setUpClass(cls):
        cls.v = v = Viewer()
        try:
            for n, name in enumerate(("cached", "shell", "none", "local", "fallback", "fallback2",
                                      "download", "unknown", "failed"), 1):
                v.jpeg("%s.jpg" % name, "2020:01:0%d 00:00:00" % n, (n, n, n))
            v.start()
        except BaseException:
            v.close()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.v.close()

    def setUp(self):
        self.offline, self.other_offline = set(), set()
        self.shell_calls, self.shell_results = [], []
        patches = [mock.patch.object(library, "is_local", lambda path: path not in self.offline),
                   mock.patch.object(library, "shell_can_preview", lambda path: path not in self.other_offline),
                   mock.patch.object(shellthumb, "image", self.shell),
                   mock.patch.object(media, "SHELL_PAUSE", 0)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def shell(self, path, size):
        self.shell_calls.append((os.path.basename(path), size))
        result = self.shell_results.pop(0) if self.shell_results else shellthumb.Unavailable("0x8004B205")
        if isinstance(result, Exception):
            raise result
        return result

    def thumb(self, name, size=256):
        status, headers, body = self.v.request("GET", "/thumb/%s?s=%d" % (self.v.key(name), size))
        return status, headers, body

    def test_a_thumbnail_made_while_local_is_still_served_once_online_only(self):
        self.assertEqual(self.thumb("cached.jpg")[0], 200)
        self.offline.add(self.v.path("cached.jpg"))

        status, headers, _ = self.thumb("cached.jpg")

        self.assertEqual((status, headers["Content-Type"]), (200, "image/jpeg"))
        self.assertEqual(self.shell_calls, [])

    def test_the_shell_supplies_a_thumbnail_once_it_has_extracted_it(self):
        self.offline.add(self.v.path("shell.jpg"))
        self.shell_results = [shellthumb.Unavailable("0x8004B205"), shellthumb.Unavailable("0x8004B205"),
                              Image.new("RGB", (800, 600), (9, 9, 9))]

        with mock.patch.object(media.Media, "_image_thumb", autospec=True) as read_the_file:
            status, headers, body = self.thumb("shell.jpg")

        self.assertEqual((status, headers["Content-Type"]), (200, "image/jpeg"))
        with Image.open(io.BytesIO(body)) as im:
            self.assertEqual(im.size, (256, 192))
        self.assertEqual(self.shell_calls, [("shell.jpg", 256)] * 3)
        read_the_file.assert_not_called()

    def test_background_no_preview_is_not_asked_for_again(self):
        self.offline.add(self.v.path("none.jpg"))
        app = self.v.server.app
        item = app.item(self.v.key("none.jpg"))

        with mock.patch.object(media.Media, "_image_thumb", autospec=True) as read_the_file:
            for _ in range(2):
                with self.assertRaises(media.NoPreview):
                    app.media.thumbnail(item)

        self.assertEqual(len(self.shell_calls), media.SHELL_ATTEMPTS)
        read_the_file.assert_not_called()

    def test_a_cached_thumbnail_of_the_other_size_is_the_fallback_when_the_shell_has_none(self):
        self.assertEqual(self.thumb("fallback.jpg", 256)[0], 200)  # cached while local
        self.offline.add(self.v.path("fallback.jpg"))

        status, headers, _ = self.thumb("fallback.jpg", 512)

        self.assertEqual((status, headers["Content-Type"]), (200, "image/jpeg"))
        self.assertEqual(len(self.shell_calls), media.SHELL_ATTEMPTS)  # the shell was tried first

    def test_a_larger_cached_thumbnail_serves_a_smaller_request_without_the_shell(self):
        self.assertEqual(self.thumb("fallback2.jpg", 512)[0], 200)
        self.offline.add(self.v.path("fallback2.jpg"))

        self.assertEqual(self.thumb("fallback2.jpg", 256)[0], 200)
        self.assertEqual(self.shell_calls, [])

    def test_an_online_only_file_that_is_not_a_onedrive_placeholder_is_never_given_to_the_shell(self):
        self.offline.add(self.v.path("none.jpg"))
        self.other_offline.add(self.v.path("none.jpg"))

        app = self.v.server.app
        with self.assertRaises(media.NoPreview):
            app.media.thumbnail(app.item(self.v.key("none.jpg")))
        self.assertEqual(self.shell_calls, [])

    def test_browser_downloads_only_after_shell_preview_fails_and_caches_the_result(self):
        self.offline.add(self.v.path("download.jpg"))

        status, headers, body = self.thumb("download.jpg")

        self.assertEqual((status, headers["Content-Type"]), (200, "image/jpeg"))
        with Image.open(io.BytesIO(body)) as im:
            self.assertEqual(im.format, "JPEG")
        self.assertEqual(len(self.shell_calls), media.SHELL_ATTEMPTS)
        with mock.patch.object(media.Media, "_image_thumb", autospec=True) as read_the_file:
            self.assertEqual(self.thumb("download.jpg")[0], 200)
        read_the_file.assert_not_called()
        self.assertEqual(len(self.shell_calls), media.SHELL_ATTEMPTS)

    def test_browser_can_read_provider_unknown_original_without_using_windows_shell(self):
        self.offline.add(self.v.path("unknown.jpg"))
        self.other_offline.add(self.v.path("unknown.jpg"))

        self.assertEqual(self.thumb("unknown.jpg")[0], 200)
        self.assertEqual(self.shell_calls, [])

    def test_download_or_decode_failure_is_reported(self):
        self.offline.add(self.v.path("failed.jpg"))
        self.other_offline.add(self.v.path("failed.jpg"))
        with mock.patch.object(media.Media, "_image_thumb", side_effect=OSError("download failed")):
            status, _, body = self.thumb("failed.jpg")
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(body)["error"], "OSError: download failed")

    def test_local_files_never_use_the_shell(self):
        self.assertEqual(self.thumb("local.jpg")[0], 200)
        self.assertEqual(self.shell_calls, [])


class WarmTests(unittest.TestCase):
    def test_makes_both_sizes_for_local_items_and_leaves_online_only_ones(self):
        v = Viewer()
        self.addCleanup(v.close)
        v.jpeg("a.jpg", "2020:01:01 00:00:00")
        v.jpeg("b.jpg", "2020:01:02 00:00:00")
        index = library.Index(v.cfg)
        index.scan()

        with mock.patch.object(library, "is_local", lambda path: path != v.path("b.jpg")):
            result = warm_thumbnails.warm(index, media.Media(v.cfg), workers=2, report=lambda *args: None)

        self.assertEqual(result, (1, 1, []))
        made = [f for _, _, files in os.walk(v.cfg.cache_path("cache", "thumbs")) for f in files]
        self.assertEqual(len(made), len(media.THUMB_SIZES))


class DateChangeTests(unittest.TestCase):
    def setUp(self):
        self.v = Viewer()
        self.addCleanup(self.v.close)
        self.rel = "2020/12/20201210-020944.photo-id.jpg"
        self.v.jpeg(self.rel, "2020:12:10 12:09:44")
        self.sidecar = self.v.path("2020/12/20201210-020944.photo-id.json")
        self.before = {"id": "photo-id", "title": "Beach", "type": "image",
                       "file": os.path.basename(self.rel), "date_taken": "2020-12-10T02:09:44",
                       "date_source": "iphoto", "original_date_taken": "2020-12-10T12:09:44",
                       "iphoto": {"date_taken": "2020-12-10T02:09:44+00:00"}}
        library.write_json(self.sidecar, self.before)
        self.v.start()
        self.key = self.v.key(self.rel)

    def change(self, date, key=None):
        return self.v.json("PUT", "/api/item/%s/date" % (key or self.key), {"date_taken": date})

    def test_original_preset_and_preview_do_not_convert_time_or_write_metadata(self):
        status, options = self.v.json("GET", "/api/item/%s/date" % self.key)
        self.assertEqual(status, 200)
        self.assertEqual(options["original"], "2020-12-10T12:09:44+10:00")
        self.assertTrue(options["organized"])
        status, preview = self.v.json("GET", "/api/item/%s/date?date=2021-01-01T03:04:05" % self.key)
        self.assertEqual(status, 200)
        self.assertEqual(preview["rel"], os.path.join("2021", "01", "20210101-030405.photo-id.jpg"))
        self.assertEqual(library.read_sidecar(self.sidecar), self.before)
        status, changed = self.change(options["original"])
        self.assertEqual(status, 200, changed)
        self.assertEqual(changed["date"], "2020-12-10T12:09:44+10:00")

    def test_move_preserves_media_identity_collections_and_survives_rescan(self):
        original_path = self.v.path(self.rel)
        digest = photo_id.file_digest(original_path)
        mtime = os.stat(original_path).st_mtime_ns
        status, collection = self.v.json("POST", "/api/collections", {"name": "Trip", "keys": [self.key]})
        self.assertEqual(status, 201)
        status, changed = self.change("2021-01-01T03:04:05")
        self.assertEqual(status, 200, changed)
        new_rel = "2021/01/20210101-030405.photo-id.jpg"
        new_path = self.v.path(new_rel)
        self.assertEqual(changed["key"], self.v.key(new_rel))
        self.assertFalse(os.path.exists(original_path))
        self.assertFalse(os.path.exists(self.sidecar))
        self.assertEqual(photo_id.file_digest(new_path), digest)
        self.assertEqual(os.stat(new_path).st_mtime_ns, mtime)
        status, detail = self.v.json("GET", "/api/item/" + changed["key"])
        self.assertEqual(status, 200)
        self.assertEqual(detail["id"], "photo-id")
        self.assertEqual(detail["meta"]["original_date_taken"], self.before["original_date_taken"])
        self.assertEqual(detail["meta"]["iphoto"], self.before["iphoto"])
        self.assertEqual(detail["meta"]["previous_names"], [os.path.basename(self.rel)])
        self.assertEqual(detail["meta"]["date_history"][0]["date_taken"], self.before["date_taken"])
        self.assertEqual(self.v.keys(collection["id"]), [changed["key"]])
        self.v.server.app.index.scan()
        self.assertEqual(self.v.rows()[0][1], "2021-01-01T03:04:05")

    def test_migrated_provenance_survives_date_changes_without_reintroducing_legacy_names(self):
        data = {**self.before, "metadata_version": 1,
                "import_info": [{"source": "iphoto", "metadata": self.before["iphoto"]}]}
        data.pop("iphoto")
        library.write_json(self.sidecar, data)
        self.v.server.app.index.scan()
        self.assertEqual(self.v.json("GET", "/api/item/%s/date" % self.key)[0], 200)
        status, changed = self.change("2021-01-01T03:04:05")
        self.assertEqual(status, 200, changed)
        detail = self.v.json("GET", "/api/item/" + changed["key"])[1]
        self.assertEqual(detail["meta"]["import_info"], data["import_info"])
        self.assertNotIn("previous_names", detail["meta"])
        self.assertEqual(detail["meta"]["date_history"][0]["file"], os.path.normpath(self.rel))

    def test_date_move_does_not_separate_an_item_from_its_track_archive(self):
        archive = Path(self.sidecar).with_name("tracks.json")
        archive.write_text('{"tracks": [], "packets": []}', encoding="utf-8")
        data = {**self.before, "extra_tracks_archive": {"file": archive.name}}
        library.write_json(self.sidecar, data)
        status, result = self.change("2021-01-01T03:04:05")
        self.assertEqual(status, 400, result)
        self.assertIn("track archive", result["error"])
        self.assertTrue(Path(self.v.path(self.rel)).is_file())
        self.assertEqual(library.read_sidecar(self.sidecar), data)
        self.assertEqual(archive.read_text(encoding="utf-8"), '{"tracks": [], "packets": []}')
        self.assertFalse(Path(self.v.path("2021/01")).exists())

        status, changed = self.change("2020-12-11T03:04:05")
        self.assertEqual(status, 200, changed)
        _, detail = self.v.json("GET", "/api/item/" + changed["key"])
        self.assertEqual(detail["meta"]["extra_tracks_archive"], data["extra_tracks_archive"])

    def test_folder_and_filename_conventions_are_inferred_independently(self):
        cases = [
            ("holiday/IMG_9116.jpg", "holiday/IMG_9116.jpg"),
            ("holiday/20201210-020944.IMG_9116.jpg", "holiday/20210101-030405.IMG_9116.jpg"),
            ("2020/12/IMG_9116.jpg", "2021/01/IMG_9116.jpg"),
            ("nested/2020/12/IMG_9116.jpg", "nested/2021/01/IMG_9116.jpg"),
            ("2020/13/IMG_9116.jpg", "2020/13/IMG_9116.jpg"),
        ]
        for old, new in cases:
            with self.subTest(path=old):
                self.v.jpeg(old, "2020:12:10 12:09:44")
                self.v.server.app.index.scan()
                status, changed = self.change("2021-01-01T03:04:05", self.v.key(old))
                self.assertEqual(status, 200, changed)
                self.assertEqual(changed["key"], self.v.key(new))
                self.assertTrue(os.path.isfile(self.v.path(new)))

    def test_original_preset_falls_back_to_embedded_exif(self):
        data = dict(self.before)
        del data["original_date_taken"]
        library.write_json(self.sidecar, data)
        status, options = self.v.json("GET", "/api/item/%s/date" % self.key)
        self.assertEqual(status, 200)
        self.assertEqual(options["original"], "2020-12-10T12:09:44+10:00")

    def test_invalid_dates_and_cloud_originals_leave_files_unchanged(self):
        for value in ("2020-02-30T12:00:00", "2020-12-10", "2020-12-10T12:00:00+15:00", None, 123):
            with self.subTest(value=value):
                status, error = self.change(value)
                self.assertEqual(status, 400, error)
                self.assertEqual(library.read_sidecar(self.sidecar), self.before)
        with mock.patch.object(library, "is_local", return_value=False):
            status, error = self.change("2020-12-10T12:09:44")
        self.assertEqual(status, 400, error)
        self.assertIn("Open", error["error"])
        self.assertEqual(library.read_sidecar(self.sidecar), self.before)

    def test_media_and_sidecar_collisions_never_overwrite_destinations(self):
        target = self.v.path("2021/01/20210101-030405.photo-id.jpg")
        for collision in (target, os.path.splitext(target)[0] + ".json"):
            with self.subTest(path=collision):
                os.makedirs(os.path.dirname(collision), exist_ok=True)
                with open(collision, "wb") as f:
                    f.write(b"existing user data")
                status, error = self.change("2021-01-01T03:04:05")
                self.assertEqual(status, 400, error)
                with open(collision, "rb") as f:
                    self.assertEqual(f.read(), b"existing user data")
                self.assertTrue(os.path.isfile(self.v.path(self.rel)))
                self.assertEqual(library.read_sidecar(self.sidecar), self.before)
                os.remove(collision)

    def test_failed_sidecar_move_or_write_rolls_back_the_pair(self):
        move = application.App._move_date_file
        target = self.v.path("2021/01/20210101-030405.photo-id.json")

        def fail_move(source, destination):
            if source == self.sidecar:
                raise PermissionError("metadata is in use")
            move(source, destination)

        for patch in (mock.patch.object(application.App, "_move_date_file", side_effect=fail_move),
                      mock.patch.object(library, "write_json", side_effect=PermissionError("cannot save metadata"))):
            with self.subTest(failure=patch):
                with patch:
                    status, error = self.change("2021-01-01T03:04:05")
                self.assertEqual(status, 500, error)
                self.assertTrue(os.path.isfile(self.v.path(self.rel)))
                self.assertFalse(os.path.exists(target))
                self.assertEqual(library.read_sidecar(self.sidecar), self.before)
                self.assertEqual(self.v.keys(), [self.key])
                self.assertIsNone(self.v.server.app.undo_state())

    def test_undo_restores_date_and_paths_without_losing_later_metadata_edits(self):
        status, changed = self.change("2021-01-01T03:04:05")
        self.assertEqual(status, 200, changed)
        self.v.json("PUT", "/api/item/%s/meta" % changed["key"], {"set": {"title": "New title"}})
        status, result = self.v.json("POST", "/api/undo")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["restored"]["photos"], [self.key])
        data = library.read_sidecar(self.sidecar)
        self.assertEqual(data, {**self.before, "title": "New title"})
        self.assertEqual(self.v.rows()[0][1], self.before["date_taken"])
        self.assertEqual(self.v.restore_calls, [])

    def test_undo_collision_keeps_correction_and_undo_available(self):
        status, changed = self.change("2021-01-01T03:04:05")
        self.assertEqual(status, 200, changed)
        with open(self.v.path(self.rel), "wb") as f:
            f.write(b"another photo")
        status, error = self.v.json("POST", "/api/undo")
        self.assertEqual(status, 400, error)
        self.assertTrue(os.path.exists(self.v.path("2021/01/20210101-030405.photo-id.jpg")))
        self.assertIsNotNone(self.v.server.app.undo_state())

    def test_repeated_corrections_undo_in_order(self):
        status, first = self.change("2021-01-01T03:04:05")
        self.assertEqual(status, 200, first)
        status, second = self.change("2022-02-02T04:05:06", first["key"])
        self.assertEqual(status, 200, second)
        status, undone = self.v.json("POST", "/api/undo")
        self.assertEqual(status, 200, undone)
        self.assertEqual(self.v.keys(), [first["key"]])
        status, undone = self.v.json("POST", "/api/undo")
        self.assertEqual(status, 200, undone)
        self.assertEqual(self.v.keys(), [self.key])
        self.assertEqual(library.read_sidecar(self.sidecar), self.before)

    def test_editor_preserves_explicit_offset_and_unknown_zone_and_undo(self):
        status, changed = self.change("2020-12-10T12:09:44+10:00")
        self.assertEqual(status, 200, changed)
        status, detail = self.v.json("GET", "/api/item/" + changed["key"])
        self.assertEqual(detail["date"], "2020-12-10T12:09:44+10:00")
        self.assertEqual(detail["meta"]["date_timezone_source"], "manual")
        status, options = self.v.json("GET", "/api/item/%s/date" % changed["key"])
        self.assertEqual(options["date"], "2020-12-10T12:09:44+10:00")
        self.v.server.app.index.scan()
        self.assertEqual(self.v.rows()[0][1], "2020-12-10T12:09:44+10:00")
        status, unknown = self.change("2020-12-10T12:09:44", changed["key"])
        self.assertEqual(status, 200, unknown)
        self.assertEqual(unknown["date"], "2020-12-10T12:09:44")
        status, undone = self.v.json("POST", "/api/undo")
        self.assertEqual(status, 200, undone)
        status, detail = self.v.json("GET", "/api/item/" + changed["key"])
        self.assertEqual(detail["date"], "2020-12-10T12:09:44+10:00")
        self.assertEqual(detail["meta"]["date_timezone_source"], "manual")

    def test_original_preset_retains_a_matching_embedded_offset(self):
        path = self.v.path(self.rel)
        write_jpeg(path, "2020:12:10 12:09:44", offset="+10:00")
        status, options = self.v.json("GET", "/api/item/%s/date" % self.key)
        self.assertEqual(status, 200, options)
        self.assertEqual(options["original"], "2020-12-10T12:09:44+10:00")

    def test_original_preset_does_not_infer_an_offset_from_conflicting_provider_records(self):
        data = {**self.before, "metadata_version": 1}
        data.pop("iphoto")
        data["import_info"] = [
            {"source": "iphoto", "metadata": {"date_taken": "2020-12-10T02:09:44Z"}},
            {"source": "iphoto", "metadata": {"date_taken": "2020-12-10T03:09:44Z"}},
        ]
        library.write_json(self.sidecar, data)
        before = Path(self.sidecar).read_bytes()
        status, options = self.v.json("GET", "/api/item/%s/date" % self.key)
        self.assertEqual(status, 200, options)
        self.assertEqual(options["original"], "2020-12-10T12:09:44")
        self.assertEqual(Path(self.sidecar).read_bytes(), before)


class ChangeTests(unittest.TestCase):
    def setUp(self):
        self.v = v = Viewer()
        self.addCleanup(v.close)
        for n, name in enumerate(("p1", "p2", "p3"), 1):
            v.jpeg(name + ".jpg", "201%d:01:01 00:00:00" % n, (n, n, n))
        v.start()
        self.k1, self.k2, self.k3 = (v.key(n + ".jpg") for n in ("p1", "p2", "p3"))

    def sidecar(self, name):
        return library.read_sidecar(self.v.path(name + ".json"))

    def collection_files(self):
        directory = self.v.cfg.collections_dir
        return [library.read_sidecar(os.path.join(directory, n)) for n in os.listdir(directory)]

    def create_collection(self, keys, name="Trip"):
        status, made = self.v.json("POST", "/api/collections", {"name": name, "keys": keys})
        self.assertEqual(status, 201, made)
        return made

    # ---- metadata

    def test_meta_is_written_to_the_sidecar(self):
        status, item = self.v.json("PUT", "/api/item/%s/meta" % self.k1,
                                   {"set": {"title": "Beach", "tags": ["sun", "sea"]}})

        self.assertEqual(status, 200)
        self.assertEqual((item["meta"]["title"], item["meta"]["tags"]), ("Beach", ["sun", "sea"]))
        self.assertEqual(self.sidecar("p1")["tags"], ["sun", "sea"])
        self.assertEqual(self.sidecar("p1")["title"], "Beach")
        self.assertEqual(self.v.json("PUT", "/api/item/%s/meta" % self.k1, {"remove": ["tags"]})[0], 200)
        self.assertNotIn("tags", self.sidecar("p1"))

    def test_identity_capture_and_provenance_fields_cannot_be_edited_or_removed(self):
        for field in ("id", "date_taken", "original_date_taken", "source_paths", "extra_tracks_archive"):
            for change in ({"set": {field: "x"}}, {"remove": [field]}):
                with self.subTest(field=field, change=change):
                    status, error = self.v.json("PUT", "/api/item/%s/meta" % self.k1, change)
                    self.assertEqual(status, 400)
                    self.assertIn("read-only", error["error"])
        self.assertIsNone(self.sidecar("p1"))

    def test_fields_offers_common_names_and_what_the_library_already_uses(self):
        self.v.json("PUT", "/api/item/%s/meta" % self.k1,
                    {"set": {"mood": "calm", "title": "Beach", "comments": ["Keep this existing information"]}})

        status, fields = self.v.json("GET", "/api/fields")

        self.assertEqual(status, 200)
        offered = [f["name"] for f in fields["predefined"]]
        for name in ("title", "description", "tags", "location", "place", "people", "event"):
            self.assertIn(name, offered)
        self.assertFalse({"comments", "notes", "source"} & set(offered))
        self.assertFalse(set(offered) & set(fields["readonly"]))
        self.assertEqual([f["name"] for f in fields["seen"]], ["comments", "mood"])
        self.assertEqual(self.sidecar("p1")["comments"], ["Keep this existing information"])

    def test_location_is_validated_when_added_and_edited(self):
        invalid = ["Brisbane", {}, [], {"lat": 10}, {"lat": True, "lon": 0},
                   {"lat": "-27.47", "lon": 153.02}, {"lat": 91, "lon": 0},
                   {"lat": 0, "lon": -181}, {"lat": float("nan"), "lon": 0},
                   {"lat": 0, "lon": float("inf")}]
        for existing in (False, True):
            if existing:
                status, _ = self.v.json("PUT", "/api/item/%s/meta" % self.k1, {"set": {"location": GPS}})
                self.assertEqual(status, 200)
            before = self.sidecar("p1")
            for value in invalid:
                with self.subTest(existing=existing, value=value):
                    status, error = self.v.json("PUT", "/api/item/%s/meta" % self.k1,
                                                {"set": {"location": value}})
                    self.assertEqual(status, 400)
                    self.assertIn("latitude", error["error"])
                    self.assertEqual(self.sidecar("p1"), before)

    def test_invalid_legacy_location_moves_to_place_without_overwriting_place(self):
        self.v.json("PUT", "/api/item/%s/meta" % self.k1, {"set": {"title": "Original"}})
        for value in ("Beach", {"lat": 91, "lon": 0}, False):
            for place in (None, "My place"):
                with self.subTest(location=value, place=place):
                    original = {**self.sidecar("p1"), "location": value}
                    original.pop("place", None)
                    if place:
                        original["place"] = place
                    library.write_json(self.v.path("p1.json"), original)
                    expected = place or (value if isinstance(value, str) else json.dumps(value))

                    status, item = self.v.json("GET", "/api/item/" + self.k1)

                    self.assertEqual(status, 200)
                    self.assertIsNone(item["location"])
                    self.assertNotIn("location", item["meta"])
                    self.assertEqual((item["place"], item["meta"]["place"]), (expected, expected))
                    self.assertEqual(self.sidecar("p1"), original)  # Reading does not rewrite a sidecar.
                    status, _ = self.v.json("PUT", "/api/item/%s/meta" % self.k1, {"set": {"title": "Edited"}})
                    self.assertEqual(status, 200)
                    self.assertNotIn("location", self.sidecar("p1"))
                    self.assertEqual(self.sidecar("p1")["place"], expected)

    def test_coordinates_fill_a_missing_place_and_preserve_custom_names(self):
        status, item = self.v.json("PUT", "/api/item/%s/meta" % self.k1, {"set": {"location": GPS}})

        self.assertEqual(status, 200)
        self.assertIn("Australia", self.sidecar("p1")["place"])
        self.assertEqual(item["place"], self.sidecar("p1")["place"])
        status, item = self.v.json("PUT", "/api/item/%s/meta" % self.k1,
                                   {"set": {"location": {"lat": 90, "lon": 180}, "place": "My holiday"}})
        self.assertEqual(status, 200)
        self.assertEqual((item["place"], self.sidecar("p1")["place"]), ("My holiday", "My holiday"))
        status, item = self.v.json("PUT", "/api/item/%s/meta" % self.k1, {"remove": ["place"]})
        self.assertEqual(status, 200)
        self.assertNotIn("place", self.sidecar("p1"))
        self.assertNotIn("place", item["meta"])
        self.assertTrue(item["place"])  # Details still has a derived fallback.

    def test_replacing_invalid_location_preserves_its_legacy_place_text(self):
        self.v.json("PUT", "/api/item/%s/meta" % self.k1, {"set": {"title": "Original"}})
        original = {**self.sidecar("p1"), "location": "My beach"}
        library.write_json(self.v.path("p1.json"), original)

        status, item = self.v.json("PUT", "/api/item/%s/meta" % self.k1, {"set": {"location": GPS}})

        self.assertEqual(status, 200)
        self.assertEqual((self.sidecar("p1")["location"], self.sidecar("p1")["place"]), (GPS, "My beach"))
        self.assertEqual(item["place"], "My beach")

    # ---- deleting


    def test_delete_moves_the_media_and_its_sidecar_to_the_trash(self):
        self.v.json("PUT", "/api/item/%s/meta" % self.k1, {"set": {"title": "x"}})

        status, result = self.v.json("POST", "/api/delete", {"keys": [self.k1]})

        self.assertEqual(status, 200)
        self.assertEqual((result["deleted"], result["errors"]), ([self.k1], []))
        self.assertEqual(sorted(os.listdir(self.v.trash)), ["p1.jpg", "p1.json"])
        self.assertEqual(sorted(os.listdir(self.v.roots["Main"])), ["p2.jpg", "p3.jpg"])
        self.assertEqual(self.v.keys(), [self.k2, self.k3])

    def test_deleting_an_unknown_key_is_reported_not_raised(self):
        status, result = self.v.json("POST", "/api/delete", {"keys": [NO_SUCH_KEY, self.k2]})

        self.assertEqual(status, 200)
        self.assertEqual(result["deleted"], [self.k2])
        self.assertEqual([e["key"] for e in result["errors"]], [NO_SUCH_KEY])
        self.assertEqual(self.v.keys(), [self.k1, self.k3])

    def test_a_selection_goes_to_the_trash_in_one_operation_for_the_photos_and_one_for_their_sidecars(self):
        for key in (self.k1, self.k2):
            self.v.json("PUT", "/api/item/%s/meta" % key, {"set": {"title": "x"}})

        result = self.v.json("POST", "/api/delete", {"keys": [self.k1, self.k2, self.k3]})[1]

        self.assertEqual((result["deleted"], result["errors"]), ([self.k1, self.k2, self.k3], []))
        self.assertEqual(self.v.trash_calls, [[self.v.path(n) for n in ("p1.jpg", "p2.jpg", "p3.jpg")],
                                              [self.v.path(n) for n in ("p1.json", "p2.json")]])

    def test_a_photo_that_cannot_be_moved_keeps_its_sidecar_and_the_rest_are_still_deleted(self):
        for key in (self.k1, self.k2):
            self.v.json("PUT", "/api/item/%s/meta" % key, {"set": {"title": "x"}})
        self.v.cannot_trash.add(self.v.path("p2.jpg"))

        result = self.v.json("POST", "/api/delete", {"keys": [self.k1, self.k2, self.k3]})[1]

        self.assertEqual(result["deleted"], [self.k1, self.k3])
        self.assertEqual([e["key"] for e in result["errors"]], [self.k2])
        self.assertIn("in use", result["errors"][0]["error"])
        self.assertEqual(sorted(os.listdir(self.v.roots["Main"])), ["p2.jpg", "p2.json"])
        self.assertEqual(sorted(os.listdir(self.v.trash)), ["p1.jpg", "p1.json", "p3.jpg"])
        self.assertEqual(self.v.keys(), [self.k2])
        self.assertEqual(sorted(self.undo()[1]["restored"]["photos"]), [self.k1, self.k3])

    # ---- collections

    def test_creating_a_collection_creates_the_sidecars_it_needs(self):
        made = self.create_collection([self.k1, self.k2])

        (stored,) = self.collection_files()
        self.assertEqual((made["name"], made["count"]), ("Trip", 2))
        self.assertEqual(stored["id"], made["id"])
        self.assertEqual(stored["items"], [self.sidecar("p1")["id"], self.sidecar("p2")["id"]])
        self.assertIsNone(self.sidecar("p3"))

    def test_collection_view_lists_exactly_its_items(self):
        made = self.create_collection([self.k1, self.k3])

        status, listing = self.v.json("GET", "/api/index?collection=" + made["id"])

        self.assertEqual(status, 200)
        self.assertEqual([row[0] for row in listing["items"]], [self.k1, self.k3])
        self.assertEqual(listing["collection"], {"id": made["id"], "name": "Trip", "description": "", "count": 2,
                                                 "missing": 0})
        self.assertEqual(self.v.keys(), [self.k1, self.k2, self.k3])

    def test_add_and_remove(self):
        cid = self.create_collection([self.k1, self.k2])["id"]

        added = self.v.json("POST", "/api/collections/%s/add" % cid, {"keys": [self.k2, self.k3]})[1]
        self.assertEqual(added, {"added": 1, "already": 1})
        self.assertEqual(self.v.keys(cid), [self.k1, self.k2, self.k3])
        removed = self.v.json("POST", "/api/collections/%s/remove" % cid, {"keys": [self.k1]})[1]
        self.assertEqual(removed, {"removed": 1})
        self.assertEqual(self.v.keys(cid), [self.k2, self.k3])

    def test_item_details_list_its_collections(self):
        made = self.create_collection([self.k1])

        _, member = self.v.json("GET", "/api/item/" + self.k1)
        _, other = self.v.json("GET", "/api/item/" + self.k2)

        self.assertEqual([(c["id"], c["name"]) for c in member["collections"]], [(made["id"], "Trip")])
        self.assertEqual(other["collections"], [])

    def test_deleting_a_collection_moves_its_file_to_the_trash(self):
        cid = self.create_collection([self.k1])["id"]

        status, result = self.v.json("DELETE", "/api/collections/" + cid)

        self.assertEqual(status, 200)
        self.assertEqual((result["deleted"], result["photos"]), (cid, {"deleted": [], "errors": []}))
        self.assertEqual(os.listdir(self.v.trash), ["Trip.json"])
        self.assertEqual(self.v.json("GET", "/api/collections")[1], {"collections": []})
        self.assertEqual(self.v.json("GET", "/api/index?collection=" + cid)[0], 404)
        self.assertEqual(self.v.keys(), [self.k1, self.k2, self.k3])

    def test_deleting_a_collection_can_delete_its_photos_too(self):
        cid = self.create_collection([self.k1, self.k3])["id"]

        status, result = self.v.json("DELETE", "/api/collections/%s?photos=1" % cid)

        self.assertEqual(status, 200)
        self.assertEqual((result["deleted"], sorted(result["photos"]["deleted"]), result["photos"]["errors"]),
                         (cid, sorted([self.k1, self.k3]), []))
        self.assertIn("Trip.json", os.listdir(self.v.trash))
        self.assertIn("p1.jpg", os.listdir(self.v.trash))
        self.assertEqual(self.v.keys(), [self.k2])
        self.assertEqual(self.v.json("GET", "/api/collections")[1], {"collections": []})

    def test_a_collection_survives_when_one_of_its_photos_cannot_be_deleted(self):
        cid = self.create_collection([self.k1, self.k2])["id"]
        self.v.cannot_trash.add(self.v.path("p2.jpg"))

        status, result = self.v.json("DELETE", "/api/collections/%s?photos=1" % cid)

        self.assertEqual(status, 200)
        self.assertIsNone(result["deleted"])
        self.assertEqual([e["key"] for e in result["photos"]["errors"]], [self.k2])
        self.assertEqual(self.v.keys(cid), [self.k2])  # what is left of it can be tried again
        self.assertEqual(len(self.v.json("GET", "/api/collections")[1]["collections"]), 1)

    def test_deletion_cleans_memberships_and_undo_preserves_later_collection_edits(self):
        first = self.create_collection([self.k1, self.k2], "First")["id"]
        second = self.create_collection([self.k1], "Second")["id"]
        self.v.cannot_trash.add(self.v.path("p2.jpg"))

        deleted = self.delete(self.k1, self.k2)

        self.assertEqual(deleted["deleted"], [self.k1])
        self.assertEqual(self.v.keys(first), [self.k2])
        self.assertEqual(self.v.keys(second), [])
        self.assertEqual(self.v.json("GET", "/api/index?collection=" + first)[1]["collection"]["missing"], 0)
        self.v.json("POST", "/api/collections/%s/add" % first, {"keys": [self.k3]})
        self.v.json("POST", "/api/collections/%s/rename" % first, {"name": "Edited"})

        status, restored = self.undo()

        self.assertEqual((status, restored["errors"]), (200, []))
        self.assertEqual(self.v.keys(first), [self.k1, self.k2, self.k3])
        self.assertEqual(self.v.keys(second), [self.k1])
        self.assertEqual(self.v.server.app.store.get(first)["name"], "Edited")

    def test_only_deleting_the_last_copy_removes_membership(self):
        cid = self.create_collection([self.k1])["id"]
        shutil.copy2(self.v.path("p1.jpg"), self.v.path("duplicate.jpg"))
        original = self.sidecar("p1")
        library.write_json(self.v.path("duplicate.json"), {**original, "file": "duplicate.jpg"})
        self.v.server.app.index.scan()
        duplicate = self.v.key("duplicate.jpg")

        self.delete(self.k1)
        self.assertEqual(self.v.keys(cid), [duplicate])
        self.assertEqual(self.v.server.app.store.get(cid)["items"], [original["id"]])
        self.delete(duplicate)
        self.assertEqual(self.v.server.app.store.get(cid)["items"], [])
        self.assertEqual(self.undo()[1]["errors"], [])
        self.assertEqual(self.v.keys(cid), [duplicate])

    def test_batch_deletion_writes_only_affected_collections_once_without_scanning(self):
        app = self.v.server.app
        cid = self.create_collection([self.k1, self.k2])["id"]
        for n in range(10):
            app.store.create("Unrelated %d" % n, ["other-%d" % n])
        with mock.patch.object(app.store, "_paths", side_effect=AssertionError("unexpected collection scan")), \
                mock.patch.object(collection_store, "write_json", wraps=collection_store.write_json) as write:
            result = self.delete(self.k1, self.k2)
            self.assertEqual(self.v.json("GET", "/api/collections")[0], 200)
        self.assertEqual(result["errors"], [])
        self.assertEqual(write.call_count, 1)
        self.assertEqual(app.store.get(cid)["items"], [])

    def test_membership_write_failure_is_reported_and_photo_undo_is_still_available(self):
        cid = self.create_collection([self.k1])["id"]
        with mock.patch.object(collection_store, "write_json", side_effect=OSError("disk full")):
            deleted = self.delete(self.k1)
        self.assertEqual(deleted["deleted"], [self.k1])
        self.assertEqual(len(deleted["errors"]), 1)
        self.assertIn("collection cleanup failed", deleted["errors"][0]["error"])
        self.assertIn("disk full", deleted["errors"][0]["error"])
        self.assertEqual(self.undo()[1]["restored"]["photos"], [self.k1])
        self.assertEqual(self.v.keys(cid), [self.k1])

    def test_undo_restores_only_successful_photos_and_does_not_recreate_missing_collections(self):
        app = self.v.server.app
        cid = self.create_collection([self.k1, self.k2])["id"]
        self.delete(self.k1, self.k2)
        self.v.cannot_restore.add(self.v.path("p2.jpg"))
        result = self.undo()[1]
        self.assertEqual(self.v.keys(cid), [self.k1])
        self.assertEqual(len(result["errors"]), 1)
        self.delete(self.k1)
        app.store.delete(cid)
        result = self.undo()[1]
        self.assertEqual(result["restored"]["photos"], [self.k1])
        self.assertEqual(len(result["errors"]), 1)
        self.assertIsNone(app.store.get(cid))

    def test_explicit_cleanup_previews_backs_up_and_removes_only_missing_references(self):
        app = self.v.server.app
        cid = self.create_collection([self.k1])["id"]
        app.store.add(cid, ["already-missing"])
        path = os.path.join(self.v.cfg.collections_dir, "Trip.json")
        with open(path, "rb") as f:
            before = f.read()
        app.start_scan()
        poll(lambda: not app.scan_lock.locked(), 20)
        self.assertEqual(app.store.get(cid)["items"], [self.sidecar("p1")["id"], "already-missing"])
        status, preview = self.v.json("GET", "/api/collections/missing")
        self.assertEqual(status, 200)
        self.assertEqual(preview["collections"], [{"id": cid, "name": "Trip", "items": ["already-missing"]}])
        summaries = self.v.json("GET", "/api/collections")[1]["collections"]
        self.assertEqual(summaries[0]["missing"], 1)
        status, result = self.v.json("POST", "/api/collections/prune-missing", {"revision": preview["revision"]})
        self.assertEqual(status, 200, result)
        self.assertEqual((result["removed"], result["collections"], result["errors"]), (1, 1, []))
        with open(os.path.join(result["backup"], "Trip.json"), "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(self.v.keys(cid), [self.k1])
        self.assertEqual(len(self.v.json("GET", "/api/collections")[1]["collections"]), 1)
        self.assertEqual(self.v.keys(), [self.k1, self.k2, self.k3])
        self.assertIsNone(app.undo_state())
        self.assertEqual(self.v.json("GET", "/api/collections/missing")[1]["collections"], [])

    def test_explicit_cleanup_rejects_stale_preview_and_unavailable_or_scanning_roots(self):
        app = self.v.server.app
        cid = self.create_collection([self.k1])["id"]
        app.store.add(cid, ["missing"])
        preview = self.v.json("GET", "/api/collections/missing")[1]
        app.store.add(cid, ["new-missing"])
        status, result = self.v.json("POST", "/api/collections/prune-missing", {"revision": preview["revision"]})
        self.assertEqual(status, 400)
        self.assertIn("preview", result["error"])
        self.assertIn("missing", app.store.get(cid)["items"])
        for progress, roots in (({"state": "scanning"}, []), ({"state": "ready"}, ["Main"])):
            with self.subTest(progress=progress, roots=roots), \
                    mock.patch.object(app.index, "progress", progress), mock.patch.object(app.index, "missing_roots", roots):
                self.assertEqual(self.v.json("GET", "/api/collections/missing")[0], 400)
                self.assertEqual(self.v.json("POST", "/api/collections/prune-missing",
                                             {"revision": preview["revision"]})[0], 400)

    def test_cleanup_backup_failure_keeps_references_and_reports_the_error(self):
        app = self.v.server.app
        cid = self.create_collection([self.k1])["id"]
        app.store.add(cid, ["missing"])
        preview = self.v.json("GET", "/api/collections/missing")[1]
        with mock.patch.object(collection_store.os, "makedirs", side_effect=OSError("backup unavailable")):
            status, result = self.v.json("POST", "/api/collections/prune-missing", {"revision": preview["revision"]})
        self.assertEqual(status, 200)
        self.assertEqual(result["removed"], 0)
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn("backup unavailable", result["errors"][0]["error"])
        self.assertIn("missing", app.store.get(cid)["items"])

    def test_rescan_indexes_external_collections_without_pruning_missing_members(self):
        app = self.v.server.app
        cid = self.create_collection([self.k1])["id"]
        photo = self.sidecar("p1")["id"]
        library.write_json(os.path.join(self.v.cfg.collections_dir, "External.json"),
                           {"id": "external", "name": "External", "items": [photo, "already-missing"]})
        self.assertEqual(app.store.affected([photo]), [cid])
        self.assertEqual(self.v.json("POST", "/api/rescan", {})[0], 200)
        poll(lambda: not app.scan_lock.locked(), 20)
        self.assertEqual(set(app.store.affected([photo])), {cid, "external"})
        self.assertEqual(app.store.get("external")["items"], [photo, "already-missing"])
        self.delete(self.k1)
        self.assertEqual(app.store.get("external")["items"], ["already-missing"])

    # ---- undoing a delete

    def delete(self, *keys):
        status, result = self.v.json("POST", "/api/delete", {"keys": list(keys)})
        self.assertEqual(status, 200, result)
        return result

    def undo(self):
        return self.v.json("POST", "/api/undo")

    def test_undo_brings_back_a_photo_and_its_metadata_file(self):
        self.v.json("PUT", "/api/item/%s/meta" % self.k1, {"set": {"title": "Beach"}})
        before = self.v.json("GET", "/api/item/" + self.k1)[1]
        deleted = self.delete(self.k1)
        self.assertEqual(deleted["undo"], {"label": "Deleted “p1.jpg”", "count": 1})
        self.assertEqual(self.v.json("GET", "/api/undo")[1], {"undo": deleted["undo"]})

        status, result = self.undo()

        self.assertEqual(status, 200)
        self.assertEqual((result["restored"], result["errors"], result["undo"]),
                         ({"photos": [self.k1], "collections": []}, [], None))
        self.assertEqual(sorted(os.listdir(self.v.roots["Main"])), ["p1.jpg", "p1.json", "p2.jpg", "p3.jpg"])
        self.assertEqual(self.v.keys(), [self.k1, self.k2, self.k3])  # in date order again
        self.assertEqual(self.v.json("GET", "/api/item/" + self.k1)[1], before)
        self.assertEqual(self.v.json("GET", "/api/undo")[1], {"undo": None})

    def test_undo_takes_back_the_latest_deletion_first(self):
        self.delete(self.k1)
        self.delete(self.k2, self.k3)
        self.assertEqual(self.v.json("GET", "/api/undo")[1]["undo"], {"label": "Deleted 2 photos", "count": 2})

        first = self.undo()[1]
        self.assertEqual(sorted(first["restored"]["photos"]), sorted([self.k2, self.k3]))
        self.assertEqual(first["undo"], {"label": "Deleted “p1.jpg”", "count": 1})
        self.assertEqual(self.v.keys(), [self.k2, self.k3])
        self.undo()

        self.assertEqual(self.v.keys(), [self.k1, self.k2, self.k3])
        self.assertEqual(self.undo()[0], 404)  # nothing left to undo

    def test_undo_looks_for_files_deleted_since_the_deletion_began(self):
        started = time.time()
        self.delete(self.k1)

        self.undo()

        (paths, since), = self.v.restore_calls
        self.assertEqual(paths, [self.v.path("p1.jpg")])
        self.assertTrue(started - 1 <= since <= time.time())

    def test_undo_reports_what_could_not_be_brought_back(self):
        self.delete(self.k1, self.k2)
        self.v.cannot_restore.add(self.v.path("p2.jpg"))

        status, result = self.undo()

        self.assertEqual(status, 200)
        self.assertEqual(result["restored"]["photos"], [self.k1])
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn("p2.jpg", result["errors"][0])
        self.assertIn("Recycle Bin", result["errors"][0])
        self.assertEqual(self.v.keys(), [self.k1, self.k3])
        self.assertIsNone(result["undo"])  # it is not offered again

    def test_a_photo_whose_metadata_file_could_not_be_moved_is_still_undone(self):
        self.v.json("PUT", "/api/item/%s/meta" % self.k1, {"set": {"title": "x"}})
        self.v.cannot_trash.add(self.v.path("p1.json"))

        result = self.delete(self.k1)

        self.assertEqual(result["deleted"], [self.k1])  # the photo itself is gone
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(self.v.keys(), [self.k2, self.k3])
        self.assertEqual(self.undo()[1]["restored"]["photos"], [self.k1])
        self.assertEqual(self.v.json("GET", "/api/item/" + self.k1)[1]["meta"]["title"], "x")

    def test_nothing_is_offered_for_undo_when_nothing_was_deleted(self):
        self.assertEqual(self.v.json("GET", "/api/undo")[1], {"undo": None})
        self.delete(NO_SUCH_KEY)

        self.assertEqual(self.v.json("GET", "/api/undo")[1], {"undo": None})
        self.assertEqual(self.undo()[0], 404)

    def test_undoing_the_deletion_of_a_collection_brings_it_back_with_its_thumbnail(self):
        cid = self.create_collection([self.k1, self.k2])["id"]
        deleted = self.v.json("DELETE", "/api/collections/" + cid)[1]
        self.assertEqual(deleted["undo"], {"label": "Deleted the collection “Trip”", "count": 1})
        self.assertEqual(self.thumb_files(), [])

        result = self.undo()[1]

        self.assertEqual(result["restored"], {"photos": [], "collections": [cid]})
        self.assertEqual([c["id"] for c in self.v.json("GET", "/api/collections")[1]["collections"]], [cid])
        self.assertEqual(self.v.keys(cid), [self.k1, self.k2])
        self.assertEqual(len(self.thumb_files()), 2)

    def test_a_collection_deleted_with_its_photos_is_undone_with_them(self):
        cid = self.create_collection([self.k1, self.k3])["id"]
        deleted = self.v.json("DELETE", "/api/collections/%s?photos=1" % cid)[1]
        self.assertEqual(deleted["undo"], {"label": "Deleted the collection “Trip” and 2 photos", "count": 1})

        result = self.undo()[1]

        self.assertEqual((sorted(result["restored"]["photos"]), result["restored"]["collections"], result["errors"]),
                         (sorted([self.k1, self.k3]), [cid], []))
        self.assertEqual(self.v.keys(), [self.k1, self.k2, self.k3])
        self.assertEqual(self.v.keys(cid), [self.k1, self.k3])
        self.assertEqual(len(self.v.restore_calls), 1)  # one trip to the Recycle Bin

    def test_collections_deleted_with_the_same_group_are_undone_together(self):
        first = self.create_collection([self.k1], "One")["id"]
        second = self.create_collection([self.k2], "Two")["id"]
        other = self.create_collection([self.k3], "Three")["id"]

        self.v.json("DELETE", "/api/collections/%s?photos=1&group=sel-1" % first)
        deleted = self.v.json("DELETE", "/api/collections/%s?photos=1&group=sel-1" % second)[1]
        self.v.json("DELETE", "/api/collections/%s?group=bad%%20group!" % other)  # not a usable group name
        self.assertEqual(self.v.json("GET", "/api/undo")[1]["undo"]["count"], 2)
        self.assertEqual(deleted["undo"]["count"], 1)
        self.undo()  # the third one

        result = self.undo()[1]

        self.assertEqual(sorted(result["restored"]["collections"]), sorted([first, second]))
        self.assertEqual(sorted(result["restored"]["photos"]), sorted([self.k1, self.k2]))
        self.assertEqual(result["undo"], None)
        self.assertEqual(len(self.v.json("GET", "/api/collections")[1]["collections"]), 3)

    def test_only_the_most_recent_deletions_are_kept_for_undo(self):
        with mock.patch.object(application, "UNDO_LIMIT", 2):
            for key in (self.k1, self.k2, self.k3):
                self.delete(key)

        self.assertEqual(self.v.json("GET", "/api/undo")[1]["undo"]["count"], 2)

    # ---- the order of the collections

    def test_collections_are_listed_by_when_their_earliest_photo_was_taken(self):
        beta = self.create_collection([self.k3], "Beta")["id"]  # 2013
        alpha = self.create_collection([self.k3], "Alpha")["id"]  # 2013 too, so by name
        zulu = self.create_collection([self.k3, self.k2], "Zulu")["id"]  # 2012, from its second photo
        aardvark = self.create_collection([self.k1], "Aardvark")["id"]
        self.delete(self.k1)  # nothing in Aardvark has a file now

        listed = self.v.json("GET", "/api/collections")[1]["collections"]

        self.assertEqual([c["id"] for c in listed], [zulu, alpha, beta, aardvark])
        self.assertEqual([c["first"] for c in listed],
                         ["2012-01-01T00:00:00", "2013-01-01T00:00:00", "2013-01-01T00:00:00", None])


    # ---- collection thumbnails

    def thumb_files(self):
        found = []
        for folder, _, names in os.walk(self.v.cfg.cache_path("cache", "collections")):
            found += [os.path.join(folder, n) for n in names]
        return sorted(found)

    def made_from(self):
        """What the one cached collection thumbnail says it was made from."""
        (meta,) = [f for f in self.thumb_files() if f.endswith(".json")]
        with open(meta, encoding="utf-8") as f:
            return json.load(f)

    def test_a_collection_thumbnail_is_made_when_the_collection_is_created_and_edited(self):
        self.assertEqual(self.thumb_files(), [])

        cid = self.create_collection([self.k1])["id"]
        first = self.made_from()["signature"]
        self.assertEqual(len(self.thumb_files()), 2)  # the picture and what it was made from
        self.v.json("POST", "/api/collections/%s/add" % cid, {"keys": [self.k2]})
        second = self.made_from()["signature"]
        self.v.json("POST", "/api/collections/%s/remove" % cid, {"keys": [self.k2]})

        self.assertNotEqual(first, second)
        self.assertEqual(self.made_from()["signature"], first)

    def test_a_collection_thumbnail_is_served_without_being_made_again(self):
        cid = self.create_collection([self.k1, self.k2, self.k3])["id"]

        with mock.patch.object(media.Media, "make_collection_thumb", autospec=True) as make:
            status, headers, body = self.v.request("GET", "/api/collections/%s/thumb" % cid)

        self.assertEqual((status, headers["Content-Type"]), (200, "image/jpeg"))
        self.assertEqual(headers["Cache-Control"], "no-cache")
        make.assert_not_called()
        with Image.open(io.BytesIO(body)) as im:
            self.assertEqual(im.size, media.COLLECTION_THUMB)

    def test_a_missing_collection_thumbnail_is_made_on_request(self):
        cid = self.create_collection([self.k1])["id"]
        shutil.rmtree(self.v.cfg.cache_path("cache", "collections"))

        status, headers, _ = self.v.request("GET", "/api/collections/%s/thumb" % cid)

        self.assertEqual((status, headers["Content-Type"]), (200, "image/jpeg"))
        self.assertEqual(len(self.thumb_files()), 2)

    def test_a_thumbnail_showing_a_deleted_photo_is_made_again(self):
        cid = self.create_collection([self.k1, self.k2])["id"]
        self.assertEqual(len(self.made_from()["chosen"]), 2)
        self.v.json("POST", "/api/delete", {"keys": [self.k1]})

        status, _, _ = self.v.request("GET", "/api/collections/%s/thumb" % cid)

        self.assertEqual(status, 200)
        self.assertEqual(len(self.made_from()["chosen"]), 1)

    def test_an_empty_collection_has_no_thumbnail(self):
        cid = self.create_collection([self.k1])["id"]
        self.v.json("POST", "/api/collections/%s/remove" % cid, {"keys": [self.k1]})

        self.assertEqual(self.v.request("GET", "/api/collections/%s/thumb" % cid)[0], 404)
        self.assertEqual(self.v.request("GET", "/api/collections/nosuchone/thumb")[0], 404)

    def test_deleting_a_collection_removes_its_thumbnail(self):
        cid = self.create_collection([self.k1])["id"]
        self.assertTrue(self.thumb_files())

        self.v.json("DELETE", "/api/collections/" + cid)

        self.assertEqual(self.thumb_files(), [])


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.v = v = Viewer()
        self.addCleanup(v.close)
        v.jpeg("photos/photo.jpg", "2013:12:28 12:34:56")
        os.makedirs(os.path.dirname(v.path("videos/clip.mp4")))
        with open(v.path("videos/clip.mp4"), "wb") as f:
            f.write(b"video bytes copied without transcoding")
        self.sources, ids = [], []
        for rel in ("photos/photo.jpg", "videos/clip.mp4"):
            path = v.path(rel)
            pid = photo_id.photo_id(photo_id.file_digest(path))
            sidecar = os.path.splitext(path)[0] + ".json"
            library.write_json(sidecar, {"id": pid, "file": os.path.basename(path),
                                        "date_taken": "2013-12-28T12:34:56", "date_source": "sidecar",
                                        "title": "Keep this title", "rotation": 90, "tags": ["trip"]})
            stamp = time.mktime((2013, 12, 28, 12, 34, 56, 0, 0, -1))
            for source in (path, sidecar):
                os.utime(source, (stamp, stamp))
                self.sources.append(source)
            ids.append(pid)
        self.store = collection_store.CollectionStore(v.cfg.collections_dir)
        self.store.create("Trip", ids, cid="trip")
        self.target = os.path.join(v.tmp.name, "exports", "Trip")
        v.start()

    def export(self, folder=None):
        return self.v.json("POST", "/api/collections/trip/export",
                           {"folder": self.target if folder is None else folder})

    def test_export_copies_original_media_and_sidecars_without_changing_sources(self):
        before = {p: (photo_id.file_digest(p), os.stat(p).st_mtime_ns) for p in self.sources}
        collection = self.store.get("trip")

        status, result = self.export()

        self.assertEqual(status, 200, result)
        self.assertEqual(result, {"folder": self.target, "items": 2, "copied": 4, "skipped": 0})
        self.assertEqual(set(os.listdir(self.target)), {os.path.basename(p) for p in self.sources})
        for source, (digest, stamp) in before.items():
            target = os.path.join(self.target, os.path.basename(source))
            self.assertEqual((photo_id.file_digest(target), os.stat(target).st_mtime_ns), (digest, stamp))
            self.assertEqual((photo_id.file_digest(source), os.stat(source).st_mtime_ns), (digest, stamp))
        self.assertEqual(self.store.get("trip"), collection)
        self.assertEqual(len(self.v.keys()), 2)

    def test_export_skips_identical_files_and_completes_an_incomplete_export(self):
        self.assertEqual(self.export()[0], 200)
        status, result = self.export()
        self.assertEqual((status, result["copied"], result["skipped"]), (200, 0, 4))

        os.remove(os.path.join(self.target, "clip.json"))
        status, result = self.export()
        self.assertEqual((status, result["copied"], result["skipped"]), (200, 1, 3))

    def test_conflicting_media_or_sidecars_stop_the_export_before_any_copy(self):
        os.makedirs(self.target)
        for name in ("PHOTO.JPG", "clip.json"):
            with self.subTest(name=name):
                target = os.path.join(self.target, name)
                with open(target, "wb") as f:
                    f.write(b"different existing content")
                digest = photo_id.file_digest(target)

                status, result = self.export()

                self.assertEqual(status, 400, result)
                self.assertIn("nothing was copied", result["error"])
                self.assertEqual(os.listdir(self.target), [name])
                self.assertEqual(photo_id.file_digest(target), digest)
                os.remove(target)

    def test_missing_members_and_sidecars_are_reported_without_output(self):
        self.store.add("trip", ["orphan"])
        status, result = self.export()
        self.assertEqual(status, 400, result)
        self.assertIn("missing media", result["error"])
        self.assertFalse(os.path.exists(self.target))

        self.store.remove("trip", ["orphan"])
        os.remove(self.v.path("videos/clip.json"))
        status, result = self.export()
        self.assertEqual(status, 400, result)
        self.assertIn("Metadata is missing", result["error"])
        self.assertFalse(os.path.exists(self.target))

    def test_destination_must_be_an_absolute_external_folder(self):
        for folder in ("", "relative", self.v.roots["Main"], self.v.path("exports"),
                       self.v.cfg.collections_dir, os.path.join(self.v.cfg.collections_dir, "export")):
            with self.subTest(folder=folder):
                status, result = self.export(folder)
                self.assertEqual(status, 400, result)
        self.assertFalse(os.path.exists(self.v.path("exports")))
        self.assertEqual(self.v.json("POST", "/api/collections/trip/export", {})[0], 400)
        self.assertEqual(self.v.json("POST", "/api/collections/absent/export",
                                     {"folder": self.target})[0], 404)
        self.assertEqual(self.v.json("POST", "/api/collections/trip/export",
                                     {"folder": self.target}, headers={})[0], 403)

    def test_different_source_files_with_the_same_name_are_not_overwritten(self):
        self.v.jpeg("other/photo.jpg", "2013:12:28 12:34:56", colour=(50, 60, 70))
        self.v.server.app.index.scan()
        item = self.v.server.app.index.get(self.v.key("other/photo.jpg"))
        pid = self.v.server.app.index.ensure_sidecar(item)["id"]
        self.store.add("trip", [pid])

        status, result = self.export()

        self.assertEqual(status, 400, result)
        self.assertIn("different files named", result["error"])
        self.assertFalse(os.path.exists(self.target))

    def test_copy_failure_removes_the_partial_file_and_reports_the_error(self):
        def fail(original, output):
            output.write(original.read(8))
            raise OSError("disk full")

        with mock.patch.object(application.shutil, "copyfileobj", side_effect=fail):
            status, result = self.export()

        self.assertEqual(status, 500, result)
        self.assertIn("Export stopped after copying 0 file(s)", result["error"])
        self.assertIn("disk full", result["error"])
        self.assertEqual(os.listdir(self.target), [])
        self.assertEqual(self.export()[0], 200)

    def test_a_file_created_after_preflight_is_not_overwritten_or_removed(self):
        copy = shutil.copyfileobj

        def race(original, output):
            copy(original, output)
            with open(os.path.join(self.target, "photo.json"), "xb") as f:
                f.write(b"another writer")

        with mock.patch.object(application.shutil, "copyfileobj", side_effect=race):
            status, result = self.export()

        self.assertEqual(status, 500, result)
        with open(os.path.join(self.target, "photo.json"), "rb") as f:
            self.assertEqual(f.read(), b"another writer")
        self.assertIn("Completed files were kept", result["error"])


class RotateTests(unittest.TestCase):
    def setUp(self):
        self.v = v = Viewer()
        self.addCleanup(v.close)
        write_wide(v.path("wide.jpg"), "2015:05:05 05:05:05")
        plain = v.path("plain.jpg")
        Image.new("RGB", (8, 8), (9, 9, 9)).save(plain, "JPEG")
        stamp = time.mktime((2011, 3, 4, 5, 6, 7, 0, 0, -1))
        os.utime(plain, (stamp, stamp))  # a photo with no date but this one
        Image.new("RGB", (64, 32), (10, 200, 30)).save(v.path("h.heic"), format="HEIF")
        with open(v.path("clip.mp4"), "wb") as f:
            f.write(b"\0" * 64)
        v.start()

    def key(self, name):
        return self.v.key(name)

    def row(self, name):
        return next(row for row in self.v.rows() if row[0] == self.key(name))

    def sidecar(self, name):
        return library.read_sidecar(self.v.path(name + ".json"))

    def size_of(self, path):
        status, _, body = self.v.request("GET", path)
        self.assertEqual(status, 200)
        with Image.open(io.BytesIO(body)) as im:
            return im.size

    def rotate(self, name):
        status, result = self.v.json("POST", "/api/item/%s/rotate" % self.key(name))
        self.assertEqual(status, 200, result)
        return result

    def test_rotating_a_jpeg_changes_its_orientation_and_how_it_is_shown(self):
        before = self.row("wide.jpg")
        self.assertEqual(self.size_of("/thumb/" + self.key("wide.jpg")), (40, 20))

        result = self.rotate("wide.jpg")

        self.assertEqual((result["in_file"], result["rotation"]), (True, 0))
        after = self.row("wide.jpg")
        self.assertEqual(after[:5], before[:5])  # the same photo, still dated as it was
        self.assertEqual(after[5], result["v"])
        self.assertNotEqual(after[5], before[5])
        self.assertEqual(self.size_of("/thumb/" + self.key("wide.jpg")), (20, 40))
        status, _, body = self.v.request("GET", "/media/" + self.key("wide.jpg"))
        with Image.open(io.BytesIO(body)) as im:
            self.assertEqual(im.getexif()[0x0112], 6)  # a JPEG is served as it is: only its orientation changed
        self.assertIsNone(self.sidecar("wide"))  # it has an EXIF date, so there is nothing to keep in a sidecar
        self.assertEqual([n for n in os.listdir(self.v.roots["Main"]) if n.endswith(".tmp")], [])

    def test_rotating_a_file_dated_by_its_modified_time_keeps_its_date(self):
        before = self.row("plain.jpg")

        self.rotate("plain.jpg")

        after = self.row("plain.jpg")
        expected = dt.datetime(2011, 3, 4, 5, 6, 7).astimezone(dt.timezone.utc).isoformat(timespec="seconds")
        self.assertEqual((before[1], before[4] & 1), (expected, 0))
        self.assertEqual((after[1], after[4] & 1), (before[1], 1))  # frozen in a sidecar before the file changed
        self.assertEqual(self.sidecar("plain")["date_taken"], expected)

    def test_a_heic_is_rotated_in_its_sidecar_and_four_turns_make_it_the_same_again(self):
        with open(self.v.path("h.heic"), "rb") as f:
            original = f.read()
        first = self.row("h.heic")
        sizes, versions = [self.size_of("/media/" + self.key("h.heic"))], []

        for _ in range(4):
            result = self.rotate("h.heic")
            self.assertFalse(result["in_file"])
            versions.append(result["v"])
            sizes.append(self.size_of("/media/" + self.key("h.heic")))

        self.assertEqual(sizes, [(64, 32), (32, 64), (64, 32), (32, 64), (64, 32)])
        self.assertEqual(versions[-1], first[5])
        self.assertEqual(len(set(versions)), 4)
        self.assertEqual(self.sidecar("h")["rotation"], 0)
        with open(self.v.path("h.heic"), "rb") as f:
            self.assertEqual(f.read(), original)  # the file itself was never touched

    def test_a_rotated_heic_thumbnail_is_turned(self):
        key = self.key("h.heic")
        before = self.size_of("/thumb/" + key)

        self.rotate("h.heic")

        self.assertEqual(self.size_of("/thumb/" + key), before[::-1])

    def test_rotating_needs_the_viewer_header(self):
        self.assertEqual(self.v.request("POST", "/api/item/%s/rotate" % self.key("wide.jpg"), headers={})[0], 403)

    def test_an_unknown_photo_is_a_404(self):
        self.assertEqual(self.v.json("POST", "/api/item/%s/rotate" % NO_SUCH_KEY)[0], 404)


def write_clip(path, codec, seconds=6, key_every=None):
    """A video with sound, dated as a phone dates it, with a key frame every `key_every` seconds (by default
    only at the start). No B-frames, so copy boundaries do not depend on encoder reordering."""
    extra = ["-x265-params", "log-level=error:scenecut=0"] if codec == "libx265" else ["-sc_threshold", "0"]
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=%d:size=64x64:rate=10" % seconds,
                    "-f", "lavfi", "-i", "sine=duration=%d" % seconds, "-c:v", codec, *extra, "-pix_fmt", "yuv420p",
                    "-g", str((key_every or seconds + 1) * 10), "-bf", "0", "-c:a", "aac",
                    "-metadata", "creation_time=2020-05-06T07:08:09Z", path],
                   check=True, capture_output=True)


@unittest.skipUnless(FFMPEG and FFPROBE, "needs ffmpeg and ffprobe")
class VideoRotateTests(unittest.TestCase):
    def setUp(self):
        self.v = Viewer()
        self.addCleanup(self.v.close)
        from test_rotate import picture
        self.picture = picture(80, 48)
        self.picture.save(os.path.join(self.v.tmp.name, "frame.png"))

    def clip(self, name):
        codecs = (["-c:v", "mjpeg", "-q:v", "2", "-pix_fmt", "yuvj420p", "-c:a", "pcm_s16le"] if name.endswith(".avi")
                  else ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"])
        subprocess.run([
            FFMPEG, "-v", "error", "-y", "-loop", "1", "-i", os.path.join(self.v.tmp.name, "frame.png"),
            "-f", "lavfi", "-i", "sine=duration=2", "-t", "2", "-map", "0:v", "-map", "1:a", "-map", "1:a",
            "-r", "5", *codecs, "-metadata", "creation_time=2020-05-06T07:08:09Z",
            "-metadata", "com.apple.quicktime.creationdate=2020-05-06T07:08:09+1000",
            "-metadata", "com.apple.quicktime.location.ISO6709=-27.4700+153.0200/",
            "-metadata", "com.apple.quicktime.model=Test camera",
            *(["-movflags", "+use_metadata_tags"] if not name.endswith(".avi") else []), self.v.path(name)],
            check=True, capture_output=True)

    def frame(self, path):
        proc = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-frames:v", "1", "-c:v", "png",
                               "-f", "image2pipe", "-"], check=True, capture_output=True)
        with Image.open(io.BytesIO(proc.stdout)) as im:
            return im.convert("RGB")

    def packets(self, path):
        proc = subprocess.run([FFPROBE, "-v", "error", "-show_packets", "-show_data_hash", "sha256",
                               "-show_entries", "packet=stream_index,data_hash", "-of", "json", path],
                              check=True, capture_output=True, text=True)
        return [(p["stream_index"], p["data_hash"]) for p in json.loads(proc.stdout)["packets"]]

    def rotate(self, name):
        return self.v.json("POST", "/api/item/%s/rotate" % self.v.key(name))

    def test_native_video_turns_preserve_packets_metadata_and_identity(self):
        from test_rotate import same_picture
        for ext in ("mov", "mp4", "m4v"):
            self.clip("clip." + ext)
        self.v.start()
        for ext in ("mov", "mp4", "m4v"):
            name = "clip." + ext
            with self.subTest(ext=ext):
                item = self.v.server.app.item(self.v.key(name))
                data = dict(self.v.server.app.index.ensure_sidecar(item), notes="Keep me")
                library.write_json(item.sidecar, data)
                coll = self.v.server.app.store.create("Video " + ext, [item.id])
                original = self.frame(item.path)
                expected_packets = self.packets(item.path)
                found = video_convert.probe(item.path, FFPROBE)
                for n in range(1, 5):
                    version = item.version
                    status, result = self.rotate(name)
                    self.assertEqual(status, 200, result)
                    self.assertTrue(result["in_file"])
                    self.assertNotEqual(item.version, version)
                    expected = original.rotate(-90 * n, expand=True)
                    self.assertTrue(same_picture(self.frame(item.path), expected))
                    self.assertEqual(self.packets(item.path), expected_packets)
                    self.assertEqual(video_convert.reads_as(video_convert.probe(item.path, FFPROBE)),
                                     video_convert.reads_as(found))
                    self.assertEqual(library.read_sidecar(item.sidecar), data)
                    self.assertIn(item.key, self.v.keys(coll["id"]))
                    self.assertEqual(self.v.json("GET", "/api/prepare/" + item.key)[1]["state"], "ready")
                    status, _, body = self.v.request("GET", "/thumb/" + item.key)
                    self.assertEqual(status, 200)
                    with Image.open(io.BytesIO(body)) as thumb:
                        self.assertEqual(thumb.width > thumb.height, n % 2 == 0)
                self.assertEqual([p for p in os.listdir(self.v.roots["Main"]) if p.endswith(".tmp")], [])
                self.assertEqual(self.v.server.app.undo_state(), None)

    def test_avi_rotation_changes_only_the_sidecar_and_rotates_cached_playback(self):
        from test_rotate import same_picture
        self.clip("clip.avi")
        self.v.start()
        path, key = self.v.path("clip.avi"), self.v.key("clip.avi")
        digest = photo_id.file_digest(path)
        original = self.frame(path)
        status, result = self.rotate("clip.avi")
        self.assertEqual(status, 200, result)
        self.assertFalse(result["in_file"])
        self.assertEqual(result["rotation"], 90)
        self.assertEqual(photo_id.file_digest(path), digest)
        item = self.v.server.app.item(key)
        poll(lambda: self.v.json("GET", "/api/prepare/" + key)[1]["state"] == "ready", 20)
        state, converted = self.v.server.app.media.video_source(item)
        self.assertEqual(state, "ready")
        self.assertTrue(same_picture(self.frame(converted), original.transpose(Image.Transpose.ROTATE_270)))
        status, _, body = self.v.request("GET", "/thumb/" + key)
        self.assertEqual(status, 200)
        with Image.open(io.BytesIO(body)) as thumb:
            self.assertLess(thumb.width, thumb.height)
        identity = item.id
        status, trimmed = self.v.json("POST", "/api/item/%s/trim" % key, {"start": "0", "end": "0:01"})
        self.assertEqual(status, 200, trimmed)
        new = self.v.server.app.item(trimmed["key"])
        self.assertEqual((new.id, new.rotation), (identity, 90))
        poll(lambda: self.v.json("GET", "/api/prepare/" + new.key)[1]["state"] == "ready", 20)
        _, converted = self.v.server.app.media.video_source(new)
        self.assertTrue(same_picture(self.frame(converted), original.transpose(Image.Transpose.ROTATE_270)))

    def test_failed_rotation_keeps_the_original_and_reports_missing_tools(self):
        self.clip("clip.mov")
        self.v.start()
        item = self.v.server.app.item(self.v.key("clip.mov"))
        before = photo_id.file_digest(item.path)
        with mock.patch.object(self.v.server.app.media, "ffmpeg", None):
            status, result = self.rotate("clip.mov")
        self.assertEqual(status, 400, result)
        self.assertIn("ffmpeg and ffprobe", result["error"])
        self.assertFalse(os.path.exists(item.sidecar_target))
        with mock.patch.object(rotate, "_replace", side_effect=PermissionError("video still open")):
            status, result = self.rotate("clip.mov")
        self.assertEqual(status, 500, result)
        self.assertIn("video still open", result["error"])
        self.assertEqual(photo_id.file_digest(item.path), before)
        self.assertFalse(any(p.endswith(".tmp") for p in os.listdir(self.v.roots["Main"])))
        self.assertEqual(self.rotate("clip.mov")[0], 200)

    def test_failed_ffmpeg_or_stream_validation_never_replaces_the_original(self):
        self.clip("clip.mp4")
        self.v.start()
        path = self.v.path("clip.mp4")
        before = photo_id.file_digest(path)
        run = rotate.subprocess.run

        def fail_remux(args, **kwargs):
            if "-display_rotation:v:0" in args:
                return subprocess.CompletedProcess(args, 1, "", "Cannot preserve this track")
            return run(args, **kwargs)

        with mock.patch.object(rotate.subprocess, "run", side_effect=fail_remux):
            status, result = self.rotate("clip.mp4")
        self.assertEqual(status, 400, result)
        self.assertIn("Cannot preserve this track", result["error"])
        hashes = rotate._stream_hashes
        with mock.patch.object(rotate, "_stream_hashes",
                               side_effect=lambda file, ffmpeg: hashes(file, ffmpeg) + ("changed" if file != path else "")):
            status, result = self.rotate("clip.mp4")
        self.assertEqual(status, 400, result)
        self.assertIn("streams changed", result["error"])
        self.assertEqual(photo_id.file_digest(path), before)
        self.assertFalse(any(p.endswith(".tmp") for p in os.listdir(self.v.roots["Main"])))

    def test_online_rotation_preserves_original_bytes_and_composes_with_file_rotation(self):
        from test_rotate import same_picture
        self.clip("clip.mp4")
        self.v.start()
        item = self.v.server.app.item(self.v.key("clip.mp4"))
        digest = photo_id.file_digest(item.path)
        original = self.frame(item.path)
        with mock.patch.object(library, "is_local", return_value=False):
            status, result = self.rotate("clip.mp4")
        self.assertEqual(status, 400, result)
        self.assertIn("online-only", result["error"])
        self.assertFalse(os.path.exists(item.sidecar_target))
        self.v.server.app.index.ensure_sidecar(item)
        self.assertEqual(item.id, photo_id.photo_id(digest))
        with mock.patch.object(library, "is_local", return_value=False):
            status, result = self.rotate("clip.mp4")
        self.assertEqual(status, 200, result)
        self.assertFalse(result["in_file"])
        self.assertEqual(photo_id.file_digest(item.path), digest)
        self.assertEqual(item.rotation, 90)
        poll(lambda: self.v.json("GET", "/api/prepare/" + item.key)[1]["state"] == "ready", 20)
        _, output = self.v.server.app.media.video_source(item)
        self.assertTrue(same_picture(self.frame(output), original.rotate(-90, expand=True)))
        status, result = self.rotate("clip.mp4")
        self.assertEqual(status, 200, result)
        self.assertTrue(result["in_file"])
        self.assertEqual(item.id, photo_id.photo_id(digest))
        poll(lambda: self.v.json("GET", "/api/prepare/" + item.key)[1]["state"] == "ready", 20)
        _, output = self.v.server.app.media.video_source(item)
        self.assertTrue(same_picture(self.frame(output), original.rotate(-180, expand=True)))

    def test_mirrored_display_matrix_is_preserved_with_viewer_only_rotation(self):
        from test_rotate import same_picture
        self.clip("clip.mov")
        mirrored = os.path.join(self.v.tmp.name, "mirrored.mov")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-display_hflip", "-i", self.v.path("clip.mov"),
                        "-map", "0", "-c", "copy", mirrored], check=True, capture_output=True)
        os.replace(mirrored, self.v.path("clip.mov"))
        self.v.start()
        item = self.v.server.app.item(self.v.key("clip.mov"))
        before, original = photo_id.file_digest(item.path), self.frame(item.path)
        status, result = self.rotate("clip.mov")
        self.assertEqual(status, 200, result)
        self.assertFalse(result["in_file"])
        self.assertEqual(photo_id.file_digest(item.path), before)
        poll(lambda: self.v.json("GET", "/api/prepare/" + item.key)[1]["state"] == "ready", 20)
        _, output = self.v.server.app.media.video_source(item)
        self.assertTrue(same_picture(self.frame(output), original.rotate(-90, expand=True)))


class PanoramaTests(unittest.TestCase):
    def setUp(self):
        self.v = v = Viewer()
        self.addCleanup(v.close)
        self.names = ["2003/04/%d.jpg" % n for n in range(8)]
        for name, seconds in zip(self.names, (0, 11, 23, 33, 93, 153, 213, 274)):
            taken = dt.datetime(2003, 4, 23, 11, 29, 31) + dt.timedelta(seconds=seconds)
            v.jpeg(name, taken.strftime("%Y:%m:%d %H:%M:%S"))
        self.original_meta = [
            {"id": "first", "title": "Mountains", "tags": ["walk", "view"], "people": ["Alice"], "location": GPS,
             "date_taken": "2003-04-23T11:29:31", "date_source": "flickr", "source": "flickr"},
            {"id": "second", "description": "A wide view", "tags": "view, Tasmania", "people": ["Bob"],
             "date_taken": "2003-04-23T11:29:42", "source": "iphoto", "event": "Holiday"},
        ]
        for name, data in zip(self.names, self.original_meta):
            library.write_json(os.path.splitext(v.path(name))[0] + ".json", data)
        with open(v.path("clip.mp4"), "wb") as f:
            f.write(b"not a real video")
        v.cfg.temp_dir = os.path.join(v.tmp.name, "scratch with spaces")
        v.start()
        self.keys = [v.key(n) for n in self.names]
        self.workdirs, self.commands = set(), []
        self.fail = None
        self.omit = False
        self.crop_all = True
        for patch in (mock.patch.object(panorama, "tools", return_value={name: name for name in panorama.TOOLS}),
                      mock.patch.object(panorama.subprocess, "run", side_effect=self.hugin)):
            patch.start()
            self.addCleanup(patch.stop)

    def hugin(self, args, *, cwd, env, **kwargs):
        self.workdirs.add(cwd)
        self.assertEqual((env["TEMP"], env["TMP"]), (cwd, cwd))
        self.assertEqual(os.path.commonpath([cwd, self.v.cfg.temp_dir]), self.v.cfg.temp_dir)
        name = args[0]
        self.commands.append(name)
        count = len([p for p in os.listdir(cwd) if p.startswith("input") and p.endswith(".tif")])
        if self.fail == name:
            return subprocess.CompletedProcess(args, 2, "Found unconnected images!", "")
        if name == "nona":
            for n in range(count - int(self.omit)):
                Image.new("RGB", (20, 10)).save(os.path.join(cwd, "remap%04d.tif" % n))
        if name == "enblend":
            Image.new("RGB", (120, 30), (10, 20, 30)).save(args[args.index("-o") + 1])
        included = list(range(count if self.crop_all else count - 1))
        return subprocess.CompletedProcess(args, 0, "Output contains\n1 exposure layers:\n%s\n" % included, "")

    def create(self, keys=None, **extra):
        return self.v.json("POST", "/api/panorama", {"keys": self.keys[:4] if keys is None else keys, **extra})

    def test_panorama_preserves_originals_merges_metadata_and_joins_current_collection(self):
        v = self.v
        folder = os.path.dirname(v.path(self.names[0]))
        before = {name: photo_id.file_digest(os.path.join(folder, name)) for name in os.listdir(folder)}
        coll = v.server.app.store.create("Walk", ["first", "second"])
        status, result = self.create(list(reversed(self.keys[:4])), collection=coll["id"])
        self.assertEqual(status, 201, result)
        new = v.server.app.item(result["key"])
        data = library.read_sidecar(new.sidecar)
        self.assertEqual(new.date.isoformat(), "2003-04-23T11:29:31")
        self.assertEqual(os.path.basename(new.path), "20030423-112931.%s.jpg" % photo_id.photo_id(photo_id.file_digest(new.path)))
        self.assertEqual(data["id"], new.id)
        self.assertEqual((data["title"], data["description"], data["event"]), ("Mountains", "A wide view", "Holiday"))
        self.assertEqual(data["tags"], ["walk", "view", "Tasmania"])
        self.assertEqual(data["people"], ["Alice", "Bob"])
        self.assertEqual(data["location"], GPS)
        self.assertEqual(data["source"], "panorama")
        self.assertEqual([p["metadata"] for p in data["panorama_from"][:2]], self.original_meta)
        self.assertEqual(len(data["panorama_from"]), 4)
        self.assertEqual(library.probe_image(new.path)["taken"], new.date)
        self.assertEqual(set(v.keys()), {v.key("clip.mp4"), *self.keys, new.key})
        self.assertIn(new.key, v.keys(coll["id"]))
        for name, digest in before.items():
            self.assertEqual(photo_id.file_digest(os.path.join(folder, name)), digest)
        self.assertEqual(len(os.listdir(folder)), len(before) + 2)  # no sidecars created on the other originals
        self.assertTrue(all(not os.path.exists(p) for p in self.workdirs))
        v.server.app.index.scan()
        self.assertIn(new.key, v.keys())
        self.assertEqual(v.json("PUT", "/api/item/%s/meta" % new.key, {"set": {"panorama_from": []}})[0], 400)

    def test_long_total_span_is_allowed_and_sixty_second_boundary_is_inclusive(self):
        status, result = self.create(self.keys[:7])
        self.assertEqual(status, 201, result)  # total 213 seconds, largest adjacent gap exactly 60

    def test_panorama_uses_manual_capture_time_and_keeps_input_dates_only_in_provenance(self):
        originals = []
        for name, original, seconds in zip(self.names, self.original_meta, (0, 11)):
            chosen = dt.datetime(2017, 1, 15, 9, 28, 36,
                                 tzinfo=dt.timezone(dt.timedelta(hours=9))) + dt.timedelta(seconds=seconds)
            data = {**original, "date_taken": chosen.isoformat(), "date_source": "manual",
                    "date_timezone_source": "manual",
                    "original_date_taken": "2003-04-23T11:29:31",
                    "date_history": [{"date_taken": original["date_taken"]}],
                    "iphoto": {"date_taken": "2003-04-23T01:29:31+00:00"},
                    "iphoto_assets": [{"date_taken": "2003-04-23T01:29:31+00:00"}],
                    "iphoto_asset_uuids": ["input-uuid"],
                    "icloud": {"date_taken": "2003-04-23T01:29:31+00:00"}}
            library.write_json(os.path.splitext(self.v.path(name))[0] + ".json", data)
            originals.append(data)
        self.v.server.app.index.scan()
        before = {path: photo_id.file_digest(path) for name in self.names[:2]
                  for path in (self.v.path(name), os.path.splitext(self.v.path(name))[0] + ".json")}
        status, result = self.create(list(reversed(self.keys[:2])))
        self.assertEqual(status, 201, result)
        new = self.v.server.app.item(result["key"])
        data = library.read_sidecar(new.sidecar)
        self.assertEqual(new.date.isoformat(), "2017-01-15T09:28:36+09:00")
        self.assertTrue(os.path.basename(new.path).startswith("20170115-092836."))
        self.assertEqual(data["date_source"], "manual")
        self.assertEqual(data["date_timezone_source"], "manual")
        self.assertEqual([p["metadata"] for p in data["panorama_from"]], originals)
        for field in ("original_date_taken", "date_history", "iphoto", "iphoto_assets", "iphoto_asset_uuids", "icloud"):
            self.assertNotIn(field, data)
        with Image.open(new.path) as image:
            exif = image.getexif()
            self.assertEqual(exif[0x0132], "2017:01:15 09:28:36")
            self.assertEqual(exif.get_ifd(0x8769)[0x9010], "+09:00")
            self.assertEqual(exif.get_ifd(0x8769)[0x9011], "+09:00")
            self.assertEqual(library.fo.exif_capture(exif).isoformat(), data["date_taken"])
        for path, digest in before.items():
            self.assertEqual(photo_id.file_digest(path), digest)
        self.v.server.app.index.scan()
        self.assertEqual(self.v.server.app.item(new.key).date.isoformat(), data["date_taken"])

    def test_panorama_unknown_offset_does_not_inherit_a_later_inputs_timezone(self):
        second = {**self.original_meta[1], "date_timezone_source": "embedded",
                  "original_date_taken": "2003-04-23T11:29:42+09:00"}
        library.write_json(os.path.splitext(self.v.path(self.names[1]))[0] + ".json", second)
        self.v.server.app.index.scan()
        status, result = self.create(self.keys[:2])
        self.assertEqual(status, 201, result)
        new = self.v.server.app.item(result["key"])
        data = library.read_sidecar(new.sidecar)
        self.assertEqual(data["date_taken"], "2003-04-23T11:29:31")
        self.assertNotIn("date_timezone_source", data)
        self.assertNotIn("original_date_taken", data)
        with Image.open(new.path) as image:
            detail = image.getexif().get_ifd(0x8769)
            self.assertNotIn(0x9010, detail)
            self.assertNotIn(0x9011, detail)
        self.assertEqual(data["panorama_from"][1]["metadata"], second)

    def test_mismatched_panorama_date_or_offset_prevents_any_publication(self):
        real_stitch = panorama.stitch
        folder = os.path.dirname(self.v.path(self.names[0]))
        before = sorted(os.listdir(folder))
        keys = self.v.keys()

        for clock, offset in (("2003:04:23 11:29:32", None), ("2003:04:23 11:29:31", "+09:00")):
            with self.subTest(clock=clock, offset=offset):
                def mismatched(items, work):
                    output = real_stitch(items, work)
                    write_jpeg(output, clock, offset=offset)
                    return output

                with mock.patch.object(panorama, "stitch", side_effect=mismatched):
                    status, result = self.create(self.keys[:2])
                self.assertEqual(status, 400, result)
                self.assertIn("does not match", result["error"])
                self.assertEqual(sorted(os.listdir(folder)), before)
                self.assertEqual(self.v.keys(), keys)
                self.assertTrue(all(not os.path.exists(path) for path in self.workdirs))

    def test_unusable_scratch_location_is_reported_without_publishing(self):
        with open(self.v.cfg.temp_dir, "w") as f:
            f.write("not a directory")
        before = self.v.keys()
        status, result = self.create()
        self.assertEqual(status, 500, result)
        self.assertIn(os.path.basename(self.v.cfg.temp_dir), result["error"])
        self.assertEqual(self.v.keys(), before)
        self.assertEqual(self.commands, [])
        os.remove(self.v.cfg.temp_dir)
        self.assertEqual(self.create()[0], 201)

    def test_example_photo_selections_are_allowed(self):
        for day, times in (("2003:04:25", ("14:54:15", "14:54:32", "14:54:40")),
                           ("2003:05:05", ("10:52:46", "10:52:59", "10:53:15")),
                           ("2003:05:16", ("10:23:07", "10:23:42")),
                           ("2004:09:06", ("14:13:11", "14:12:25"))):
            with self.subTest(day=day):
                names = ["%s-%s.jpg" % (day.replace(":", ""), time.replace(":", "")) for time in times]
                for name, time in zip(names, times):
                    self.v.jpeg(name, "%s %s" % (day, time))
                self.v.server.app.index.scan()
                status, result = self.create([self.v.key(name) for name in names])
                self.assertEqual(status, 201, result)

    def test_bad_selections_fail_before_running_hugin(self):
        for keys, status in (([], 400), (self.keys[:1], 400), ([self.keys[0]] * 2, 400),
                             (self.keys[6:], 400), ([self.keys[0], self.v.key("clip.mp4")], 400),
                             ([self.keys[0], NO_SUCH_KEY], 404), ("not a list", 400)):
            with self.subTest(keys=keys):
                self.assertEqual(self.create(keys)[0], status)
        self.assertEqual(self.create(collection="missing")[0], 404)
        self.assertEqual(self.commands, [])

    def test_failed_disconnected_or_partial_stitches_publish_nothing(self):
        before = self.v.keys()
        folder = os.path.dirname(self.v.path(self.names[0]))
        files = sorted(os.listdir(folder))
        for failure, omit, crop_all in (("cpfind", False, True), ("checkpto", False, True),
                                       (None, False, False), (None, True, True), ("enblend", False, True)):
            with self.subTest(failure=failure, omit=omit, crop_all=crop_all):
                self.fail, self.omit, self.crop_all = failure, omit, crop_all
                status, result = self.create()
                self.assertEqual(status, 400, result)
                self.assertEqual(self.v.keys(), before)
                self.assertEqual(sorted(os.listdir(folder)), files)
                self.assertTrue(all(not os.path.exists(p) for p in self.workdirs))

    def test_collision_and_collection_failure_do_not_damage_the_index_or_publish_partial_files(self):
        status, result = self.create()
        self.assertEqual(status, 201, result)
        new = self.v.server.app.item(result["key"])
        before = self.v.keys()
        digest = photo_id.file_digest(new.path)
        self.assertEqual(self.create()[0], 400)
        self.assertEqual(self.v.keys(), before)
        self.assertEqual(photo_id.file_digest(new.path), digest)
        coll = self.v.server.app.store.create("Walk", ["first"])
        with mock.patch.object(self.v.server.app.store, "add", side_effect=collection_store.CollectionError("disk full")):
            status, result = self.create(self.keys[1:4], collection=coll["id"])
        self.assertEqual(status, 400, result)
        self.assertEqual(self.v.keys(), before)
        self.assertEqual(len([n for n in os.listdir(os.path.dirname(new.path)) if n.startswith("20030423-")]), 2)

    def test_missing_hugin_and_changed_sources_are_reported_without_output(self):
        with mock.patch.object(panorama, "tools", side_effect=panorama.PanoramaError("Hugin not found")):
            self.assertIn("Hugin not found", self.create()[1]["error"])
        with mock.patch.object(panorama.subprocess, "run", side_effect=subprocess.TimeoutExpired("pto_gen", 600)):
            self.assertIn("timed out", self.create()[1]["error"])
        before = self.v.keys()
        real_stitch = panorama.stitch
        def change_source(items, work):
            result = real_stitch(items, work)
            library.write_json(os.path.splitext(items[0].path)[0] + ".json", {"title": "Changed during stitching"})
            return result
        with mock.patch.object(panorama, "stitch", side_effect=change_source):
            status, result = self.create()
        self.assertEqual(status, 400, result)
        self.assertIn("changed while stitching", result["error"])
        self.assertEqual(self.v.keys(), before)

    def test_rescan_during_stitch_accepts_unchanged_sources(self):
        stitch = panorama.stitch

        def stitch_and_rescan(items, work):
            output = stitch(items, work)
            self.v.server.app.index.scan()
            return output

        with mock.patch.object(panorama, "stitch", side_effect=stitch_and_rescan):
            status, result = self.create()

        self.assertEqual(status, 201, result)
        self.assertIn(result["key"], self.v.keys())

    def test_scratch_inputs_use_the_primary_mpo_photo_not_its_thumbnail(self):
        item = self.v.server.app.item(self.keys[0])
        exif = Image.Exif()
        exif[0x0112] = 6
        exif[0x8769] = {0x920A: 12.28125}
        image = Image.new("RGB", (32, 16), "black")
        image.paste("white", (0, 0, 16, 16))
        image.save(item.path, "MPO", save_all=True, append_images=[Image.new("RGB", (8, 4), "red")], exif=exif)
        before = photo_id.file_digest(item.path)
        path = os.path.join(self.v.tmp.name, "prepared.tif")

        panorama.prepare(item, path)

        with Image.open(path) as prepared:
            self.assertEqual(prepared.size, (16, 32))
            self.assertEqual(prepared.getpixel((0, 0)), (255, 255, 255))
            self.assertEqual(prepared.getpixel((15, 31)), (0, 0, 0))
            self.assertEqual(prepared.getexif().get(0x0112), 1)
            self.assertEqual(prepared.getexif().get_ifd(0x8769)[0x920A], 12.28125)
        self.assertEqual(photo_id.file_digest(item.path), before)

    def test_scratch_inputs_still_reject_animated_gif_and_png(self):
        item = self.v.server.app.item(self.keys[0])
        path = os.path.join(self.v.tmp.name, "prepared.tif")
        for format in ("GIF", "PNG"):
            with self.subTest(format=format):
                Image.new("RGB", (32, 16), "black").save(
                    item.path, format, save_all=True, append_images=[Image.new("RGB", (32, 16), "white")],
                    duration=100, loop=0)
                before = photo_id.file_digest(item.path)

                with self.assertRaisesRegex(panorama.PanoramaError, "Animated images cannot be stitched"):
                    panorama.prepare(item, path)

                self.assertFalse(os.path.exists(path))
                self.assertEqual(photo_id.file_digest(item.path), before)

    def test_scratch_inputs_apply_exif_and_sidecar_rotation_without_losing_lens_metadata(self):
        item = self.v.server.app.item(self.keys[0])
        exif = Image.Exif()
        exif[0x0112] = 6
        exif[0x010F] = "Canon"
        exif[0x0110] = "PowerShot S45"
        exif[0x8769] = {0x920A: 12.28125, 0x9003: "2003:04:23 11:29:31"}
        im = Image.new("RGB", (32, 16), "black")
        im.paste("white", (0, 0, 16, 16))
        im.save(item.path, "JPEG", exif=exif)
        before = photo_id.file_digest(item.path)
        item.rotation = 90
        path = os.path.join(self.v.tmp.name, "prepared.tif")
        panorama.prepare(item, path)
        with Image.open(path) as prepared:
            self.assertEqual(prepared.size, (32, 16))
            self.assertEqual(prepared.getpixel((0, 0)), (0, 0, 0))
            self.assertEqual(prepared.getpixel((31, 15)), (255, 255, 255))
            self.assertEqual(prepared.getexif().get(0x0112), 1)
            self.assertEqual(prepared.getexif().get_ifd(0x8769)[0x920A], 12.28125)
        self.assertEqual(photo_id.file_digest(item.path), before)


class TrimTimeTests(unittest.TestCase):
    def test_times_are_seconds_or_minutes_and_seconds(self):
        cases = {"75": 75, "1:15": 75, "0:01": 1, " 12 ": 12, "10:00": 600, "": None, None: None, 7: 7}

        self.assertEqual({typed: trim.parse_time(typed) for typed in cases}, cases)
        for bad in ("1:60", "abc", "1:2:3", "-1", "1.5", ":30", "1:"):
            with self.assertRaises(trim.TrimError, msg=bad):
                trim.parse_time(bad)


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg and ffprobe not on PATH")
class TrimTests(unittest.TestCase):
    """hevc.mov has a key frame every 2 seconds, so it is copied; clip.mov has one only at the start, so it is
    copied only when trimmed from the first 2 seconds and is otherwise encoded again as an .mp4."""

    def setUp(self):
        self.v = v = Viewer()
        self.addCleanup(v.close)
        write_clip(v.path("clip.mov"), "libx264")
        write_clip(v.path("hevc.mov"), "libx265", key_every=2)
        v.jpeg("photo.jpg", "2015:05:05 05:05:05")
        v.start()

    def files(self):
        return sorted(os.listdir(self.v.roots["Main"]))

    def sidecar(self, name):
        return library.read_sidecar(self.v.path(name))

    def probe(self, name):
        return video_convert.probe(self.v.path(name), FFPROBE)

    def trim(self, name, start, end, status=200):
        code, result = self.v.json("POST", "/api/item/%s/trim" % self.v.key(name), {"start": start, "end": end})
        self.assertEqual(code, status, result)
        return result

    def undo(self):
        status, result = self.v.json("POST", "/api/undo")
        self.assertEqual((status, result["errors"]), (200, []), result)
        return result

    def rescan(self):
        self.assertEqual(self.v.json("POST", "/api/rescan")[0], 200)
        poll(lambda: self.v.json("GET", "/api/status")[1]["state"] == "ready", 20)

    def test_a_video_is_copied_from_the_key_frame_before_the_start_and_keeps_its_name(self):
        v = self.v
        key = v.key("hevc.mov")
        digest = photo_id.file_digest(v.path("hevc.mov"))
        url = lambda: v.json("GET", "/api/prepare/%s?hevc=1" % key)[1]["url"]  # noqa: E731
        first_url = url()
        date = next(row[1] for row in v.rows() if row[0] == key)

        result = self.trim("hevc.mov", "3", "0:05")

        self.assertEqual((result["old"], result["key"], result["start"], result["end"], result["copied"]),
                         (key, key, 2, 5, True))
        self.assertEqual(result["undo"], {"label": "Trimmed “hevc.mov”", "count": 1})
        self.assertEqual(self.files(), ["clip.mov", "hevc.json", "hevc.mov", "photo.jpg"])
        self.assertEqual(v.trashed, [v.path("hevc.mov")])
        sidecar = self.sidecar("hevc.json")
        self.assertEqual((sidecar["file"], sidecar["trimmed_from"]),
                         ("hevc.mov", {"file": "hevc.mov", "sha256": digest, "start": 2, "end": 5}))
        got = self.probe("hevc.mov")
        self.assertEqual((got["vcodec"], got["acodec"]), ("hevc", "aac"))
        self.assertAlmostEqual(got["duration"], 3, delta=0.4)  # a copy may run a few frames past the end
        self.assertEqual(result["row"][:2], [key, date])
        self.assertNotEqual(url(), first_url)  # a new version, so browsers do not show the old one

    def test_a_video_without_a_key_frame_close_before_the_start_is_encoded_again_as_an_mp4(self):
        v = self.v
        digest = photo_id.file_digest(v.path("clip.mov"))
        status, trip = v.json("POST", "/api/collections", {"name": "Trip", "keys": [v.key("clip.mov")]})
        self.assertEqual(status, 201, trip)
        before = self.sidecar("clip.json")
        date = next(row[1] for row in v.rows() if row[0] == v.key("clip.mov"))

        result = self.trim("clip.mov", "3", "0:05")

        self.assertEqual((result["old"], result["key"], result["start"], result["end"], result["copied"]),
                         (v.key("clip.mov"), v.key("clip.mp4"), 3, 5, False))
        self.assertEqual(result["undo"], {"label": "Trimmed “clip.mov”", "count": 1})
        self.assertEqual(self.files(), ["clip.json", "clip.mp4", "hevc.mov", "photo.jpg"])
        self.assertEqual(v.trashed, [v.path("clip.mov")])
        self.assertEqual(self.sidecar("clip.json"), dict(before, file="clip.mp4", trimmed_from={
            "file": "clip.mov", "sha256": digest, "start": 3, "end": 5}))
        got = self.probe("clip.mp4")
        self.assertEqual((got["vcodec"], got["acodec"]), ("h264", "aac"))
        self.assertAlmostEqual(got["duration"], 2, delta=0.15)
        self.assertEqual(result["row"][:2], [v.key("clip.mp4"), date])
        self.assertEqual(sorted(v.keys()), sorted([v.key("clip.mp4"), v.key("hevc.mov"), v.key("photo.jpg")]))
        self.assertEqual(v.keys(trip["id"]), [v.key("clip.mp4")])
        self.assertEqual(v.request("GET", "/thumb/" + v.key("clip.mp4"))[0], 200)
        fresh = library.Index(v.cfg)
        fresh.scan()
        item = fresh.get(v.key("clip.mp4"))
        self.assertEqual((item.id, item.sidecar, item.date.isoformat(timespec="seconds")),
                         (before["id"], v.path("clip.json"), date))

    def test_undo_brings_back_the_original_and_its_sidecar(self):
        v = self.v
        with open(v.path("clip.mov"), "rb") as f:
            original = f.read()
        self.assertFalse(self.trim("clip.mov", "2", "")["copied"])  # a copy from its only key frame keeps it all

        result = self.undo()

        self.assertEqual((result["label"], result["undo"], result["restored"]["photos"]),
                         ("Trimmed “clip.mov”", None, [v.key("clip.mov")]))
        self.assertEqual(self.files(), ["clip.json", "clip.mov", "hevc.mov", "photo.jpg"])
        with open(v.path("clip.mov"), "rb") as f:
            self.assertEqual(f.read(), original)
        sidecar = self.sidecar("clip.json")
        self.assertEqual(sidecar["file"], "clip.mov")
        self.assertNotIn("trimmed_from", sidecar)
        self.assertIn(v.key("clip.mov"), v.keys())
        self.assertNotIn(v.key("clip.mp4"), v.keys())

    def test_sidecar_write_failure_restores_original_and_does_not_offer_undo(self):
        v = self.v
        item = v.server.app.item(v.key("clip.mov"))
        original_meta = dict(v.server.app.index.ensure_sidecar(item))
        digest = photo_id.file_digest(item.path)

        with mock.patch.object(library, "write_json", side_effect=OSError("sidecar write failed")):
            result = self.trim("clip.mov", "3", "5", status=500)

        self.assertIn("sidecar write failed", result["error"])
        self.assertEqual(photo_id.file_digest(v.path("clip.mov")), digest)
        self.assertFalse(os.path.exists(v.path("clip.mp4")))
        self.assertEqual(self.sidecar("clip.json"), original_meta)
        self.assertEqual(v.server.app.item(v.key("clip.mov")).path, v.path("clip.mov"))
        self.assertIsNone(v.server.app.undo_state())
        self.assertFalse(any(name.endswith((".tmp", ".trim-recovery")) for name in self.files()))

    def test_rescan_during_cut_does_not_invalidate_an_unchanged_video(self):
        v = self.v
        cut = trim.cut

        def cut_and_rescan(*args, **kwargs):
            result = cut(*args, **kwargs)
            v.server.app.index.scan()
            return result

        with mock.patch.object(trim, "cut", side_effect=cut_and_rescan):
            result = self.trim("clip.mov", "3", "5")

        self.assertEqual(result["key"], v.key("clip.mp4"))
        self.assertIn(result["key"], v.keys())

    def test_video_changed_during_cut_is_not_replaced(self):
        v = self.v
        path = v.path("clip.mov")
        with open(path, "rb") as f:
            original = f.read()
        cut = trim.cut

        def cut_and_change(*args, **kwargs):
            result = cut(*args, **kwargs)
            with open(path, "ab") as f:
                f.write(b"external edit")
            return result

        with mock.patch.object(trim, "cut", side_effect=cut_and_change):
            result = self.trim("clip.mov", "3", "5", status=400)

        self.assertIn("changed while trimming", result["error"])
        with open(path, "rb") as f:
            self.assertEqual(f.read(), original + b"external edit")
        self.assertFalse(os.path.exists(v.path("clip.mp4")))
        self.assertIsNone(v.server.app.undo_state())

    def test_failed_trim_recovery_preserves_the_trimmed_copy_and_reports_its_path(self):
        v = self.v
        v.server.app.index.ensure_sidecar(v.server.app.item(v.key("clip.mov")))
        with mock.patch.object(library, "write_json", side_effect=OSError("sidecar write failed")), \
             mock.patch.object(recycle, "restore", side_effect=lambda paths, since: {p: "restore failed" for p in paths}):
            result = self.trim("clip.mov", "3", "5", status=500)

        self.assertIn("restore failed", result["error"])
        self.assertIn(v.path("clip.mp4"), result["error"])
        self.assertFalse(os.path.exists(v.path("clip.mov")))
        self.assertTrue(os.path.exists(v.path("clip.mp4")))
        self.assertIsNone(v.server.app.undo_state())

    def test_failed_publication_and_restore_keep_the_prepared_video(self):
        v = self.v
        v.server.app.index.ensure_sidecar(v.server.app.item(v.key("clip.mov")))
        replace = os.replace

        def fail_publication(src, dst):
            if dst == v.path("clip.mp4"):
                raise OSError("publication failed")
            return replace(src, dst)

        with mock.patch.object(application.os, "replace", side_effect=fail_publication), \
             mock.patch.object(recycle, "restore", side_effect=lambda paths, since: {p: "restore failed" for p in paths}):
            result = self.trim("clip.mov", "3", "5", status=500)

        prepared = [name for name in self.files() if name.endswith(".tmp")]
        self.assertEqual(len(prepared), 1)
        self.assertIn(v.path(prepared[0]), result["error"])
        self.assertIn("restore failed", result["error"])
        self.assertGreater(os.path.getsize(v.path(prepared[0])), 0)

    def test_failure_after_sidecar_publication_restores_video_metadata_and_index(self):
        v = self.v
        item = v.server.app.item(v.key("hevc.mov"))
        original_meta = dict(v.server.app.index.ensure_sidecar(item))
        digest = photo_id.file_digest(item.path)
        replace = v.server.app.index.replace
        calls = 0

        def fail_after_replacement(old, new, data):
            nonlocal calls
            calls += 1
            replace(old, new, data)
            if calls == 1:
                raise OSError("index update failed")

        with mock.patch.object(v.server.app.index, "replace", side_effect=fail_after_replacement):
            result = self.trim("hevc.mov", "3", "5", status=500)

        self.assertIn("index update failed", result["error"])
        self.assertEqual(photo_id.file_digest(v.path("hevc.mov")), digest)
        self.assertEqual(self.sidecar("hevc.json"), original_meta)
        self.assertEqual(v.server.app.item(item.key).path, item.path)
        self.assertIsNone(v.server.app.undo_state())
        self.assertFalse(any(name.endswith((".tmp", ".trim-recovery")) for name in self.files()))

    def test_trimming_again_counts_from_the_original_and_undo_takes_back_one_trim_at_a_time(self):
        v = self.v
        digest = photo_id.file_digest(v.path("hevc.mov"))
        first = self.trim("hevc.mov", "3", "5")
        url = lambda: v.json("GET", "/api/prepare/%s?hevc=1" % first["key"])[1]["url"]  # noqa: E731
        first_url = url()

        second = self.trim("hevc.mov", "2", "3")

        self.assertEqual((second["key"], second["start"], second["copied"]), (first["key"], 2, True))
        self.assertNotEqual(second["row"][5], first["row"][5])
        self.assertNotEqual(url(), first_url)
        self.assertEqual(second["undo"], {"label": "Trimmed “hevc.mov”", "count": 2})
        self.assertAlmostEqual(self.probe("hevc.mov")["duration"], 1, delta=0.4)
        self.assertEqual(self.sidecar("hevc.json")["trimmed_from"],
                         {"file": "hevc.mov", "sha256": digest, "start": 4, "end": 5})

        self.undo()

        self.assertAlmostEqual(self.probe("hevc.mov")["duration"], 3, delta=0.4)
        self.assertEqual(self.sidecar("hevc.json")["trimmed_from"],
                         {"file": "hevc.mov", "sha256": digest, "start": 2, "end": 5})

        self.undo()

        self.assertEqual(self.files(), ["clip.mov", "hevc.json", "hevc.mov", "photo.jpg"])
        self.assertNotIn("trimmed_from", self.sidecar("hevc.json"))
        self.assertEqual(photo_id.file_digest(v.path("hevc.mov")), digest)
        self.assertIn(v.key("hevc.mov"), v.keys())

    def test_a_copy_that_fails_its_check_is_encoded_again_unless_that_would_replace_a_file(self):
        v = self.v
        with open(v.path("hevc.mp4"), "wb") as f:
            f.write(b"another video")
        log = io.StringIO()

        with mock.patch.object(trim, "copy_problems", return_value=["broken"]), mock.patch("sys.stderr", log):
            error = self.trim("hevc.mov", "3", "5", status=400)["error"]
            self.assertIn("broken", error)
            self.assertIn("hevc.mp4 already exists", error)
            with open(v.path("hevc.mp4"), "rb") as f:
                self.assertEqual(f.read(), b"another video")
            self.assertEqual((v.trashed, [f for f in self.files() if f.endswith(".tmp")]), ([], []))
            os.remove(v.path("hevc.mp4"))

            result = self.trim("hevc.mov", "3", "5")

        self.assertEqual((result["key"], result["start"], result["copied"]), (v.key("hevc.mp4"), 3, False))
        self.assertAlmostEqual(self.probe("hevc.mp4")["duration"], 2, delta=0.15)
        self.assertIn("broken", log.getvalue())

    def test_a_video_sharing_its_name_with_a_photo_keeps_a_sidecar_named_after_it(self):
        v = self.v
        v.jpeg("clip.jpg", "2020:05:06 07:08:09")
        self.rescan()

        self.trim("clip.mov", "3", "4")

        self.assertEqual(self.files(), ["clip.jpg", "clip.mp4", "clip.mp4.json", "hevc.mov", "photo.jpg"])
        self.assertEqual(self.sidecar("clip.mp4.json")["file"], "clip.mp4")

        self.undo()

        self.assertEqual(self.files(), ["clip.jpg", "clip.mov", "clip.mov.json", "hevc.mov", "photo.jpg"])
        self.assertEqual(self.sidecar("clip.mov.json")["file"], "clip.mov")

    def test_what_cannot_be_trimmed_is_refused_and_nothing_changes(self):
        v = self.v
        for name, start, end, message in (("photo.jpg", "0", "1", "only videos"),
                                          ("clip.mov", "3", "2", "after the start"),
                                          ("clip.mov", "3", "3", "after the start"),
                                          ("clip.mov", "0", "", "nothing to trim"),
                                          ("clip.mov", "", "0:10", "nothing to trim"),
                                          ("clip.mov", "0:07", "", "past the end"),
                                          ("clip.mov", "1:75", "", "not a time"),
                                          ("clip.mov", "1.5", "", "not a time")):
            self.assertIn(message, self.trim(name, start, end, status=400)["error"], (name, start, end))

        self.assertEqual(self.files(), ["clip.mov", "hevc.mov", "photo.jpg"])
        self.assertEqual(v.trashed, [])
        self.assertIsNone(v.json("GET", "/api/undo")[1]["undo"])

    def test_a_trim_never_replaces_another_file(self):
        with open(self.v.path("clip.mp4"), "wb") as f:
            f.write(b"another video")

        self.assertIn("clip.mp4 already exists", self.trim("clip.mov", "3", "4", status=400)["error"])

        with open(self.v.path("clip.mp4"), "rb") as f:
            self.assertEqual(f.read(), b"another video")
        self.assertEqual(self.v.trashed, [])

    def test_trimming_needs_the_viewer_header(self):
        status = self.v.request("POST", "/api/item/%s/trim" % self.v.key("clip.mov"), {"start": "1"}, headers={})[0]

        self.assertEqual(status, 403)


class ServerLifecycleTests(unittest.TestCase):
    def test_browser_disconnects_before_or_between_requests_are_quiet(self):
        for after_request in (False, True):
            for error in (ConnectionResetError, ConnectionAbortedError):
                with self.subTest(after_request=after_request, error=error):
                    handler = server.Handler.__new__(server.Handler)
                    lines = [b"GET / HTTP/1.1\r\n", b"Host: localhost\r\n", b"\r\n"] if after_request else []
                    handler.rfile = mock.Mock()
                    handler.rfile.readline.side_effect = [*lines, error("browser disconnected")]
                    handler.wfile = mock.Mock()
                    handler.do_GET = mock.Mock()

                    handler.handle()

                    self.assertTrue(handler.close_connection)
                    self.assertEqual(handler.do_GET.call_count, int(after_request))

    def test_broken_pipe_while_responding_is_quiet(self):
        handler = server.Handler.__new__(server.Handler)
        handler.rfile = io.BytesIO(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
        handler.wfile = mock.Mock()
        handler.do_GET = mock.Mock(side_effect=BrokenPipeError("browser disconnected"))

        handler.handle()

        self.assertTrue(handler.close_connection)
        handler.do_GET.assert_called_once_with()

    def test_unrelated_request_errors_are_not_suppressed(self):
        for error in (OSError(errno.EIO, "disk error"), RuntimeError("unexpected failure")):
            with self.subTest(error=error):
                handler = server.Handler.__new__(server.Handler)
                handler.rfile = mock.Mock()
                handler.rfile.readline.side_effect = error

                with self.assertRaises(type(error)):
                    handler.handle()

    def test_closing_server_closes_media_worker_pool(self):
        v = Viewer()
        self.addCleanup(v.close)
        httpd = server.make_server(v.cfg, port=0, scan=False)
        with mock.patch.object(httpd.app.media, "close", wraps=httpd.app.media.close) as close:
            httpd.server_close()
        close.assert_called_once_with()
        with self.assertRaises(RuntimeError):
            httpd.app.media.pool.submit(lambda: None)


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.v = v = Viewer()
        self.addCleanup(v.close)
        v.jpeg("plain.jpg", "2017:01:15 09:28:36")
        v.jpeg("pair.jpg", "2017:01:15 09:28:37", colour=(2, 3, 4))
        library.write_json(v.path("pair.json"), {
            "id": "keep", "file": "pair.jpg", "date_taken": "2017-01-15T09:28:37+09:00",
            "title": "Keep this title", "import_info": [{"source": "filesystem", "original_filename": "old/pair.jpg"}],
        })
        v.cfg = config.for_folder(v.roots["Main"], app_dir=os.path.join(v.tmp.name, "app"))
        self.collection = os.path.join(v.cfg.collections_dir, "trip.json")
        library.write_json(self.collection, {"id": "trip", "name": "Trip", "items": ["keep"]})
        v.start()
        self.app = v.server.app
        self.keys = {item.rel: item.key for item in self.app.index.items}

    def snapshot(self):
        return {os.path.join(folder, name): (os.stat(os.path.join(folder, name)).st_mtime_ns,
                                            Path(folder, name).read_bytes())
                for root in (self.v.roots["Main"], self.v.cfg.collections_dir)
                for folder, _, names in os.walk(root) for name in names}

    def test_preview_shows_embedded_camera_details_without_creating_saved_metadata(self):
        from PIL.TiffImagePlugin import IFDRational

        path = self.v.path("camera.jpg")
        exif = Image.Exif()
        exif[0x010F], exif[0x0110] = "Example", "Example Camera"
        exif[0x010E], exif[0x0112] = "Embedded description", 6
        exif[0x8769] = {0x9003: "2017:01:15 09:28:36", 0x9011: "+09:00", 0xA434: "Example Lens",
                        0x829A: IFDRational(1, 125), 0x829D: IFDRational(28, 10),
                        0x8827: 200, 0x920A: IFDRational(50)}
        Image.new("RGB", (40, 20)).save(path, exif=exif)
        self.app.index.scan()
        key = next(item.key for item in self.app.index.items if item.path == path)
        before = self.snapshot()
        with mock.patch.object(photo_id, "file_digest", side_effect=AssertionError("assigned an identity")):
            status, data = self.v.json("GET", "/api/item/" + key)
        self.assertEqual(status, 200, data)
        self.assertIsNone(data["meta"])
        self.assertIsNone(data["id"])
        self.assertEqual(data["date"], "2017-01-15T09:28:36+09:00")
        self.assertEqual(data["embedded"], {
            "width": 20, "height": 40, "camera_make": "Example", "camera_model": "Example Camera",
            "lens": "Example Lens", "exposure_time": 0.008, "aperture": 2.8, "iso": 200,
            "focal_length": 50, "description": "Embedded description",
        })
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(self.v.path("camera.json")))

        library.write_json(self.v.path("camera.json"), {
            "id": "keep-camera-id", "file": "camera.jpg", "date_taken": "2016-01-01T10:00:00",
            "date_source": "manual", "description": "Saved description",
        })
        self.app.index.scan()
        before = self.snapshot()
        data = self.v.json("GET", "/api/item/" + key)[1]
        self.assertEqual(data["meta"]["description"], "Saved description")
        self.assertEqual(data["date"], "2016-01-01T10:00:00")
        self.assertEqual(data["embedded"]["description"], "Embedded description")
        self.assertEqual(self.snapshot(), before)

    def test_preview_does_not_probe_online_only_images_for_embedded_details(self):
        with mock.patch.object(library, "availability", return_value="online-only"), \
                mock.patch.object(library, "probe_image") as probe:
            status, data = self.v.json("GET", "/api/item/" + self.keys["plain.jpg"])
        self.assertEqual(status, 200, data)
        self.assertEqual(data["embedded"], {})
        probe.assert_not_called()

    def test_preview_rejects_all_editing_workflows_and_mutating_api_routes_without_writes(self):
        v, app, key = self.v, self.app, self.keys["plain.jpg"]
        before = self.snapshot()
        export = os.path.join(v.tmp.name, "export")
        operations = [
            ("PUT", "/api/item/%s/meta" % key, {"set": {"title": "Changed"}},
             lambda: app.update_meta(key, {"title": "Changed"}, [])),
            ("PUT", "/api/item/%s/date" % key, {"date_taken": "2021-01-01T00:00:00"},
             lambda: app.change_date(key, "2021-01-01T00:00:00")),
            ("POST", "/api/item/%s/rotate" % key, {}, lambda: app.rotate(key)),
            ("POST", "/api/item/%s/trim" % key, {"start": 0, "end": 1}, lambda: app.trim(key, 0, 1)),
            ("POST", "/api/panorama", {"keys": list(self.keys.values())},
             lambda: app.create_panorama(list(self.keys.values()))),
            ("POST", "/api/collections", {"name": "New", "keys": [key]},
             lambda: app.create_collection("New", [key])),
            ("POST", "/api/collections/trip/add", {"keys": [key]}, lambda: app.add_to_collection("trip", [key])),
            ("POST", "/api/collections/trip/remove", {"keys": [key]}, lambda: app.remove_from_collection("trip", [key])),
            ("POST", "/api/collections/trip/rename", {"name": "Changed"},
             lambda: app.rename_collection("trip", "Changed", "")),
            ("POST", "/api/collections/prune-missing", {"revision": "stale"},
             lambda: app.prune_missing_members("stale")),
            ("POST", "/api/collections/trip/export", {"folder": export}, lambda: app.export_collection("trip", export)),
            ("DELETE", "/api/collections/trip?photos=1", None, lambda: app.delete_collection("trip", with_photos=True)),
        ]
        with mock.patch.object(app.index, "ensure_sidecar", side_effect=AssertionError("created a sidecar")):
            for method, url, body, operation in operations:
                with self.subTest(url=url, boundary="application"), self.assertRaises(application.Forbidden):
                    operation()
                with self.subTest(url=url, boundary="HTTP"):
                    status, result = v.json(method, url, body)
                    self.assertEqual(status, 403, result)
                    self.assertIn("Preview", result["error"])
            with self.assertRaises(application.Forbidden):
                app.ids_for([app.item(key)])
            for url in ("/api/import", "/api/import/start"):
                self.assertEqual(v.json("POST", url, {"folder": v.roots["Main"]})[0], 403)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(export))
        self.assertIsNone(app.undo_state())
        self.assertEqual(v.trashed, [])

    def test_preview_browses_and_inspects_without_creating_sidecars_or_exposing_collections(self):
        v = self.v
        before = self.snapshot()
        status = v.json("GET", "/api/status")[1]
        self.assertTrue(status["capabilities"]["delete"])
        self.assertTrue(status["capabilities"]["undo"])
        self.assertFalse(any(value for name, value in status["capabilities"].items() if name not in ("delete", "undo")))
        with mock.patch.object(self.app.index, "ensure_sidecar", side_effect=AssertionError("created a sidecar")), \
                mock.patch.object(photo_id, "file_digest", side_effect=AssertionError("assigned an identity")):
            for name in ("plain.jpg", "pair.jpg"):
                key = self.keys[name]
                code, detail = v.json("GET", "/api/item/" + key)
                self.assertEqual(code, 200)
                self.assertEqual(detail["collections"], [])
                if name == "plain.jpg":
                    self.assertIsNone(detail["meta"])
                    self.assertIsNone(detail["id"])
                else:
                    self.assertIn("title", detail["readonly"])
                    self.assertEqual(detail["meta"]["title"], "Keep this title")
                self.assertEqual(v.request("GET", "/thumb/" + key)[0], 200)
                self.assertEqual(v.request("GET", "/media/" + key)[0], 200)
        self.assertEqual(v.json("GET", "/api/collections")[1], {"collections": []})
        for url in ("/api/index?collection=trip", "/api/collections/trip/thumb", "/api/collections/missing",
                    "/api/item/%s/date" % self.keys["plain.jpg"]):
            with self.subTest(url=url):
                self.assertEqual(v.json("GET", url)[0], 403)
        self.assertTrue(v.json("POST", "/api/rescan")[1]["started"])
        poll(lambda: self.app.index.progress["state"] == "ready", 20)
        self.assertEqual(self.snapshot(), before)

    def test_preview_delete_and_undo_preserve_pairs_and_leave_legacy_collections_untouched(self):
        v = self.v
        before = self.snapshot()
        with mock.patch.object(self.app.index, "ensure_sidecar", side_effect=AssertionError("created a sidecar")), \
                mock.patch.object(photo_id, "file_digest", side_effect=AssertionError("assigned an identity")):
            status, result = v.json("POST", "/api/delete", {"keys": list(self.keys.values())})
            self.assertEqual(status, 200, result)
            self.assertEqual(set(result["deleted"]), set(self.keys.values()))
            self.assertEqual(result["errors"], [])
            self.assertEqual(sorted(os.path.basename(path) for path in v.trashed),
                             ["pair.jpg", "pair.json", "plain.jpg"])
            self.assertEqual(Path(self.collection).read_bytes(), before[self.collection][1])
            status, restored = v.json("POST", "/api/undo")
            self.assertEqual(status, 200, restored)
            self.assertEqual(restored["errors"], [])
            self.assertEqual(set(restored["restored"]["photos"]), set(self.keys.values()))
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(v.path("plain.json")))
        self.assertIsNone(v.json("GET", "/api/undo")[1]["undo"])


class FolderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.folder = os.path.join(self.tmp.name, "Holiday")
        write_jpeg(os.path.join(self.folder, "a.jpg"), "2014:02:03 04:05:06", (1, 1, 1))
        write_jpeg(os.path.join(self.folder, "deeper", "still", "b.jpg"), "2013:01:01 01:01:01", (2, 2, 2))
        self.app_dir = os.path.join(self.tmp.name, "app")

    def test_settings_cover_only_that_folder_and_are_kept_apart_from_the_libraries(self):
        cfg = config.for_folder(self.folder, app_dir=self.app_dir)
        other = config.for_folder(os.path.join(self.folder, "deeper"), app_dir=self.app_dir)

        self.assertEqual([(r.name, r.path) for r in cfg.roots], [("Holiday", os.path.abspath(self.folder))])
        self.assertEqual(cfg.port, config.FOLDER_PORT)
        self.assertNotEqual(cfg.port, config.Config().port)
        self.assertTrue(cfg.collections_dir.startswith(self.app_dir))
        self.assertNotEqual((cfg.app_dir, cfg.collections_dir), (other.app_dir, other.collections_dir))

    def test_photos_libraries_are_refused_as_folders_and_not_browsed_inside_other_folders(self):
        package = os.path.join(self.folder, "Photos Library.photoslibrary")
        write_jpeg(os.path.join(package, "resources", "derivatives", "c.jpg"), "2012:01:01 01:01:01", (3, 3, 3))
        for refused in (package, os.path.join(package, "resources")):
            with self.assertRaisesRegex(ValueError, "Apple Photos library"):
                config.for_folder(refused, app_dir=self.app_dir)
        cfg = config.for_folder(self.folder, app_dir=self.app_dir)
        names = sorted(name for _, files in library.walk_dir(cfg.roots[0].path) for name in files)
        self.assertEqual(names, ["a.jpg", "b.jpg"])

    def test_the_cache_of_a_folder_is_apart_from_the_libraries_and_from_its_collections(self):
        cfg = config.for_folder(self.folder, app_dir=self.app_dir)
        folder_caches = os.path.join(self.app_dir, config.FOLDER_CACHE)

        self.assertEqual(os.path.dirname(cfg.app_dir), folder_caches)
        self.assertNotEqual(cfg.app_dir, self.app_dir)
        self.assertFalse(cfg.collections_dir.startswith(folder_caches))

    def test_the_server_lists_the_folder_and_its_subfolders_and_nothing_else(self):
        cfg = config.for_folder(self.folder, app_dir=self.app_dir)
        v = Viewer()
        v.cfg = cfg
        self.addCleanup(v.close)

        v.start()

        self.assertEqual([row[1] for row in v.rows()], ["2013-01-01T01:01:01", "2014-02-03T04:05:06"])
        self.assertEqual(v.json("GET", "/api/index")[1]["roots"], ["Holiday"])
        self.assertTrue(os.path.exists(cfg.cache_path(cfg.index_name)))
        self.assertFalse(os.path.exists(os.path.join(self.app_dir, "index_cache.json")))

    def test_everything_cached_for_a_folder_goes_under_its_own_cache_directory(self):
        cfg = config.for_folder(self.folder, app_dir=self.app_dir)
        v = Viewer()
        v.cfg = cfg
        self.addCleanup(v.close)
        v.start()

        self.assertEqual(v.request("GET", "/thumb/%s?s=256" % v.rows()[0][0])[0], 200)

        made = [os.path.join(d, f) for d, _, files in os.walk(self.app_dir) for f in files]
        self.assertTrue(any(os.sep + "thumbs" + os.sep in p for p in made), made)
        self.assertTrue(all(p.startswith(cfg.app_dir + os.sep) for p in made), made)

    def listen(self, httpd):
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def close():
            httpd.shutdown()
            httpd.server_close()
            thread.join(5)

        self.addCleanup(close)
        return httpd.server_address[1]

    def test_starting_the_same_folder_reuses_the_viewer_and_opens_its_url_unless_no_browser(self):
        cfg = config.for_folder(self.folder, app_dir=self.app_dir)
        existing = server.make_server(cfg, port=0, scan=False)
        port = self.listen(existing)
        alias = os.path.join(self.folder, "deeper", "..")
        launch_cfg = config.for_folder(alias, app_dir=self.app_dir)
        launch_cfg.port = port

        for flags in ([], ["--port", str(port), "--no-browser"]):
            with self.subTest(flags=flags), \
                    mock.patch.object(config, "for_folder", return_value=launch_cfg), \
                    mock.patch.object(server.App, "start_scan") as scan, \
                    mock.patch.object(server.ViewerHTTPServer, "serve_forever",
                                      side_effect=AssertionError("started a duplicate viewer")), \
                    mock.patch.object(server.webbrowser, "open") as browser, \
                    mock.patch("sys.stdout", io.StringIO()) as out:
                server.main(["--folder", alias, *flags])

                scan.assert_not_called()
                self.assertIn("already running for", out.getvalue())
                self.assertIn(self.folder, out.getvalue())
                if "--no-browser" in flags:
                    browser.assert_not_called()
                else:
                    browser.assert_called_once_with("http://127.0.0.1:%d/" % port)
                self.assertTrue(server.same_folder_viewer(port, self.folder))

    def test_folder_start_skips_other_viewers_and_applications_using_successive_ports(self):
        folder = self.folder

        class OtherApplication(server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"folder": folder}).encode("utf-8")  # not the viewer, despite a matching path
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        for occupant in ("different folder", "other HTTP application", "non-HTTP application"):
            with self.subTest(occupant=occupant):
                if occupant == "different folder":
                    other_cfg = config.for_folder(os.path.join(self.folder, "deeper"), app_dir=self.app_dir)
                    port = self.listen(server.make_server(other_cfg, port=0, scan=False))
                elif occupant == "other HTTP application":
                    port = self.listen(server.ThreadingHTTPServer(("127.0.0.1", 0), OtherApplication))
                else:
                    listener = socket.socket()
                    self.addCleanup(listener.close)
                    listener.bind(("127.0.0.1", 0))
                    listener.listen()
                    port = listener.getsockname()[1]
                cfg = config.for_folder(self.folder, app_dir=self.app_dir)
                chosen = []

                def stop_after_start(httpd):
                    chosen.append(httpd.server_address[1])
                    poll(lambda: httpd.app.index.progress["state"] == "ready", 20)
                    raise KeyboardInterrupt

                with mock.patch.object(config, "for_folder", return_value=cfg), \
                        mock.patch.object(server, "make_server", wraps=server.make_server) as make, \
                        mock.patch.object(server.ViewerHTTPServer, "serve_forever", stop_after_start), \
                        mock.patch.object(server.webbrowser, "open") as browser, \
                        mock.patch("sys.stdout", io.StringIO()) as out, \
                        mock.patch("sys.stderr", io.StringIO()):
                    server.main(["--folder", self.folder, "--port", str(port)])

                self.assertEqual(len(chosen), 1)
                self.assertGreater(chosen[0], port)
                self.assertEqual([call.args[1] for call in make.call_args_list],
                                 list(range(port, chosen[0] + 1)))
                self.assertIn("Port %d is unavailable; trying %d." % (port, port + 1), out.getvalue())
                browser.assert_called_once_with("http://127.0.0.1:%d/" % chosen[0])

    def test_folder_start_does_not_hide_unrelated_errors_or_wrap_past_the_last_port(self):
        cfg = config.for_folder(self.folder, app_dir=self.app_dir)
        with mock.patch.object(config, "for_folder", return_value=cfg), \
                mock.patch.object(server.webbrowser, "open") as browser:
            with mock.patch.object(server, "make_server", side_effect=OSError(errno.EIO, "disk error")) as make:
                with self.assertRaisesRegex(OSError, "disk error"):
                    server.main(["--folder", self.folder])
                self.assertEqual(make.call_count, 1)

            with mock.patch.object(server, "make_server", side_effect=OSError(errno.EADDRINUSE, "in use")) as make, \
                    mock.patch.object(server, "same_folder_viewer", return_value=False), \
                    mock.patch("sys.stderr", io.StringIO()) as err, self.assertRaises(SystemExit) as stopped:
                server.main(["--folder", self.folder, "--port", "65535"])
            self.assertEqual(stopped.exception.code, 1)
            self.assertIn("no available port from 65535 through 65535", err.getvalue())
            make.assert_called_once_with(cfg, 65535)
            browser.assert_not_called()

    def test_config_based_viewer_does_not_change_ports_when_its_port_is_taken(self):
        os.mkdir(os.path.join(self.folder, "Media"))
        os.mkdir(os.path.join(self.folder, "Collections"))
        cfg = config.from_dict({"root": self.folder}, app_dir=self.app_dir)
        port = self.listen(server.make_server(cfg, port=0, scan=False))
        with mock.patch.object(config, "load", return_value=cfg), \
                mock.patch.object(server.webbrowser, "open") as browser, self.assertRaises(OSError):
            server.main(["--port", str(port)])
        browser.assert_not_called()

    def make_cache(self, folder, with_collection=False):
        """A folder's index, a thumbnail and an old-style index, as viewing it would leave them (and a collection)."""
        cache_dir, collections_dir, tag = config._folder_dirs(folder, self.app_dir)
        files = [os.path.join(cache_dir, "index_cache.json"), os.path.join(cache_dir, "cache", "thumbs", "ab", "x.jpg"),
                 os.path.join(self.app_dir, "index_folder_%s.json" % tag)]
        if with_collection:
            files.append(os.path.join(collections_dir, "trip.json"))
        for path in files:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write("0123456789")
        return files

    def test_cleaning_removes_one_folders_cache_and_nothing_else(self):
        mine = self.make_cache(self.folder, with_collection=True)
        other_folder = os.path.join(self.folder, "deeper")
        others = self.make_cache(other_folder, with_collection=True)
        libraries = [os.path.join(self.app_dir, "index_cache.json"), os.path.join(self.app_dir, "cache", "thumbs", "ab", "y.jpg")]
        for path in libraries:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write("x")

        freed, kept = config.clean_folder_cache(self.folder, app_dir=self.app_dir)

        self.assertEqual(freed, 30)
        self.assertEqual(kept, os.path.dirname(mine[3]))
        self.assertEqual([os.path.exists(p) for p in mine], [False, False, False, True])
        self.assertTrue(all(os.path.exists(p) for p in others + libraries))

    def test_cleaning_a_folder_that_is_gone_or_was_never_cached_is_fine(self):
        gone = os.path.join(self.tmp.name, "gone")
        self.assertEqual(config.clean_folder_cache(gone, app_dir=self.app_dir), (0, None))

        self.make_cache(gone)
        self.assertEqual(config.clean_folder_cache(gone, app_dir=self.app_dir), (30, None))

    def test_clean_cache_needs_a_folder_and_does_not_start_a_viewer(self):
        with mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            server.main(["--clean-cache"])

        with mock.patch.object(config, "clean_folder_cache", return_value=(2_500_000, None)) as clean, \
                mock.patch.object(server, "make_server", side_effect=AssertionError("started a viewer")), \
                mock.patch("sys.stdout", io.StringIO()) as out:
            server.main(["--folder", self.folder, "--clean-cache"])

        clean.assert_called_once_with(self.folder)
        self.assertIn("2.5 MB", out.getvalue())

    def test_something_that_is_not_a_folder_is_refused(self):
        with self.assertRaises(ValueError):
            config.for_folder(os.path.join(self.folder, "a.jpg"))
        with self.assertRaises(SystemExit):
            with mock.patch("sys.stderr", io.StringIO()):
                server.main(["--folder", os.path.join(self.folder, "missing")])


class LoopbackBindingTests(unittest.TestCase):
    def test_setup_and_library_servers_start_without_reverse_dns(self):
        with mock.patch.object(socket, "getfqdn", side_effect=AssertionError("reverse DNS is unavailable")) as lookup:
            for setup in (True, False):
                with self.subTest(setup=setup):
                    v = Viewer()
                    try:
                        if setup:
                            path = Path(v.tmp.name, "setup-app", "config.json")
                            v.server = server.make_setup_server(str(path), port=0)
                        else:
                            v.server = server.make_server(v.cfg, port=0, scan=False)
                        v.thread = threading.Thread(target=v.server.serve_forever, daemon=True)
                        v.thread.start()
                        host, port = v.server.server_address
                        v.url = "http://%s:%d" % (host, port)
                        self.assertEqual(v.server.server_name, "127.0.0.1")
                        self.assertEqual(v.server.server_port, port)
                        self.assertGreater(port, 0)
                        status, data = v.json("GET", "/api/status")
                        self.assertEqual(status, 200)
                        self.assertEqual(data["state"], "setup" if setup else "idle")
                        with self.assertRaises(OSError):
                            server.make_server(None, port=port)
                    finally:
                        v.close()
            lookup.assert_not_called()


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.v = v = Viewer()
        self.addCleanup(v.close)
        self.path = Path(v.tmp.name, "setup-app", "config.json")
        v.server = server.make_setup_server(str(self.path), port=0)
        v.thread = threading.Thread(target=v.server.serve_forever, daemon=True)
        v.thread.start()
        v.url = "http://127.0.0.1:%d" % v.server.server_address[1]
        self.token = v.json("GET", "/api/status")[1]["setup_token"]
        self.root = Path(v.tmp.name, "New library")

    def post(self, url, **body):
        return self.v.json("POST", url, {"token": self.token, **body})

    def test_validate_is_read_only_and_confirm_starts_the_viewer_with_persistent_configuration(self):
        self.assertEqual(self.v.json("GET", "/api/index")[0], 409)
        status, checked = self.post("/api/setup/validate", root=str(self.root), create=True)
        self.assertEqual(status, 200, checked)
        self.assertTrue(checked["empty"])
        self.assertFalse(self.root.exists())
        self.assertFalse(self.path.exists())
        self.assertIsNone(self.v.server.app)
        status, result = self.post("/api/setup", root=str(self.root), create=True, revision=checked["revision"])
        self.assertEqual(status, 200, result)
        poll(lambda: self.v.json("GET", "/api/status")[1]["state"] == "ready", 20)
        original = self.path.read_bytes()
        self.assertEqual(config.load(str(self.path)).root, str(self.root))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["Collections", "Media"])
        self.assertTrue(self.v.json("GET", "/api/status")[1]["capabilities"]["edit_metadata"])
        self.assertEqual(self.v.json("GET", "/api/index")[1]["items"], [])
        self.assertEqual(self.v.json("GET", "/api/collections")[1]["collections"], [])
        self.assertEqual(self.post("/api/setup", root="other", revision=checked["revision"])[0], 403)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_mixed_and_changed_libraries_are_rejected_without_config_or_media_changes(self):
        self.root.mkdir()
        photo = self.root / "holiday.jpg"
        photo.write_bytes(b"do not move")
        status, result = self.post("/api/setup/validate", root=str(self.root))
        self.assertEqual(status, 400, result)
        self.assertIn("import this folder", result["error"])
        self.assertEqual(photo.read_bytes(), b"do not move")
        self.assertFalse(self.path.exists())
        photo.unlink()
        checked = self.post("/api/setup/validate", root=str(self.root))[1]
        (self.root / ".DS_Store").write_bytes(b"folder changed")
        status, result = self.post("/api/setup", root=str(self.root), revision=checked["revision"])
        self.assertEqual(status, 400, result)
        self.assertIn("changed", result["error"])
        self.assertFalse((self.root / "Media").exists())
        self.assertFalse(self.path.exists())

    def test_setup_requires_the_session_token_and_rejects_other_browser_origins(self):
        for headers, body in (
            ({}, {"token": self.token}),
            ({"X-Viewer": "1"}, {"token": "wrong"}),
            ({"X-Viewer": "1", "Origin": "http://example.test"}, {"token": self.token}),
            ({"X-Viewer": "1", "Origin": "http://127.0.0.1:1"}, {"token": self.token}),
        ):
            with self.subTest(headers=headers):
                status, result = self.v.json("POST", "/api/setup/validate",
                                            {**body, "root": str(self.root), "create": True}, headers=headers)
                self.assertEqual(status, 403, result)
        self.assertFalse(self.root.exists())
        self.assertFalse(self.path.exists())

    def test_concurrent_configuration_wins_without_initializing_the_other_root(self):
        checked = self.post("/api/setup/validate", root=str(self.root), create=True)[1]
        winner = Path(self.v.tmp.name, "Winner")
        config.initialize(str(self.path), str(winner), create=True)
        original = self.path.read_bytes()
        status, result = self.post("/api/setup", root=str(self.root), create=True, revision=checked["revision"])
        self.assertEqual(status, 200, result)
        self.assertEqual(result["root"], str(winner))
        self.assertFalse(self.root.exists())
        self.assertEqual(self.path.read_bytes(), original)

    def test_configuration_error_and_missing_drive_recovery_never_offer_reinitialization(self):
        self.path.parent.mkdir()
        self.path.write_bytes(b"invalid JSON")
        original = self.path.read_bytes()
        self.v.server.setup_error = {"state": "configuration_error", "error": "Configuration cannot be read."}
        self.assertEqual(self.post("/api/setup/validate", root=str(self.root), create=True)[0], 400)
        self.assertEqual(self.post("/api/setup/retry")[1]["state"], "configuration_error")
        self.assertEqual(self.path.read_bytes(), original)
        self.path.write_text(json.dumps({"root": str(self.root)}), encoding="utf-8")
        original = self.path.read_bytes()
        self.assertEqual(self.post("/api/setup/retry")[1]["state"], "library_unavailable")
        self.assertFalse(self.root.exists())
        self.assertEqual(self.path.read_bytes(), original)
        (self.root / "Media").mkdir(parents=True)
        (self.root / "Collections").mkdir()
        self.assertEqual(self.post("/api/setup/retry")[1], {"started": True})
        self.assertEqual(self.path.read_bytes(), original)


class ConfigFileTests(unittest.TestCase):
    def test_default_app_directory_is_native_for_macos_and_windows(self):
        with mock.patch.object(config.os.path, "join", posixpath.join):
            self.assertEqual(config._default_app_base(
                "darwin", "/Users/test", "/ignored"), "/Users/test/Library/Application Support")
        self.assertEqual(config._default_app_base(
            "win32", r"C:\Users\test", r"D:\AppData\Local"), r"D:\AppData\Local")
        self.assertEqual(config._default_app_base("linux", "/home/test", None), "/home/test")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.directory = os.path.join(self.tmp.name, "My media")
        os.makedirs(self.directory)
        self.path = os.path.join(self.tmp.name, "app", "config.json")

    def test_a_missing_config_starts_setup_without_creating_configuration(self):
        httpd = mock.Mock(server_address=("127.0.0.1", 8765))
        with mock.patch.object(server, "make_setup_server", return_value=httpd) as setup, \
                mock.patch("sys.stdout", io.StringIO()):
            server.main(["--config", self.path, "--no-browser"])
        setup.assert_called_once_with(self.path, config.DEFAULT_PORT, None)
        httpd.serve_forever.assert_called_once_with()
        httpd.server_close.assert_called_once_with()
        self.assertFalse(os.path.exists(self.path))

    def test_library_media_and_collections_are_children_of_the_root(self):
        cfg = config.load(self.path, default_directory=self.directory + os.sep)

        self.assertEqual([(r.name, r.path) for r in cfg.roots],
                         [("My media", os.path.join(self.directory, "Media"))])
        self.assertEqual(cfg.root, self.directory)
        self.assertEqual(cfg.collections_dir, os.path.join(self.directory, "Collections"))
        self.assertEqual(cfg.app_dir, os.path.dirname(self.path))
        self.assertEqual(sorted(os.listdir(self.directory)), ["Collections", "Media"])
        self.assertTrue(os.path.isdir(cfg.collections_dir))
        self.assertEqual(config.load(self.path), cfg)

    def test_missing_or_file_default_directory_is_invalid_and_writes_nothing(self):
        file_path = os.path.join(self.directory, "not-a-directory.txt")
        with open(file_path, "w") as f:
            f.write("not a directory")
        for path in (os.path.join(self.tmp.name, "missing"), file_path):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    config.load(self.path, default_directory=path)
                self.assertFalse(os.path.exists(os.path.dirname(self.path)))

    def test_new_config_indexes_only_media_and_loads_sibling_collections(self):
        cfg = config.load(self.path, self.directory)
        path = os.path.join(self.directory, "Media", "photo.jpg")
        write_jpeg(path, "2017:01:15 09:28:36")
        library.write_json(os.path.splitext(path)[0] + ".json", {
            "id": "keep", "file": "photo.jpg", "date_taken": "2017-01-15T09:28:36+09:00",
            "metadata_version": 1, "import_info": [{"source": "filesystem", "original_filename": "old/photo.jpg"}],
        })
        write_jpeg(os.path.join(cfg.collections_dir, "not-media.jpg"))
        library.write_json(os.path.join(cfg.collections_dir, "trip.json"),
                           {"id": "trip", "name": "Trip", "items": ["keep"]})
        app = application.App(cfg)
        self.addCleanup(app.media.close)
        app.index.scan()
        self.assertEqual([item.path for item in app.index.items], [path])
        self.assertEqual(app.collections()[0]["count"], 1)
        self.assertEqual(app.collections()[0]["missing"], 0)
        self.assertEqual(app.detail(app.index.items[0].key)["meta"]["import_info"][0]["source"], "filesystem")

    def test_cli_creates_the_config_and_cannot_combine_default_directory_with_folder(self):
        httpd = mock.Mock(server_address=("127.0.0.1", 8765))
        with mock.patch.object(server, "make_server", return_value=httpd) as make_server, \
                mock.patch.object(panorama, "tools", return_value={}), mock.patch("sys.stdout", io.StringIO()):
            server.main(["--config", self.path, "--default-directory", self.directory, "--no-browser"])
        cfg, port = make_server.call_args.args
        self.assertEqual(cfg.roots, [config.Root("My media", os.path.join(self.directory, "Media"))])
        self.assertEqual(port, config.DEFAULT_PORT)
        httpd.serve_forever.assert_called_once_with()
        httpd.server_close.assert_called_once_with()
        with mock.patch("sys.stderr", io.StringIO()) as err, self.assertRaises(SystemExit):
            server.main(["--folder", self.directory, "--default-directory", self.directory])
        self.assertIn("--folder and --default-directory", err.getvalue())

    def test_an_existing_config_is_used_as_it_is(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"root": self.directory}, f)
        with open(self.path, "rb") as f:
            original = f.read()

        cfg = config.load(self.path, default_directory=os.path.join(self.tmp.name, "missing"))

        self.assertEqual([r.name for r in cfg.roots], ["My media"])
        self.assertEqual(cfg.collections_dir, os.path.join(self.directory, "Collections"))
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), original)

    def test_existing_config_errors_start_recovery_without_rewriting_or_creating_library_folders(self):
        os.makedirs(os.path.dirname(self.path))
        for content, state in ((b"invalid JSON", "configuration_error"),
                               (json.dumps({"root": os.path.join(self.tmp.name, "Offline")}).encode(),
                                "library_unavailable"),
                               (json.dumps({"root": self.directory, "port": []}).encode(),
                                "configuration_error")):
            Path(self.path).write_bytes(content)
            httpd = mock.Mock(server_address=("127.0.0.1", 8765))
            with self.subTest(state=state), \
                    mock.patch.object(server, "make_setup_server", return_value=httpd) as setup, \
                    mock.patch("sys.stdout", io.StringIO()):
                server.main(["--config", self.path, "--no-browser"])
            self.assertEqual(setup.call_args.args[2]["state"], state)
            self.assertEqual(Path(self.path).read_bytes(), content)
            self.assertEqual(os.listdir(self.directory), [])
            self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "Offline")))

    def test_second_launch_uses_the_config_without_setup_or_rewriting(self):
        config.load(self.path, self.directory)
        original = Path(self.path).read_bytes()
        httpd = mock.Mock(server_address=("127.0.0.1", 8765))
        with mock.patch.object(server, "make_server", return_value=httpd) as make, \
                mock.patch.object(server, "make_setup_server", side_effect=AssertionError("setup on second launch")), \
                mock.patch.object(panorama, "tools", return_value={}), mock.patch("sys.stdout", io.StringIO()):
            server.main(["--config", self.path, "--no-browser"])
        self.assertEqual(make.call_args.args[0].root, self.directory)
        self.assertEqual(Path(self.path).read_bytes(), original)

    def test_legacy_or_invalid_roots_and_mixed_bootstrap_directories_are_rejected(self):
        for data in ({"roots": []}, {"root": self.directory, "collections_dir": self.tmp.name},
                     {}, {"root": "relative"}, {"root": [self.directory]}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                config.from_dict(data)
        with open(os.path.join(self.directory, "photo.jpg"), "wb") as f:
            f.write(b"unchanged")
        with self.assertRaisesRegex(ValueError, "new empty library folder"):
            config.load(self.path, self.directory)
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(os.listdir(self.directory), ["photo.jpg"])

    def test_temp_directory_defaults_and_explicit_paths_are_loaded(self):
        cfg = config.load(self.path, self.directory)
        self.assertEqual(cfg.temp_dir, os.path.normpath(tempfile.gettempdir()))
        with open(self.path, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data.pop("temp_dir"), tempfile.gettempdir())
        library.write_json(self.path, data)
        self.assertEqual(config.load(self.path).temp_dir, os.path.normpath(tempfile.gettempdir()))
        self.assertEqual(config.for_folder(self.directory).temp_dir, tempfile.gettempdir())

        scratch = os.path.join(self.tmp.name, "custom scratch")
        for path in dict.fromkeys((scratch, scratch.replace("\\", "/"))):
            with self.subTest(path=path):
                library.write_json(self.path, {**data, "temp_dir": path})
                with mock.patch.object(config.tempfile, "gettempdir", side_effect=OSError("OS temp unavailable")):
                    self.assertEqual(config.load(self.path).temp_dir, scratch)
        self.assertFalse(os.path.exists(scratch))

    def test_invalid_temp_directory_is_rejected_at_config_load(self):
        config.load(self.path, self.directory)
        with open(self.path, encoding="utf-8") as f:
            data = json.load(f)
        for path in (None, "", 42, [], "relative-folder", "~/scratch", "%TEMP%"):
            with self.subTest(path=path):
                library.write_json(self.path, {**data, "temp_dir": path})
                with self.assertRaisesRegex(ValueError, "temp_dir must be an absolute folder path"):
                    config.load(self.path)

    def test_conversion_cache_budget_defaults_and_loads_without_rewriting_config(self):
        settings = {"root": self.directory}
        library.write_json(self.path, settings)
        original = Path(self.path).read_bytes()
        self.assertEqual(config.load(self.path).conversion_cache_max_mb, 1024)
        self.assertEqual(Path(self.path).read_bytes(), original)
        library.write_json(self.path, {**settings, "conversion_cache_max_mb": 256})
        self.assertEqual(config.load(self.path).conversion_cache_max_mb, 256)

    def test_invalid_conversion_cache_budget_is_rejected(self):
        settings = {"root": self.directory}
        for value in (None, True, False, 0, -1, 1.5, "1024", []):
            with self.subTest(value=value):
                library.write_json(self.path, {**settings, "conversion_cache_max_mb": value})
                with self.assertRaisesRegex(ValueError, "conversion_cache_max_mb must be a positive integer"):
                    config.load(self.path)


def write_wide(path, taken=None):
    """A 40x20 JPEG: its width and height tell whether it was turned."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[0x9003] = taken
        exif[0x8769] = exif.get_ifd(0x8769)
    Image.new("RGB", (40, 20), (200, 10, 10)).save(path, "JPEG", exif=exif)


if __name__ == "__main__":
    unittest.main()
