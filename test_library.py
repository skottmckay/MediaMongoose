import datetime as dt
import io
import os
import shutil
import struct
import sys
import tempfile
import types
import unittest
import warnings
from contextlib import redirect_stderr
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PIL import Image  # noqa: E402

import config  # noqa: E402
import library  # noqa: E402
import macos  # noqa: E402
import photo_id  # noqa: E402


def write_jpeg(path, taken=None, colour=(1, 2, 3), offset=None):
    """A tiny JPEG; different colours give different content (and so a different photo id)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[0x9003] = taken
        if offset is not None:
            exif.get_ifd(0x8769)[0x9011] = offset
        exif[0x8769] = exif.get_ifd(0x8769)
    Image.new("RGB", (8, 8), colour).save(path, "JPEG", exif=exif)


def write_warning_jpeg(path):
    """Malformed scalar EXIF tags with three entries, parsed lazily by Pillow."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    exif = b"Exif\0\0II*\0\x08\0\0\0" + struct.pack("<H", 2)
    for tag in (0x010E, 0x0112):
        exif += struct.pack("<HHII", tag, 3, 3, 38)
    exif += b"\0" * 4 + struct.pack("<HHH", 1, 2, 3)
    Image.new("RGB", (8, 8)).save(path, "JPEG", exif=exif)


class NameAndFolderDateTests(unittest.TestCase):
    def test_ios_name_retains_utc_without_using_the_machine_timezone(self):
        utc = dt.datetime(2015, 6, 10, 1, 23, 45, tzinfo=dt.timezone.utc)
        self.assertEqual(library.date_from_name("20150610_012345678_iOS.jpg"), (utc, "filename_utc"))

    def test_other_names_are_local_time_or_date_only(self):
        self.assertEqual(library.date_from_name("WP_20131227_16_08_14_Pro.jpg"),
                         (dt.datetime(2013, 12, 27, 16, 8, 14), "filename"))
        self.assertEqual(library.date_from_name("WP_20130331_002.jpg"),
                         (dt.datetime(2013, 3, 31), "filename_date"))
        self.assertIsNone(library.date_from_name("holiday.jpg"))

    def test_mtime_fallback_is_explicit_utc_not_machine_local_time(self):
        instant = dt.datetime(2017, 1, 15, 0, 28, 36, tzinfo=dt.timezone.utc)
        when, source = library.derive_date("unknown.jpg", "unknown.jpg", "image",
                                          int(instant.timestamp() * 1_000_000_000), False, None)
        self.assertEqual((when, source), (instant, "mtime"))

    def test_folder_dates(self):
        self.assertEqual(library.date_from_folders(os.path.join("2015", "2015-12", "x.png")),
                         dt.datetime(2015, 12, 1))
        self.assertEqual(library.date_from_folders(os.path.join("2013 France", "x.jpg")), dt.datetime(2013, 1, 1))
        self.assertIsNone(library.date_from_folders("x.jpg"))


class PickSidecarsTests(unittest.TestCase):
    def test_unique_stem_uses_stem_json(self):
        out = library.pick_sidecars(["a.jpg", "a.json", "b.jpg"], ["a.jpg", "b.jpg"])
        self.assertEqual(out, {"a.jpg": ("a.json", "a.json"), "b.jpg": (None, "b.json")})

    def test_shared_stem_creates_file_name_sidecars(self):
        out = library.pick_sidecars(["a.jpg", "a.png"], ["a.jpg", "a.png"])
        self.assertEqual(out, {"a.jpg": (None, "a.jpg.json"), "a.png": (None, "a.png.json")})

    def test_existing_stem_sidecar_belongs_only_to_the_file_it_describes(self):
        out = library.pick_sidecars(["a.jpg", "a.png", "a.json"], ["a.jpg", "a.png"],
                                    describes=lambda sidecar, name: name == "a.png")
        self.assertEqual(out, {"a.jpg": (None, "a.jpg.json"), "a.png": ("a.json", "a.json")})


class ImageDetailsTests(unittest.TestCase):
    def test_malformed_exposure_is_reported_without_hiding_dimensions_and_valid_fields(self):
        exif = mock.Mock()
        exif.get.return_value = None
        exif.get_ifd.return_value = {0x829A: float("nan"), 0x829D: "invalid", 0x8827: 200}
        output = io.StringIO()
        with redirect_stderr(output):
            details = library.image_details(types.SimpleNamespace(size=(40, 20)), exif, "camera.jpg")
        self.assertEqual(details, {"width": 40, "height": 20, "iso": 200})
        self.assertIn("exposure_time", output.getvalue())
        self.assertIn("aperture", output.getvalue())
        self.assertIn("camera.jpg", output.getvalue())


class IndexTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.root = self.make_root("Main")
        self.index = self.make_index(("Main", self.root))

    def make_root(self, name):
        path = os.path.join(self.tmp, name)
        os.makedirs(path)
        return path

    def make_index(self, *roots):
        cfg = config.Config([config.Root(n, p) for n, p in roots], os.path.join(self.tmp, "collections"),
                            app_dir=os.path.join(self.tmp, "app"))
        index = library.Index(cfg, ffprobe="")
        index.scan()
        return index

    def photo(self, rel, taken=None, colour=(1, 2, 3), root=None):
        path = os.path.join(root or self.root, *rel.split("/"))
        write_jpeg(path, taken, colour)
        return path

    def rescan(self):
        self.index.scan()
        return {i.rel: i for i in self.index.items}


class ScanTests(IndexTestCase):
    def test_metadata_warning_identifies_the_image_and_scan_continues(self):
        path = os.path.join(self.root, "20130331_120000.jpg")
        write_warning_jpeg(path)
        output = io.StringIO()
        with warnings.catch_warnings(), redirect_stderr(output):
            warnings.simplefilter("always")
            (item,) = self.rescan().values()

        self.assertEqual((item.date, item.date_source), (dt.datetime(2013, 3, 31, 12), "filename"))
        self.assertIn(path, output.getvalue())
        self.assertIn("reading image metadata", output.getvalue())
        self.assertIn("Metadata Warning, tag 270 had too many entries: 3, expected 1", output.getvalue())

    def test_unreadable_metadata_reports_path_and_error_without_stopping_scan(self):
        path = os.path.join(self.root, "20130331_120000.jpg")
        with open(path, "wb") as file:
            file.write(b"not an image")
        output = io.StringIO()
        with redirect_stderr(output):
            (item,) = self.rescan().values()

        self.assertEqual((item.date, item.date_source), (dt.datetime(2013, 3, 31, 12), "filename"))
        self.assertIn(path, output.getvalue())
        self.assertIn("Could not read image metadata", output.getvalue())
        self.assertIn("UnidentifiedImageError", output.getvalue())

    def test_sidecar_date_wins_over_exif_and_file_name(self):
        self.photo("20200101_120000000_iOS.jpg", taken="2018:02:03 04:05:06")
        library.write_json(os.path.join(self.root, "20200101_120000000_iOS.json"),
                           {"id": "x", "date_taken": "2019-05-06T07:08:09"})

        (item,) = self.rescan().values()

        self.assertEqual((item.date, item.date_source), (dt.datetime(2019, 5, 6, 7, 8, 9), "sidecar"))

    def test_jpeg_without_sidecar_uses_exif(self):
        self.photo("p.jpg", taken="2018:02:03 04:05:06")

        (item,) = self.rescan().values()

        self.assertEqual((item.date, item.date_source), (dt.datetime(2018, 2, 3, 4, 5, 6), "exif"))
        self.assertIsNone(item.sidecar)

    def test_offset_dates_survive_scan_and_unknown_dates_sort_by_capture_clock(self):
        path = self.photo("offset.jpg")
        write_jpeg(path, "2018:02:03 04:05:06", offset="+09:00")
        self.photo("unknown.jpg", "2018:02:03 03:05:06")
        library.write_json(os.path.join(self.root, "unknown.json"),
                           {"id": "unknown", "date_taken": "2018-02-03T03:05:06"})
        items = self.rescan()
        self.assertEqual(items["offset.jpg"].date.isoformat(), "2018-02-03T04:05:06+09:00")
        self.assertEqual([i.rel for i in self.index.items], ["unknown.jpg", "offset.jpg"])
        self.index.scan()
        self.assertEqual(self.index.by_key[items["offset.jpg"].key].date.isoformat(), "2018-02-03T04:05:06+09:00")
        library.write_json(os.path.join(self.root, "offset.json"),
                           {"id": "offset", "date_taken": "2018-02-03T04:05:06+09:00"})
        self.rescan()
        self.assertEqual(self.index.first_taken(["offset", "unknown"]).isoformat(), "2018-02-03T03:05:06")

    def test_only_media_files_are_items(self):
        self.photo("real.jpg", taken="2018:02:03 04:05:06")
        self.photo("._real.jpg")
        for name in ("notes.txt", "real.json"):
            with open(os.path.join(self.root, name), "w") as f:
                f.write("{}")

        self.assertEqual(list(self.rescan()), ["real.jpg"])

    def test_items_are_ordered_by_date_then_root_name_then_path(self):
        other = self.make_root("Alpha")
        index = self.make_index(("Main", self.root), ("Alpha", other))
        same = "2012:01:01 00:00:00"
        self.photo("b.jpg", same)
        self.photo("a.jpg", same)
        self.photo("same.jpg", same, root=other)
        self.photo("old.jpg", "2010:01:01 00:00:00", root=other)
        self.photo("new.jpg", "2014:01:01 00:00:00")
        index.scan()

        self.assertEqual([(i.root, i.rel) for i in index.items],
                         [("Alpha", "old.jpg"), ("Alpha", "same.jpg"), ("Main", "a.jpg"), ("Main", "b.jpg"),
                          ("Main", "new.jpg")])

    def test_unchanged_files_are_not_read_again_but_a_changed_sidecar_is(self):
        self.photo("a.jpg", "2012:01:01 00:00:00", colour=(1, 1, 1))
        self.photo("b.jpg", "2013:01:01 00:00:00", colour=(2, 2, 2))
        sidecar = os.path.join(self.root, "b.json")
        library.write_json(sidecar, {"id": "b", "title": "Old", "date_taken": "2013-01-01T00:00:00"})
        real, calls = library.build_record, []

        def counting(job, ffprobe):
            calls.append(job["rel"])
            return real(job, ffprobe)

        with mock.patch.object(library, "build_record", counting):
            self.index.scan()
            self.assertEqual(sorted(calls), ["a.jpg", "b.jpg"])
            calls.clear()
            self.index.scan()
            self.assertEqual(calls, [])
            library.write_json(sidecar, {"id": "b", "title": "A longer new title", "date_taken": "2013-01-01T00:00:00"})
            self.index.scan()

        self.assertEqual(calls, ["b.jpg"])
        self.assertEqual(self.index.items[1].title, "A longer new title")

    def test_a_file_that_goes_back_to_online_only_keeps_its_exif_date(self):
        name = "20200101_120000000_iOS.jpg"
        self.photo(name, taken="2018:02:03 04:05:06")
        self.assertEqual(self.rescan()[name].date_source, "exif")

        real = library.availability
        with mock.patch.object(library, "availability",
                               side_effect=lambda p, st=None: "online-only" if os.path.basename(p) == name
                               else real(p, st)):
            item = self.rescan()[name]

        self.assertEqual((item.date, item.date_source, item.local), (dt.datetime(2018, 2, 3, 4, 5, 6), "exif", False))

    def test_scan_retries_when_a_file_is_deleted_before_publication(self):
        path = self.photo("p.jpg", "2018:02:03 04:05:06")
        item = self.rescan()["p.jpg"]
        save = self.index._save_cache
        deleted = False

        def delete_during_scan(records):
            nonlocal deleted
            save(records)
            if not deleted:
                deleted = True
                with self.index.mutation():
                    os.remove(path)
                    self.index.remove([item.key])

        with mock.patch.object(self.index, "_save_cache", side_effect=delete_during_scan):
            self.index.scan()

        self.assertTrue(deleted)
        self.assertIsNone(self.index.get(item.key))
        self.assertEqual(self.index.items, [])

    def test_scan_retries_when_metadata_changes_before_publication(self):
        self.photo("p.jpg", "2018:02:03 04:05:06")
        item = self.rescan()["p.jpg"]
        self.index.ensure_sidecar(item)
        save = self.index._save_cache
        edited = False

        def edit_during_scan(records):
            nonlocal edited
            save(records)
            if not edited:
                edited = True
                self.index.update_meta(item, {"title": "Changed while scanning"})

        with mock.patch.object(self.index, "_save_cache", side_effect=edit_during_scan):
            self.index.scan()

        self.assertTrue(edited)
        self.assertEqual(self.index.get(item.key).title, "Changed while scanning")


class OnlineOnlyAttributeTests(unittest.TestCase):
    def attrs(self, value):
        return mock.patch.object(library.os, "stat", return_value=types.SimpleNamespace(st_file_attributes=value))

    def test_only_a_placeholder_or_offline_file_is_online_only(self):
        for value, local, previewable in ((0x20, True, False),
                                          (0x40020, True, False),  # RECALL_ON_OPEN: set on local files too
                                          (0x500020, False, True),  # OneDrive placeholder, unpinned
                                          (0x1020, False, False)):
            with self.subTest(attributes=hex(value)), self.attrs(value):
                self.assertEqual((library.is_local("x"), library.shell_can_preview("x")), (local, previewable))

    def test_macos_dataless_provider_file_is_online_only_without_macos_metadata_lookup(self):
        st = types.SimpleNamespace(st_flags=library.MAC_DATALESS)
        with mock.patch.object(library.sys, "platform", "darwin"), \
                mock.patch.object(library.os, "stat", return_value=st), \
                mock.patch.object(macos, "availability") as native:
            self.assertEqual(library.availability("x"), "online-only")
        native.assert_not_called()

class WindowsSidecarTests(IndexTestCase):
    def setUp(self):
        platform = mock.patch.object(library.sys, "platform", "win32")
        platform.start()
        self.addCleanup(platform.stop)
        super().setUp()

    def test_online_only_sidecar_keeps_identity_date_and_membership_on_rescan_and_startup(self):
        path = self.photo("photo.jpg")
        sidecar = os.path.join(self.root, "photo.json")
        data = {"id": "existing-id", "date_taken": "2010-02-03T04:05:06", "title": "Keep me", "rotation": 90}
        library.write_json(sidecar, data)
        self.rescan()
        real = library.availability

        def state(candidate, st=None):
            return "online-only" if candidate in (path, sidecar) else real(candidate, st)

        with mock.patch.object(library, "availability", side_effect=state), \
                mock.patch.object(library, "probe_image") as probe, \
                mock.patch.object(photo_id, "file_digest") as digest:
            for cold in (False, True):
                with self.subTest(cold=cold):
                    if cold:
                        os.remove(self.index.cache_file)
                    item = self.rescan()["photo.jpg"]
                    self.assertEqual((item.id, item.date, item.title, item.rotation, item.sidecar, item.local),
                                     ("existing-id", dt.datetime(2010, 2, 3, 4, 5, 6), "Keep me", 90, sidecar, False))
                    self.assertEqual(self.index.resolve_ids(["existing-id"]), ([item], 0))
                    self.assertEqual(self.index.ensure_sidecar(item), data)
            self.index.update_meta(item, {"title": "Edited"})
            self.assertEqual(library.read_sidecar(sidecar), {**data, "title": "Edited"})
        probe.assert_not_called()
        digest.assert_not_called()

    def test_online_only_shared_stem_sidecar_is_paired_without_changing_identity(self):
        self.photo("photo.jpg")
        Image.new("RGB", (8, 8), (9, 9, 9)).save(os.path.join(self.root, "photo.png"))
        sidecar = os.path.join(self.root, "photo.json")
        library.write_json(sidecar, {"id": "existing-id", "file": "photo.jpg", "date_taken": "2010-02-03T04:05:06"})
        real = library.availability
        with mock.patch.object(library, "availability",
                               side_effect=lambda path, st=None: "online-only" if path == sidecar else real(path, st)):
            items = self.rescan()
        self.assertEqual((items["photo.jpg"].id, items["photo.jpg"].sidecar), ("existing-id", sidecar))
        self.assertEqual(items["photo.jpg"].sidecar_target, sidecar)
        self.assertIsNone(items["photo.png"].sidecar)
        self.assertEqual(items["photo.png"].sidecar_target, os.path.join(self.root, "photo.png.json"))


class MacNoReadTests(IndexTestCase):
    def test_unknown_media_and_sidecar_are_indexed_without_opening_either(self):
        path = self.photo("unknown.jpg", "2018:02:03 04:05:06")
        library.write_json(os.path.join(self.root, "unknown.json"),
                           {"id": "existing", "file": "unknown.jpg", "date_taken": "2018-02-03T04:05:06"})
        sidecar = os.path.splitext(path)[0] + ".json"

        def state(candidate, st=None):
            return "unknown" if candidate in (path, sidecar) else "local"

        with mock.patch.object(library.sys, "platform", "darwin"), \
                mock.patch.object(library, "availability", side_effect=state), \
                mock.patch.object(library, "probe_image") as probe, \
                mock.patch.object(library, "read_sidecar") as read_sidecar:
            item = self.rescan()["unknown.jpg"]

        self.assertEqual((item.local, item.availability), (False, "unknown"))
        self.assertIsNone(item.sidecar)
        probe.assert_not_called()
        read_sidecar.assert_not_called()

    def test_online_only_sidecar_cannot_be_read_or_overwritten_on_macos(self):
        self.photo("photo.jpg")
        sidecar = os.path.join(self.root, "photo.json")
        data = {"id": "existing-id", "date_taken": "2010-02-03T04:05:06"}
        library.write_json(sidecar, data)

        def state(path, st=None):
            return "online-only" if path == sidecar else "local"

        with mock.patch.object(library.sys, "platform", "darwin"), \
                mock.patch.object(library, "availability", side_effect=state), \
                mock.patch.object(library, "read_sidecar") as read_sidecar, \
                mock.patch.object(photo_id, "file_digest") as digest:
            item = self.rescan()["photo.jpg"]
            self.assertIsNone(item.sidecar)
            with self.assertRaisesRegex(ValueError, "metadata file is online-only"):
                self.index.ensure_sidecar(item)
        read_sidecar.assert_not_called()
        digest.assert_not_called()
        self.assertEqual(library.read_sidecar(sidecar), data)

    def test_unknown_original_is_not_hashed_to_create_an_identity(self):
        self.photo("a.jpg")
        item = self.rescan()[os.path.join("a.jpg")]
        with mock.patch.object(library, "availability", return_value="online-only"), \
                mock.patch.object(photo_id, "file_digest") as digest:
            with self.assertRaisesRegex(ValueError, "download it"):
                self.index.ensure_sidecar(item)
        digest.assert_not_called()

    def test_literal_backslash_is_part_of_a_macos_file_name(self):
        if os.sep == "\\":
            self.skipTest("backslash is a separator on Windows")
        self.assertNotEqual(library.item_key("Main", r"a\b.jpg"), library.item_key("Main", "a/b.jpg"))
        self.photo(r"a\b ü.jpg")
        self.assertIn(r"a\b ü.jpg", self.rescan())


class EnsureSidecarTests(IndexTestCase):
    def test_creates_the_sidecar_next_to_the_media_once(self):
        path = self.photo("sub/p.jpg", "2018:02:03 04:05:06")
        item = self.rescan()[os.path.join("sub", "p.jpg")]

        with mock.patch.object(library, "write_json", wraps=library.write_json) as write:
            data = self.index.ensure_sidecar(item)
            again = self.index.ensure_sidecar(item)

        self.assertEqual(write.call_count, 1)
        self.assertEqual(again, data)
        sidecar = os.path.join(self.root, "sub", "p.json")
        self.assertEqual(sorted(os.listdir(os.path.dirname(path))), ["p.jpg", "p.json"])
        self.assertEqual(library.read_sidecar(sidecar), data)
        self.assertEqual(data["id"], photo_id.photo_id(photo_id.file_digest(path)))
        self.assertEqual((data["type"], data["file"], data["date_taken"], data["date_source"]),
                         ("image", "p.jpg", "2018-02-03T04:05:06", "exif"))
        self.assertEqual((item.id, item.sidecar), (data["id"], sidecar))
        self.assertEqual(self.index.by_id[data["id"]], [item])
        self.assertIs(self.index.get(item.key), item)

    def test_files_with_the_same_stem_get_separate_sidecars(self):
        self.photo("a.jpg", colour=(1, 1, 1))
        Image.new("RGB", (8, 8), (9, 9, 9)).save(os.path.join(self.root, "a.png"))
        items = self.rescan()

        ids = {name: self.index.ensure_sidecar(items[name])["id"] for name in ("a.jpg", "a.png")}

        self.assertEqual(sorted(os.listdir(self.root)), ["a.jpg", "a.jpg.json", "a.png", "a.png.json"])
        self.assertNotEqual(ids["a.jpg"], ids["a.png"])
        again = self.rescan()
        self.assertEqual({name: again[name].id for name in ids}, ids)


class UpdateMetaTests(IndexTestCase):
    def photo_item(self):
        self.photo("p.jpg", "2012:01:02 03:04:05")
        return self.rescan()["p.jpg"]

    def test_sets_and_removes_fields_and_keeps_the_rest(self):
        self.photo("p.jpg", "2012:01:02 03:04:05")
        library.write_json(os.path.join(self.root, "p.json"),
                           {"id": "abc", "title": "Old", "tags": ["x"], "notes": "n",
                            "date_taken": "2012-01-02T03:04:05", "file": "p.jpg"})
        item = self.rescan()["p.jpg"]

        data = self.index.update_meta(item, {"title": "New", "event": "Trip"}, remove=["notes"])

        self.assertEqual(data, {"id": "abc", "title": "New", "tags": ["x"], "event": "Trip",
                                "date_taken": "2012-01-02T03:04:05", "file": "p.jpg"})
        self.assertEqual(library.read_sidecar(item.sidecar), data)
        self.assertEqual(item.title, "New")

    def test_read_only_fields_are_refused_and_nothing_is_created(self):
        item = self.photo_item()

        for name in library.READONLY_FIELDS:
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.index.update_meta(item, {name: "x"})
                with self.assertRaises(ValueError):
                    self.index.update_meta(item, {}, remove=[name])

        self.assertEqual(os.listdir(self.root), ["p.jpg"])

    def test_creates_the_sidecar_for_a_file_without_one(self):
        data = self.index.update_meta(self.photo_item(), {"title": "T"})

        self.assertEqual(library.read_sidecar(os.path.join(self.root, "p.json")), data)
        self.assertEqual((data["title"], data["type"]), ("T", "image"))
        self.assertTrue(data["id"])


class ResolveAndRemoveTests(IndexTestCase):
    def setUp(self):
        super().setUp()
        one = self.photo("late/one.jpg", "2020:01:01 00:00:00", colour=(1, 1, 1))
        os.makedirs(os.path.join(self.root, "dup"))
        shutil.copyfile(one, os.path.join(self.root, "dup", "copy.jpg"))
        self.photo("early/two.jpg", "2010:01:01 00:00:00", colour=(2, 2, 2))
        self.items = self.rescan()
        self.ids = {rel: self.index.ensure_sidecar(item)["id"] for rel, item in self.items.items()}
        self.one, self.two = self.ids[os.path.join("late", "one.jpg")], self.ids[os.path.join("early", "two.jpg")]

    def test_identical_content_has_one_id_and_resolves_to_the_first_item(self):
        self.assertEqual(self.ids[os.path.join("dup", "copy.jpg")], self.one)

        found, missing = self.index.resolve_ids([self.one])

        self.assertEqual([i.rel for i in found], [os.path.join("dup", "copy.jpg")])
        self.assertEqual(missing, 0)

    def test_ids_are_deduplicated_counted_when_unknown_and_returned_in_date_order(self):
        found, missing = self.index.resolve_ids([self.one, self.two, self.one, "nope", "nope"])

        self.assertEqual([i.rel for i in found], [os.path.join("early", "two.jpg"), os.path.join("dup", "copy.jpg")])
        self.assertEqual(missing, 1)

    def test_remove_drops_items_from_every_lookup(self):
        victim = self.items[os.path.join("early", "two.jpg")]

        gone = self.index.remove([victim.key, "unknown"])

        self.assertEqual(gone, [victim])
        self.assertNotIn(victim, self.index.items)
        self.assertNotIn(victim.key, self.index.by_key)
        self.assertNotIn(self.two, self.index.by_id)
        self.assertEqual(len(self.index.items), 2)

    def test_add_puts_removed_items_back_in_date_order(self):
        victim = self.items[os.path.join("early", "two.jpg")]
        self.index.remove([victim.key])

        added = self.index.add([victim, victim])

        self.assertEqual(added, [victim])
        self.assertEqual([i.rel for i in self.index.items][0], victim.rel)  # the oldest again
        self.assertEqual(len(self.index.items), 3)
        self.assertIs(self.index.by_key[victim.key], victim)
        self.assertEqual(self.index.add([victim]), [])  # already there

    def test_add_skips_items_whose_file_is_not_there(self):
        victim = self.items[os.path.join("early", "two.jpg")]
        self.index.remove([victim.key])
        os.remove(victim.path)

        self.assertEqual(self.index.add([victim]), [])
        self.assertNotIn(victim.key, self.index.by_key)

    def test_first_taken_is_the_earliest_of_the_photos_that_have_a_file(self):
        earliest = self.items[os.path.join("early", "two.jpg")].date

        self.assertEqual(self.index.first_taken([self.one, self.two, "nope"]), earliest)
        self.assertEqual(self.index.first_taken([self.one]), self.items[os.path.join("late", "one.jpg")].date)
        self.assertIsNone(self.index.first_taken(["nope"]))
        self.assertIsNone(self.index.first_taken([]))


if __name__ == "__main__":
    unittest.main()
