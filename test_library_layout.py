import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import config
import library
import library_layout


class LibraryLayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "Library with spaces"
        self.root.mkdir()
        self.app = self.base / "app"

    def inspect(self, root=None, **options):
        return config.inspect_directory(str(root or self.root), str(self.app), **options)

    def media(self, identity="0123456789abcdef", stamp="20170115-092836", **changes):
        path = self.root / "Media" / "2017" / "01" / ("%s.%s.jpg" % (stamp, identity))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic media; validation must not open it")
        (self.root / "Collections").mkdir(exist_ok=True)
        data = {"id": identity, "file": path.name, "type": "image",
                "date_taken": "2017-01-15T09:28:36+09:00", **changes}
        path.with_suffix(".json").write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_existing_library_validates_local_clock_ids_collections_and_referenced_archives_without_media_reads(self):
        path = self.media(extra_tracks_archive={"file": "tracks.json", "sha256": "historical"})
        (path.parent / "tracks.json").write_text('{"tracks": [], "packets": []}', encoding="utf-8")
        second = self.media("12345", "20170115-092837", date_taken="2017-01-15T09:28:37+09:00")
        collection = self.root / "Collections" / "trip.json"
        collection.write_text(json.dumps({"id": "trip", "name": "Trip",
                                          "items": ["0123456789abcdef", "12345", "missing"]}), encoding="utf-8")
        (self.root / "Collections" / "_backups").mkdir()
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        read_bytes = Path.read_bytes

        def metadata_only(candidate):
            if candidate.suffix != ".json":
                raise AssertionError("opened original media")
            return read_bytes(candidate)

        with mock.patch.object(Path, "read_bytes", metadata_only), \
                mock.patch.object(library, "probe_image", side_effect=AssertionError("probed media")):
            found = self.inspect()
        self.assertEqual((found["media_count"], found["collection_count"], found["missing_memberships"]), (2, 1, 1))
        self.assertFalse(found["empty"])
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertEqual(found["revision"], self.inspect()["revision"])
        second.with_suffix(".json").write_text(second.with_suffix(".json").read_text() + " ", encoding="utf-8")
        self.assertNotEqual(found["revision"], self.inspect()["revision"])

    def test_bad_layouts_are_rejected_without_writing_anything(self):
        path = self.media()
        original = json.loads(path.with_suffix(".json").read_text())
        for changes in ({"id": "other"}, {"file": "other.jpg"}, {"type": "video"},
                        {"date_taken": "2017-01-15T00:28:36Z"}, {"date_taken": "invalid"}):
            data = {**original, **changes}
            path.with_suffix(".json").write_text(json.dumps(data), encoding="utf-8")
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "import this folder"):
                self.inspect()
        path.with_suffix(".json").write_text(json.dumps(original), encoding="utf-8")
        for name in ("holiday.jpg", "20170115-092837.1111111111111111.JPG", "extra.json"):
            extra = path.parent / name
            extra.write_text("unchanged", encoding="utf-8")
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.inspect()
            self.assertEqual(extra.read_text(), "unchanged")
            extra.unlink()
        path.with_suffix(".json").unlink()
        with self.assertRaisesRegex(ValueError, "metadata is missing"):
            self.inspect()
        self.assertEqual(path.read_bytes(), b"synthetic media; validation must not open it")

    def test_malformed_collections_fail_explicitly(self):
        path = self.media()
        collection = self.root / "Collections" / "bad.json"
        for value in ([], {"id": "bad", "name": "Bad", "items": [None]}, {"id": "bad", "items": []}):
            collection.write_text(json.dumps(value), encoding="utf-8")
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.inspect()
        collection.unlink()
        self.assertTrue(path.is_file())

    def test_online_only_media_metadata_is_validated_by_name_without_downloading(self):
        path = self.media(extra_tracks_archive={"file": "tracks.json", "sha256": "historical"})
        (path.parent / "tracks.json").write_text("{}", encoding="utf-8")
        second = self.media("12345", "20170115-092837", date_taken="2017-01-15T09:28:37+09:00")
        (self.root / "Collections" / "trip.json").write_text(
            json.dumps({"id": "trip", "name": "Trip", "items": ["12345", "missing"]}), encoding="utf-8")
        read_bytes = Path.read_bytes

        def collections_only(candidate):
            if "Collections" not in candidate.parts:
                raise AssertionError("downloaded media metadata")
            return read_bytes(candidate)

        def inspect_online_only():
            with mock.patch.object(library, "can_read_sidecar", return_value=False), \
                    mock.patch.object(Path, "read_bytes", collections_only):
                return self.inspect()

        found = inspect_online_only()
        self.assertEqual((found["media_count"], found["collection_count"], found["missing_memberships"],
                          found["unread_metadata"]), (2, 1, 1, 3))
        self.assertEqual(found["revision"], inspect_online_only()["revision"])

        for name, folder in (("holiday.jpg", "01"), ("20170115-092838.NOT-AN-ID.jpg", "01"),
                             ("20170215-092838.2222222222222222.jpg", "01"),
                             ("20170115-092838.12345.jpg", "01")):
            extra = self.root / "Media" / "2017" / folder / name
            extra.write_bytes(b"media")
            extra.with_suffix(".json").write_text("{}", encoding="utf-8")
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "import this folder"):
                inspect_online_only()
            extra.unlink()
            extra.with_suffix(".json").unlink()
        second.with_suffix(".json").unlink()
        with self.assertRaisesRegex(ValueError, "metadata is missing"):
            inspect_online_only()

    def test_empty_new_and_overlapping_paths_are_checked_without_creation(self):
        self.assertTrue(self.inspect()["empty"])
        new = self.base / "New library"
        with self.assertRaisesRegex(ValueError, "Create folder"):
            self.inspect(new)
        self.assertTrue(self.inspect(new, create=True)["empty"])
        self.assertFalse(new.exists())
        for value in ("relative", str(self.app / "library"), str(self.base)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.inspect(value, create=True)
        (self.root / "ordinary.jpg").write_bytes(b"do not move")
        with self.assertRaisesRegex(ValueError, "import this folder"):
            self.inspect()
        self.assertEqual(list(self.root.iterdir()), [self.root / "ordinary.jpg"])

    def test_confirm_revalidates_and_failure_rolls_back_only_new_empty_folders(self):
        path = self.app / "config.json"
        checked = self.inspect()
        (self.root / "unstructured.jpg").write_bytes(b"do not move")
        with self.assertRaises(ValueError):
            config.initialize(str(path), str(self.root), revision=checked["revision"])
        self.assertFalse(path.exists())
        (self.root / "unstructured.jpg").unlink()
        checked = self.inspect()
        with mock.patch.object(config.tempfile, "NamedTemporaryFile", side_effect=PermissionError("not writable")):
            with self.assertRaisesRegex(PermissionError, "not writable"):
                config.initialize(str(path), str(self.root), revision=checked["revision"])
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertFalse(path.exists())
        new = self.base / "New"
        cfg = config.initialize(str(path), str(new), create=True)
        self.assertEqual(cfg.root, str(new))
        self.assertEqual(sorted(p.name for p in new.iterdir()), ["Collections", "Media"])

    def test_concurrent_config_is_loaded_and_never_overwritten_on_windows_or_posix(self):
        for platform in ("win32", "darwin"):
            with self.subTest(platform=platform):
                path = self.app / (platform + ".json")
                winner = json.dumps({"root": str(self.base / "Winner")}).encode()

                def race(source, target):
                    self.assertFalse(path.exists())
                    self.assertEqual(json.loads(Path(source).read_text())["root"], str(self.root))
                    path.write_bytes(winner)
                    raise FileExistsError("another launch won")

                publish = "rename" if platform == "win32" else "link"
                with mock.patch.object(config.sys, "platform", platform), \
                        mock.patch.object(config.os, publish, side_effect=race):
                    cfg = config.initialize(str(path), str(self.root))
                self.assertEqual(cfg.root, str(self.base / "Winner"))
                self.assertEqual(path.read_bytes(), winner)
                self.assertEqual(list(self.root.iterdir()), [])
                self.assertEqual(list(self.app.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
