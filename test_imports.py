import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import collection_store  # noqa: E402
import import_saved  # noqa: E402
import library  # noqa: E402
import normalize_locations  # noqa: E402
from test_library import IndexTestCase  # noqa: E402


class ModuleImportTests(unittest.TestCase):
    def test_trim_imports_without_importing_library_first(self):
        result = subprocess.run([sys.executable, "-c", "import trim"],
                                cwd=os.path.dirname(os.path.abspath(__file__)),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_helpers_load_only_from_this_checkout_without_flickr_modules(self):
        script = """
import pathlib
import sys
import repo_modules
import copy_plan
import plan
root = pathlib.Path.cwd().resolve()
for module in (repo_modules, repo_modules.media_metadata, repo_modules.photo_id,
               repo_modules.video_convert, copy_plan, plan):
    assert pathlib.Path(module.__file__).resolve().is_relative_to(root), module.__file__
assert 'organize' not in sys.modules and 'apply' not in sys.modules
"""
        result = subprocess.run([sys.executable, "-c", script],
                                cwd=os.path.dirname(os.path.abspath(__file__)),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class LocationCleanupTests(IndexTestCase):
    def test_dry_run_apply_and_rerun_preserve_media_custom_places_and_original_sidecars(self):
        gps = {"lat": -27.47, "lon": 153.02, "source": "exif"}
        originals = {}
        for name, data in {
            "coordinates": {"id": "gps", "location": gps},
            "custom": {"id": "custom", "location": gps, "place": "My place"},
            "text": {"id": "text", "location": "Beach"},
            "broken": {"id": "broken", "location": {"lat": 91, "lon": 0}, "place": "Keep this"},
            "object": {"id": "object", "location": {"name": "Beach"}},
            "empty": {"id": "empty", "location": None},
        }.items():
            self.photo(name + ".jpg")
            path = Path(self.root, name + ".json")
            library.write_json(str(path), data)
            originals[name] = path.read_bytes()
        Path(self.root, "unrelated.json").write_text("not a sidecar", encoding="utf-8")
        self.photo("no-sidecar.jpg")
        media = {p: p.read_bytes() for p in Path(self.root).glob("*.jpg")}
        roots = self.index.cfg.roots

        dry = normalize_locations.migrate(roots)

        self.assertEqual(dry, dict(checked=6, changed=4, moved=2, dropped=1, filled=1, unresolved=0))
        for name, content in originals.items():
            self.assertEqual(Path(self.root, name + ".json").read_bytes(), content)
        backup = Path(self.tmp, "backup")
        self.assertEqual(normalize_locations.migrate(roots, str(backup)), dry)
        for name in ("coordinates", "text", "broken", "object"):
            self.assertEqual((backup / "0" / (name + ".json")).read_bytes(), originals[name])
            if name != "coordinates":
                self.assertNotIn("location", library.read_sidecar(str(Path(self.root, name + ".json"))))
        self.assertEqual(library.read_sidecar(str(Path(self.root, "broken.json")))["place"], "Keep this")
        self.assertEqual(library.read_sidecar(str(Path(self.root, "text.json")))["place"], "Beach")
        self.assertEqual(library.read_sidecar(str(Path(self.root, "object.json")))["place"], '{"name": "Beach"}')
        self.assertIn("Australia", library.read_sidecar(str(Path(self.root, "coordinates.json")))["place"])
        for name in ("custom", "empty"):
            self.assertEqual(Path(self.root, name + ".json").read_bytes(), originals[name])
        self.assertEqual({p: p.read_bytes() for p in media}, media)
        self.assertFalse(Path(self.root, "no-sidecar.json").exists())
        self.assertEqual(normalize_locations.migrate(roots)["changed"], 0)
        self.assertEqual(normalize_locations.migrate(roots, str(backup))["changed"], 0)

    def test_write_failures_keep_a_backup_and_backups_cannot_be_inside_media_roots(self):
        self.photo("p.jpg")
        path = Path(self.root, "p.json")
        library.write_json(str(path), {"id": "p", "location": "Beach"})
        original = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "outside"):
            normalize_locations.migrate(self.index.cfg.roots, os.path.join(self.root, "backup"))
        backup = Path(self.tmp, "backup")
        with mock.patch.object(normalize_locations, "write_json", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                normalize_locations.migrate(self.index.cfg.roots, str(backup))
        self.assertEqual((backup / "0" / "p.json").read_bytes(), original)
        self.assertEqual(path.read_bytes(), original)


class SavedImportTests(IndexTestCase):
    def setUp(self):
        super().setUp()
        self.camera, self.saved = self.make_root("Cam"), self.make_root("Sav")

    def build(self):
        self.index = self.make_index(("Camera Roll", self.camera), ("Saved pictures", self.saved))
        self.items = {(i.root, i.rel): i for i in self.index.items}
        return collection_store.CollectionStore(os.path.join(self.tmp, "collections"))

    def test_trip_folders_become_collections_and_identical_copies_share_an_id(self):
        self.photo("Trip A/x.jpg", "2015:04:10 03:37:47", (1, 1, 1), root=self.saved)
        self.photo("Trip A/y.jpg", "2015:04:11 00:00:00", (2, 2, 2), root=self.saved)
        self.photo("Receipts/r.jpg", "2015:04:12 00:00:00", (3, 3, 3), root=self.saved)
        self.photo("loose.jpg", "2015:04:13 00:00:00", (4, 4, 4), root=self.saved)
        os.makedirs(os.path.join(self.camera, "2015"))
        shutil.copy2(os.path.join(self.saved, "Trip A", "x.jpg"), os.path.join(self.camera, "2015", "x.jpg"))
        store = self.build()
        saved_x = self.items[("Saved pictures", os.path.join("Trip A", "x.jpg"))]
        camera_x = self.items[("Camera Roll", os.path.join("2015", "x.jpg"))]
        self.index.update_meta(saved_x, {"title": "Glacier", "tags": ["alaska", "cruise"]})
        self.index.update_meta(camera_x, {"tags": ["cruise", "family"]})

        trips, loose, skipped = import_saved.group_saved(
            [i for i in self.index.items if i.root == "Saved pictures"], import_saved.DEFAULT_EXCLUDE)
        exact, similar, unread = import_saved.find_matches(
            list(self.items[k] for k in self.items if k[0] == "Saved pictures"),
            [camera_x], import_saved.Digests())

        self.assertEqual((sorted(trips), len(loose), len(skipped)), (["Trip A"], 1, 1))
        self.assertEqual(([(s.rel, c.rel) for s, c in exact], similar, unread),
                         ([(os.path.join("Trip A", "x.jpg"), os.path.join("2015", "x.jpg"))], [], []))

        self.assertEqual(import_saved.apply(self.index, store, trips, exact, similar), (1, 0))

        collection = store.get("saved-trip-a")
        self.assertEqual(len(collection["items"]), 2)
        self.assertEqual(library.read_sidecar(camera_x.sidecar)["id"], saved_x.id)
        self.assertEqual(library.read_sidecar(camera_x.sidecar)["title"], "Glacier")
        merged = ["alaska", "cruise", "family"]
        self.assertEqual(library.read_sidecar(camera_x.sidecar)["tags"], merged)
        self.assertEqual(library.read_sidecar(saved_x.sidecar)["tags"], merged)
        self.assertNotIn("copied_from", library.read_sidecar(saved_x.sidecar))
        self.assertIsNone(self.items[("Saved pictures", os.path.join("Receipts", "r.jpg"))].sidecar)
        self.assertIsNone(self.items[("Saved pictures", "loose.jpg")].sidecar)
        self.assertEqual(import_saved.apply(self.index, store, trips, exact, similar), (0, 0))

    def test_an_edited_copy_records_the_original_it_was_copied_from_and_shares_its_tags(self):
        self.photo("orig.jpg", "2016:01:01 01:01:01", (5, 5, 5), root=self.camera)
        self.photo("Trip B/edited.jpg", "2016:01:01 01:01:01", (6, 6, 6), root=self.saved)
        store = self.build()
        original = self.items[("Camera Roll", "orig.jpg")]
        edited = self.items[("Saved pictures", os.path.join("Trip B", "edited.jpg"))]
        self.index.update_meta(original, {"tags": ["laos"]})

        exact, similar, _ = import_saved.find_matches([edited], [original], import_saved.Digests())
        import_saved.apply(self.index, store, {"Trip B": [edited]}, exact, similar)

        self.assertEqual(exact, [])
        saved_data, camera_data = library.read_sidecar(edited.sidecar), library.read_sidecar(original.sidecar)
        self.assertEqual(saved_data["copied_from"], camera_data["id"])
        self.assertNotIn("copied_from", camera_data)
        self.assertEqual((saved_data["tags"], camera_data["tags"]), (["laos"], ["laos"]))


if __name__ == "__main__":
    unittest.main()
