import datetime as dt
import json
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest import mock

from PIL import Image

import copy_plan
import media_metadata as fo
import photo_id
import plan as p
import video_convert

FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")


class CopyMediaTests(unittest.TestCase):
    def test_copy_preserves_source_and_never_replaces_an_existing_destination(self):
        with tempfile.TemporaryDirectory() as folder:
            src = os.path.join(folder, "original.jpg")
            dest = os.path.join(folder, "prepared", "copy.jpg")
            with open(src, "wb") as f:
                f.write(b"original")
            self.assertTrue(copy_plan.copy_media(src, dest))
            with open(src, "wb") as f:
                f.write(b"different")
            self.assertFalse(copy_plan.copy_media(src, dest))
            with open(dest, "rb") as f:
                self.assertEqual(f.read(), b"original")
            with open(src, "rb") as f:
                self.assertEqual(f.read(), b"different")
            self.assertFalse(os.path.exists(dest + ".tmp"))

    def test_failed_copy_removes_only_its_temporary_output(self):
        with tempfile.TemporaryDirectory() as folder:
            dest = os.path.join(folder, "copy.jpg")

            def fail(src, tmp):
                with open(tmp, "wb") as f:
                    f.write(b"partial")
                raise OSError("disk full")

            with mock.patch.object(copy_plan.shutil, "copy2", side_effect=fail):
                with self.assertRaisesRegex(OSError, "disk full"):
                    copy_plan.copy_media("original.jpg", dest)
            self.assertEqual(os.listdir(folder), [])


def write_jpeg(path, taken=None, colour=(1, 2, 3), description=None, offset=None):
    """A tiny JPEG; different colours give different content (and so a different digest)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[0x9003] = taken
        if offset is not None:
            exif.get_ifd(0x8769)[0x9011] = offset
        exif[0x8769] = exif.get_ifd(0x8769)
    if description:
        exif[0x010E] = description
    Image.new("RGB", (8, 8), colour).save(path, "JPEG", exif=exif)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "Masters")
        self.dest = os.path.join(self.tmp.name, "iPhoto")
        self.flickr = os.path.join(self.tmp.name, "Flickr")

    def photo(self, rel, **kw):
        path = os.path.join(self.src, *rel.split("/"))
        write_jpeg(path, **kw)
        return path

    def build(self, overrides=None):
        return p.build_plan(self.src, self.dest, self.flickr, overrides or {}, None, log=lambda *_: None)

    def test_skips_appledouble_empty_and_undated_and_keeps_the_rest(self):
        self.photo("2010/a/IMG_1.JPG", taken="2010:03:04 05:06:07", description="A caption")
        with open(os.path.join(self.src, "2010", "a", "._IMG_1.JPG"), "wb") as f:
            f.write(b"AppleDouble, not a photo")
        open(os.path.join(self.src, "2010", "a", "empty.jpg"), "wb").close()
        self.photo("2010/a/nodate.jpg", colour=(9, 9, 9))

        plan = self.build()

        self.assertEqual(plan.ignored, 1)
        self.assertEqual(sorted(s["reason"] for s in plan.skipped), ["empty_file", "no_date"])
        (item,) = plan.items
        self.assertEqual(item.dest_media, os.path.join(self.dest, "2010", "03", "20100304-050607.IMG_1.jpg"))
        self.assertEqual(list(item.sidecar), list(p.SIDECAR_KEYS))
        self.assertEqual(item.sidecar["title"], "IMG_1")
        self.assertEqual(item.sidecar["description"], "A caption")
        self.assertEqual(item.sidecar["date_source"], "exif")
        self.assertIsNone(item.sidecar["location"])
        self.assertEqual(item.sidecar["source_paths"], ["2010/a/IMG_1.JPG"])

    def test_identical_files_are_copied_once_and_every_source_is_recorded(self):
        first = self.photo("2010/a/IMG_1.JPG", taken="2010:03:04 05:06:07")
        os.makedirs(os.path.join(self.src, "2011", "b"))
        shutil.copyfile(first, os.path.join(self.src, "2011", "b", "IMG_9.JPG"))

        (item,) = self.build().items

        self.assertEqual(item.sidecar["source_paths"], ["2010/a/IMG_1.JPG", "2011/b/IMG_9.JPG"])
        self.assertEqual(len(item.sources), 2)
        self.assertIn("duplicate_sources", item.flags)
        self.assertTrue(item.dest_media.endswith(".IMG_1.jpg"))  # named after the first source

    def test_capture_offset_survives_import_and_names_use_local_clock(self):
        self.photo("image.jpg", taken="2017:01:15 09:28:36", offset="+09:00")
        item, = self.build().items
        self.assertEqual(item.sidecar["date_taken"], "2017-01-15T09:28:36+09:00")
        self.assertIn("20170115-092836", os.path.basename(item.dest_media))

    def test_video_tag_copy_preserves_nonzero_offset_without_double_utc_suffix(self):
        found = {"tags": {"creation_time": "2017-01-15T09:28:36+09:00"}}
        args = video_convert.keep_tags(found)
        self.assertIn("creation_time=2017-01-15T00:28:36Z", args)
        self.assertIn("com.apple.quicktime.creationdate=2017-01-15T09:28:36+09:00", args)
        self.assertIn("+faststart+use_metadata_tags", args)

    def test_different_files_with_the_same_name_and_time_do_not_collide(self):
        self.photo("2010/a/IMG_1.JPG", taken="2010:03:04 05:06:07", colour=(1, 1, 1))
        self.photo("2010/b/IMG_1.JPG", taken="2010:03:04 05:06:07", colour=(2, 2, 2))

        a, b = self.build().items

        self.assertNotEqual(a.dest_media.lower(), b.dest_media.lower())
        self.assertEqual(sum("renamed_name_collision" in i.flags for i in (a, b)), 1)

    def test_files_already_in_flickr_are_skipped(self):
        mine = self.photo("2010/a/IMG_1.JPG", taken="2010:03:04 05:06:07")
        flickr_copy = os.path.join(self.flickr, "2010", "03", "20100304-050607.copy.jpg")
        os.makedirs(os.path.dirname(flickr_copy))
        with open(mine, "rb") as s, open(flickr_copy, "wb") as d:
            d.write(s.read())
        self.photo("2010/a/IMG_2.JPG", taken="2010:03:05 05:06:07", colour=(7, 7, 7))

        plan = self.build()

        self.assertEqual([s["reason"] for s in plan.skipped], ["in_flickr"])
        self.assertEqual([i.sidecar["title"] for i in plan.items], ["IMG_2"])

    def test_old_video_probe_cache_is_refreshed_for_compatible_audio(self):
        os.makedirs(self.src)
        path = os.path.join(self.src, "clip.mov")
        with open(path, "wb") as f:
            f.write(b"video fixture")
        st = os.stat(path)
        current = {"size": st.st_size, "digest": photo_id.file_digest(path),
                   "tags": {"creation_time": "2010-03-04T05:06:07"}, "location": None,
                   "vcodec": "hevc", "acodec": "aac", "audio_stream": 2}
        cached = {k: v for k, v in current.items() if k != "audio_stream"}
        cache = {"clip.mov": {**cached, "acodec": "apple_apac", "mtime": st.st_mtime}}
        with mock.patch.object(p, "probe_source", return_value=current) as probe:
            plan = p.build_plan(self.src, self.dest, self.flickr, {}, None, cache=cache, log=lambda *_: None)
        probe.assert_called_once()
        self.assertEqual(plan.errors, [])
        self.assertEqual(len(plan.items), 1)
        self.assertFalse(plan.items[0].convert)
        self.assertEqual(cache["clip.mov"]["audio_stream"], 2)

    def test_overrides_can_date_replace_and_skip_files_and_stale_ones_are_errors(self):
        self.photo("2009/a/pano.jpg")  # no EXIF date
        self.photo("2009/a/wrong.jpg", taken="2001:01:01 00:00:00", colour=(4, 4, 4))
        self.photo("2009/a/drop.jpg", taken="2009:01:01 00:00:00", colour=(5, 5, 5))
        overrides = {
            "2009/a/pano.jpg": {"date_taken": "2009-06-24T10:29:47", "date_source": "inferred"},
            "2009/a/wrong.jpg": {"date_taken": "2009-02-02T02:02:02", "date_source": "video_utc_converted"},
            "2009/a/drop.jpg": {"skip": "not wanted"},
        }

        plan = self.build(overrides)

        self.assertEqual(plan.errors, [])
        got = {i.sidecar["title"]: (i.when.isoformat(), i.date_source) for i in plan.items}
        self.assertEqual(got, {"pano": ("2009-06-24T10:29:47", "inferred"),
                               "wrong": ("2009-02-02T02:02:02", "video_utc_converted")})
        self.assertEqual([(s["reason"], s["detail"]) for s in plan.skipped],
                         [("skipped_by_override", "not wanted")])

        stale = self.build({**overrides, "2009/a/gone.jpg": {"skip": "x"}})
        self.assertEqual(stale.errors, ["override matches no file in the plan: 2009/a/gone.jpg"])


class CopyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "Masters")
        self.dest = os.path.join(self.tmp.name, "iPhoto")
        write_jpeg(os.path.join(self.src, "2010", "IMG_1.JPG"), taken="2010:03:04 05:06:07")
        write_jpeg(os.path.join(self.src, "2010", "IMG_2.JPG"), taken="2011:07:08 09:10:11", colour=(8, 8, 8))
        plan = p.build_plan(self.src, self.dest, os.path.join(self.tmp.name, "none"), {}, None, log=lambda *_: None)
        self.items = plan.items

    def test_copy_keeps_source_sets_mtime_and_verifies(self):
        copy_plan.apply_items(self.items, log=lambda *_: None)

        self.assertEqual(copy_plan.verify(self.items, True, True), [])
        self.assertTrue(all(os.path.exists(s) for i in self.items for s in i.sources))
        for i in self.items:
            self.assertAlmostEqual(os.path.getmtime(i.dest_media), i.when.timestamp(), delta=2)
        copy_plan.apply_items(self.items, log=lambda *_: None)  # re-running is harmless
        self.assertEqual(copy_plan.verify(self.items, True, True), [])

    def test_verify_reports_changed_sidecar_extra_file_and_damaged_media(self):
        copy_plan.apply_items(self.items, log=lambda *_: None)
        first, second = self.items
        with open(first.dest_sidecar, "w", encoding="utf-8") as f:
            f.write('{"id": "tampered"}')
        with open(second.dest_media, "r+b") as f:
            f.seek(-4, os.SEEK_END)
            f.write(b"\x00\x00\x00\x00")  # same size, different content
        with open(os.path.join(os.path.dirname(first.dest_media), "stray.txt"), "w") as f:
            f.write("x")

        problems = "\n".join(copy_plan.verify(self.items, True, True))

        self.assertIn("sidecar content differs", problems)
        self.assertIn("content differs from source", problems)
        self.assertIn("present but not planned", problems)


class MergeTests(unittest.TestCase):
    """Merging a folder into a destination root that already holds other photos."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "fromMatthew")
        self.dest = os.path.join(self.tmp.name, "AllThePhotos")
        self.none = os.path.join(self.tmp.name, "none")
        write_jpeg(os.path.join(self.src, "plain.jpg"), taken="2003:10:12 20:41:15", colour=(1, 1, 1))
        write_jpeg(os.path.join(self.src, "captioned.jpg"), taken="2003:10:13 08:00:00", colour=(2, 2, 2),
                   description="Dinner")
        write_jpeg(os.path.join(self.src, "shifted.jpg"), taken="2003:10:12 19:42:58", colour=(3, 3, 3))
        self.overrides = {"shifted.jpg": {"date_taken": "2003-10-12T20:42:58", "date_source": "inferred",
                                          "original_date_taken": "2003-10-12T19:42:58"}}
        self.other = os.path.join(self.dest, "2003", "10", "20031012-100000.other.jpg")
        write_jpeg(self.other, taken="2003:10:12 10:00:00", colour=(9, 9, 9))

    def build(self, sidecars="needed"):
        return p.build_plan(self.src, self.dest, self.none, self.overrides, None, log=lambda *_: None,
                            sidecars=sidecars)

    def test_needed_sidecars_only_where_they_add_something(self):
        plan = self.build()

        self.assertEqual(plan.errors, [])
        by_title = {i.sidecar["title"]: i for i in plan.items}
        self.assertEqual({t: i.has_sidecar for t, i in by_title.items()},
                         {"plain": False, "captioned": True, "shifted": True})
        self.assertEqual(list(by_title["shifted"].sidecar),
                         ["id", "title", "description", "type", "file", "date_taken", "date_source",
                          "original_date_taken", "location", "source_paths"])
        self.assertEqual(by_title["shifted"].sidecar["original_date_taken"], "2003-10-12T19:42:58")
        self.assertTrue(all(i.has_sidecar for i in self.build("all").items))

    def test_copy_into_a_shared_folder_writes_only_planned_sidecars_and_ignores_other_files(self):
        plan = self.build()
        copy_plan.apply_items(plan.items, log=lambda *_: None)

        self.assertEqual(copy_plan.verify(plan.items, True, True, plan.notes["preexisting"]), [])
        plain = next(i for i in plan.items if i.sidecar["title"] == "plain")
        self.assertTrue(os.path.exists(plain.dest_media))
        self.assertFalse(os.path.exists(plain.dest_sidecar))
        self.assertTrue(os.path.exists(self.other))
        self.assertIn("present but not planned", "\n".join(copy_plan.verify(plan.items, True, True)))

    def test_a_different_file_already_at_the_destination_is_an_error(self):
        plan = self.build()
        clash = next(i for i in plan.items if i.sidecar["title"] == "plain")
        write_jpeg(clash.dest_media, taken="2003:10:12 20:41:15", colour=(5, 5, 5), description="x" * 50)

        errors = self.build().errors

        self.assertEqual(errors, ["destination already exists: " + clash.dest_media])

    def test_originals_of_converted_and_trimmed_videos_are_known_by_their_sidecars(self):
        folder = os.path.join(self.dest, "2009", "06")
        os.makedirs(folder)
        for stem, sidecar in (("a", {"converted_from": {"file": "a.avi", "sha256": "c1"}}),
                              ("b", {"converted_from": {"file": "b.avi", "sha256": "c2"},
                                     "trimmed_from": {"file": "b.mp4", "sha256": "t2", "start": 1, "end": 4}}),
                              ("c", {"trimmed_from": {"file": "c.MOV", "sha256": "t3", "start": 0, "end": 2}}),
                              ("d.MOV", {"trimmed_from": {"file": "d.MOV", "sha256": "t4", "start": 2.5, "end": 6}})):
            name = stem if "." in stem else stem + ".mp4"  # a copied trim keeps the original's name
            open(os.path.join(folder, name), "wb").close()
            with open(os.path.join(folder, os.path.splitext(name)[0] + ".json"), "w", encoding="utf-8") as f:
                json.dump(dict(sidecar, file=name), f)

        found = p.converted_originals(self.dest)

        rel = lambda name: os.path.join("2009", "06", name if "." in name else name + ".mp4")  # noqa: E731
        self.assertEqual(found, {"c1": rel("a"), "c2": rel("b"), "t2": rel("b"), "t3": rel("c"), "t4": rel("d.MOV")})


def write_camera_avi(path, idit=b"FRI JUN 26 20:20:27 2009\n\x00", tone=440):
    """A Motion-JPEG/PCM AVI dated like an old camera's: a zone-less IDIT chunk (ffmpeg cannot write one, so
    the JUNK padding after the header becomes IDIT + a smaller JUNK, keeping every offset). Odd frame size."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=65x49:rate=10:duration=1",
                    "-f", "lavfi", "-i", "sine=duration=1:sample_rate=11025:frequency=%d" % tone,
                    "-c:v", "mjpeg", "-c:a", "pcm_u8", path], check=True)
    with open(path, "rb") as f:
        data = bytearray(f.read())
    at = data.find(b"JUNK")
    size = struct.unpack_from("<I", data, at + 4)[0]
    rest = size - 8 - len(idit)
    data[at:at + 8 + size] = b"IDIT" + struct.pack("<I", len(idit)) + idit + b"JUNK" + struct.pack("<I", rest) + bytes(rest)
    with open(path, "wb") as f:
        f.write(data)


def video_md5(path):
    return subprocess.run([FFMPEG, "-v", "error", "-i", path, "-map", "0:v", "-c", "copy", "-f", "md5", "-"],
                          capture_output=True, text=True, check=True).stdout


@unittest.skipUnless(FFMPEG and FFPROBE, "needs ffmpeg and ffprobe on PATH")
class ConvertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.deleted = []

    def delete(self, path):
        self.deleted.append(os.path.basename(path))
        os.remove(path)

    def probe(self, path):
        return fo.probe_video(path, FFPROBE)

    def test_camera_avi_becomes_h264_mp4_with_the_same_date_and_its_sidecar_follows(self):
        avi = os.path.join(self.tmp.name, "20090626-202027.MVI_1.avi")
        write_camera_avi(avi)
        sidecar = os.path.join(self.tmp.name, "20090626-202027.MVI_1.json")
        with open(sidecar, "w", encoding="utf-8") as f:
            json.dump({"id": "abc", "file": "20090626-202027.MVI_1.avi", "albums": ["Trip"]}, f)
        os.utime(sidecar, (1e9, 1e9))
        os.utime(avi, (1.2e9, 1.2e9))
        digest = photo_id.file_digest(avi)

        video_convert.convert_in_place(avi, delete=self.delete)

        mp4 = os.path.join(self.tmp.name, "20090626-202027.MVI_1.mp4")
        self.assertEqual(self.deleted, ["20090626-202027.MVI_1.avi"])
        self.assertEqual(sorted(os.listdir(self.tmp.name)), ["20090626-202027.MVI_1.json", "20090626-202027.MVI_1.mp4"])
        got = self.probe(mp4)
        self.assertEqual((got["vcodec"], got["acodec"]), ("h264", "aac"))
        self.assertEqual(fo.resolve_video_time(got["tags"])[0], dt.datetime(2009, 6, 26, 20, 20, 27))
        self.assertEqual(fo.load_json(sidecar), {
            "id": "abc", "file": "20090626-202027.MVI_1.mp4", "albums": ["Trip"],
            "converted_from": {"file": "20090626-202027.MVI_1.avi", "sha256": digest}})
        self.assertEqual(os.path.getmtime(sidecar), 1e9)
        self.assertEqual(os.path.getmtime(mp4), 1.2e9)
        self.assertTrue(video_convert.playable(".mp4", got["vcodec"], got["acodec"]))

    def test_h264_with_pcm_audio_keeps_its_video_place_and_date_and_a_name_json_sidecar_is_renamed(self):
        mov = os.path.join(self.tmp.name, "phone.MOV")
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=1",
                        "-f", "lavfi", "-i", "sine=duration=1", "-c:v", "libx264", "-c:a", "pcm_s16le",
                        "-metadata", "creation_time=2023-11-03T08:36:05Z",
                        "-metadata", "com.apple.quicktime.location.ISO6709=-42.1234+145.5678+010.000/",
                        "-movflags", "use_metadata_tags", mov], check=True)
        with open(mov + ".json", "w", encoding="utf-8") as f:
            json.dump({"id": "xyz"}, f)
        before = video_md5(mov)

        video_convert.convert_in_place(mov, delete=self.delete)

        mp4 = os.path.join(self.tmp.name, "phone.mp4")
        self.assertEqual(sorted(os.listdir(self.tmp.name)), ["phone.mp4", "phone.mp4.json"])
        self.assertEqual(video_md5(mp4), before)
        got = self.probe(mp4)
        self.assertEqual(got["acodec"], "aac")
        self.assertEqual(got["location"], {"lat": -42.1234, "lon": 145.5678, "source": "video"})
        self.assertEqual(fo.resolve_video_time(got["tags"])[0], dt.datetime(2023, 11, 3, 8, 36, 5))
        self.assertEqual(fo.load_json(mp4 + ".json")["converted_from"]["file"], "phone.MOV")

    def test_conversion_uses_a_compatible_secondary_audio_track(self):
        src = os.path.join(self.tmp.name, "camera.mov")
        out = os.path.join(self.tmp.name, "camera.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                        "testsrc=size=64x48:rate=10:duration=1",
                        "-f", "lavfi", "-i", "sine=duration=1:frequency=440",
                        "-f", "lavfi", "-i", "sine=duration=1:frequency=880",
                        "-map", "0:v", "-map", "1:a", "-map", "2:a",
                        "-c:v", "mjpeg", "-c:a:0", "pcm_s16le", "-c:a:1", "aac", src], check=True)
        found = self.probe(src)
        self.assertEqual((found["acodec"], found["audio_stream"]), ("aac", 2))
        command = video_convert.command(FFMPEG, src, out, found)
        self.assertEqual([command[i + 1] for i, arg in enumerate(command) if arg == "-map"],
                         ["0:v:0", "0:2"])

        video_convert.convert(src, out)

        got = self.probe(out)
        self.assertEqual((got["vcodec"], got["acodec"]), ("h264", "aac"))
        streams = json.loads(subprocess.run(
            [FFPROBE, "-v", "error", "-show_streams", "-of", "json", out],
            capture_output=True, text=True, check=True).stdout)["streams"]
        self.assertEqual(sum(s["codec_type"] == "audio" for s in streams), 1)

    def test_merge_plans_avi_as_mp4_copies_it_converted_and_skips_one_flickr_already_converted(self):
        src, dest, flickr = (os.path.join(self.tmp.name, n) for n in ("src", "dest", "flickr"))
        write_camera_avi(os.path.join(src, "MVI_1.AVI"))
        write_camera_avi(os.path.join(src, "MVI_2.AVI"), b"SAT JUN 27 10:00:00 2009\n\x00", tone=880)
        os.makedirs(flickr)
        with open(os.path.join(flickr, "20090627-100000.MVI_2.mp4"), "wb") as f:
            f.write(b"converted elsewhere")
        with open(os.path.join(flickr, "20090627-100000.MVI_2.json"), "w", encoding="utf-8") as f:
            json.dump({"file": "20090627-100000.MVI_2.mp4", "converted_from": {
                "file": "20090627-100000.MVI_2.avi", "sha256": photo_id.file_digest(os.path.join(src, "MVI_2.AVI"))}}, f)

        plan = p.build_plan(src, dest, flickr, {}, FFPROBE, log=lambda *_: None)

        self.assertEqual(plan.errors, [])
        self.assertEqual([(s["rel"], s["reason"]) for s in plan.skipped], [("MVI_2.AVI", "in_flickr")])
        (item,) = plan.items
        self.assertTrue(item.convert)
        self.assertEqual(item.dest_media, os.path.join(dest, "2009", "06", "20090626-202027.MVI_1.mp4"))
        self.assertEqual(item.sidecar["file"], "20090626-202027.MVI_1.mp4")
        self.assertEqual(item.sidecar["converted_from"], {"file": "MVI_1.AVI", "sha256": item.digest})
        self.assertEqual(list(item.sidecar)[-2:], ["source_paths", "converted_from"])

        copy_plan.apply_items(plan.items, log=lambda *_: None)

        self.assertEqual(copy_plan.verify(plan.items, True, True), [])
        got = self.probe(item.dest_media)
        self.assertEqual((got["vcodec"], got["acodec"]), ("h264", "aac"))
        self.assertTrue(os.path.exists(item.src))


if __name__ == "__main__":
    unittest.main()
