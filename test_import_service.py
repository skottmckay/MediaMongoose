import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from PIL import Image

import application
import config
import import_service
import library
import media_metadata
import server
from json_files import write_json
from test_library import write_jpeg


def wait(manager, *states):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        found = manager.status()
        if found["state"] in states:
            if manager.thread:
                manager.thread.join(timeout=2)
            return found
        if found["state"] in ("failed", "recovery_required"):
            raise AssertionError(found)
        time.sleep(0.01)
    raise AssertionError("import timed out: %s" % manager.status())


class ImportServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        patch = mock.patch.object(import_service, "LOCK_DIRECTORY", self.base / "locks")
        patch.start()
        self.addCleanup(patch.stop)
        root = self.base / "library"
        root.mkdir()
        self.cfg = config.load(str(self.base / "app" / "config.json"), str(root))
        self.app = application.App(self.cfg)
        self.addCleanup(self.app.close)
        self.app.index.scan()
        self.manager = self.app.imports
        self.source = self.base / "camera"
        self.source.mkdir()

    def photo(self, name="IMG_1234.JPG", **options):
        path = self.source / name
        write_jpeg(str(path), "2017:01:15 09:28:36", offset="+09:00", **options)
        return path

    def preflight(self):
        self.manager.start(str(self.source))
        return wait(self.manager, "preflight")

    def plan(self, **options):
        preflight = self.preflight()
        self.manager.proceed(preflight["id"], **options)
        return wait(self.manager, "awaiting_preference", "completed")

    def finish(self, prefer="existing", update_dates=False):
        planned = self.plan()
        if planned["state"] == "awaiting_preference":
            self.manager.proceed(planned["id"], prefer=prefer, update_dates=update_dates)
        return wait(self.manager, "completed")

    def managed(self):
        return list(Path(self.cfg.roots[0].path).rglob("*.jpg"))

    def test_preflight_has_no_media_reads_and_copy_preserves_sources_collections_and_capture_offset(self):
        path = self.photo()
        original = path.read_bytes()
        stamp = path.stat().st_mtime_ns
        (self.source / "unsupported.txt").write_text("unchanged", encoding="utf-8")
        coll = Path(self.cfg.collections_dir, "trip.json")
        write_json(str(coll), {"id": "trip", "name": "Trip", "items": []})
        before_coll = coll.read_bytes()
        with mock.patch.object(library.photo_id, "file_digest", side_effect=AssertionError("preflight read media")), \
                mock.patch.object(library, "probe_image", side_effect=AssertionError("preflight probed media")):
            preflight = self.preflight()
        self.assertEqual(preflight["preflight"]["supported"], 1)
        self.assertEqual(preflight["preflight"]["unsupported"], 1)
        self.assertEqual(self.managed(), [])
        self.manager.proceed(preflight["id"])
        completed = wait(self.manager, "completed")
        self.assertEqual(completed["counts"]["imported"], 1)
        self.assertEqual(completed["counts"]["skipped"], 1)
        media, = self.managed()
        data = library.read_sidecar(str(media.with_suffix(".json")))
        self.assertEqual(data["id"], library.photo_id.photo_id(library.photo_id.file_digest(str(path))))
        self.assertEqual(data["date_taken"], "2017-01-15T09:28:36+09:00")
        self.assertTrue(media.name.startswith("20170115-092836."))
        self.assertEqual(data["import_info"][0]["original_filename"], str(path))
        self.assertEqual(data["import_info"][0]["sha256"], library.photo_id.file_digest(str(path)))
        self.assertEqual((media.read_bytes(), path.read_bytes(), path.stat().st_mtime_ns), (original, original, stamp))
        self.assertEqual(coll.read_bytes(), before_coll)
        self.assertEqual([i.id for i in self.app.index.items], [data["id"]])
        self.assertEqual(list(self.manager._path().parent.glob("payload-*")), [])
        self.assertTrue(self.manager._path("commits/0.json").exists())

    def test_both_batch_preferences_and_same_batch_duplicates_keep_one_canonical_identity(self):
        first = self.photo("a.jpg")
        shutil.copy2(first, self.source / "b.jpg")
        write_json(str(first.with_suffix(".json")), {"title": "First", "description": "", "tags": ["one"]})
        write_json(str((self.source / "b.json")), {"title": "Second", "description": "Filled", "tags": ["two"]})
        planned = self.plan()
        self.assertEqual(planned["state"], "awaiting_preference")
        self.assertEqual(planned["duplicate_count"], 1)
        self.assertEqual(self.managed(), [])  # no new or duplicate metadata commits before batch choice
        self.manager.proceed(planned["id"], prefer="incoming")
        completed = wait(self.manager, "completed")
        self.assertEqual((completed["counts"]["imported"], completed["counts"]["merged"]), (1, 1))
        media, = self.managed()
        data = library.read_sidecar(str(media.with_suffix(".json")))
        self.assertEqual((data["title"], data["description"], data["tags"]), ("Second", "Filled", ["one", "two"]))
        self.assertEqual(len([r for r in data["import_info"] if r["source"] == "filesystem"]), 2)
        canonical = data["id"]
        second_run = self.finish(prefer="existing")
        self.assertEqual(second_run["counts"]["merged"], 2)
        self.assertEqual(len(self.managed()), 1)
        self.assertEqual(library.read_sidecar(str(media.with_suffix(".json")))["id"], canonical)
        self.assertEqual(library.read_sidecar(str(media.with_suffix(".json")))["title"], "Second")

    def test_one_date_choice_relocates_verified_duplicate_pair_and_preserves_collection_membership(self):
        source = self.photo()
        self.finish()
        media, = self.managed()
        original_data = library.read_sidecar(str(media.with_suffix(".json")))
        coll = Path(self.cfg.collections_dir, "trip.json")
        write_json(str(coll), {"id": "trip", "name": "Trip", "items": [original_data["id"]]})
        before_coll = coll.read_bytes()
        write_json(str(source.with_suffix(".json")), {"date_source": "manual",
                    "date_taken": "2016-12-31T23:59:59+09:00", "title": "Corrected"})
        planned = self.plan()
        self.assertEqual(planned["date_changes"], 1)
        self.manager.proceed(planned["id"], prefer="incoming", update_dates=True)
        completed = wait(self.manager, "completed")
        self.assertEqual(completed["counts"]["merged"], 1)
        moved, = self.managed()
        self.assertNotEqual(moved, media)
        self.assertTrue(moved.name.startswith("20161231-235959."))
        self.assertFalse(media.exists())
        self.assertFalse(media.with_suffix(".json").exists())
        data = library.read_sidecar(str(moved.with_suffix(".json")))
        self.assertEqual(data["id"], original_data["id"])
        self.assertEqual(data["date_source"], "manual")
        self.assertEqual(data["date_history"][-1]["date_taken"], original_data["date_taken"])
        self.assertEqual(coll.read_bytes(), before_coll)
        self.assertEqual(self.app.index.items[0].path, str(moved))

    def test_unreliable_dates_and_cloud_only_inputs_are_reported_without_hydrating(self):
        path = self.source / "unknown.jpg"
        write_jpeg(str(path))
        completed = self.finish()
        self.assertEqual(completed["counts"]["needs_review"], 1)
        self.assertEqual(self.managed(), [])
        with mock.patch.object(library, "is_local", return_value=False), \
                mock.patch.object(library.photo_id, "file_digest", side_effect=AssertionError("downloaded source")):
            completed = self.finish()
        self.assertEqual(completed["preflight"]["cloud_only"], 1)
        self.assertEqual(completed["counts"]["skipped"], 1)

    def test_metadata_that_becomes_online_only_after_preflight_is_not_read(self):
        source = self.photo()
        sidecar = source.with_suffix(".json")
        write_json(str(sidecar), {"title": "Source metadata"})
        preflight = self.preflight()
        self.assertEqual(preflight["preflight"]["cloud_only"], 0)
        read_bytes = Path.read_bytes
        is_local = library.is_local

        def guarded_read(path):
            self.assertNotEqual(path, sidecar, "online-only metadata was opened")
            return read_bytes(path)

        with mock.patch.object(library, "is_local", side_effect=lambda p: Path(p) != sidecar and is_local(p)), \
                mock.patch.object(Path, "read_bytes", guarded_read):
            self.manager.proceed(preflight["id"])
            completed = wait(self.manager, "completed")
        self.assertEqual(completed["counts"]["needs_review"], 1)
        self.assertIn("downloading was not approved", completed["issues"][-1]["error"])
        self.assertEqual(self.managed(), [])

    def test_legacy_target_merges_descriptive_metadata_without_replacing_protected_date(self):
        source = self.photo()
        self.finish()
        media, = self.managed()
        sidecar = media.with_suffix(".json")
        data = library.read_sidecar(str(sidecar))
        data.pop("metadata_version")
        older = media.parents[2] / "2016" / "12" / ("20161229-092836." + media.name.split(".", 1)[1])
        older.parent.mkdir(parents=True)
        media.rename(older)
        sidecar.unlink()
        old_date = "2016-12-29T09:28:36+09:00"
        data.update(file=older.name, date_taken=old_date, previous_names=["earlier.jpg"])
        retained = older.with_suffix(".json")
        write_json(str(retained), data)
        original = retained.read_bytes()
        write_json(str(source.with_suffix(".json")), {"title": "A better title"})

        planned = self.plan()
        self.assertEqual(planned["date_changes"], 0)
        self.assertEqual(retained.read_bytes(), original)
        self.manager.proceed(planned["id"], prefer="incoming", update_dates=True)
        completed = wait(self.manager, "completed")
        self.assertEqual(completed["counts"]["merged"], 1)
        self.assertIn("retained it for review", completed["issues"][-1]["error"])
        self.assertEqual(self.managed(), [older])
        merged = library.read_sidecar(str(retained))
        self.assertEqual((merged["date_taken"], merged["title"], merged["id"]),
                         (old_date, "A better title", data["id"]))
        self.assertIn({"source": "legacy", "metadata": {"previous_names": ["earlier.jpg"]}}, merged["import_info"])

    def test_bad_destination_metadata_does_not_block_an_unrelated_import(self):
        source = self.photo()
        self.finish()
        media, = self.managed()
        sidecar = media.with_suffix(".json")
        # A newer schema is not safe to merge; the existing pair must be left alone.
        original = {**library.read_sidecar(str(sidecar)), "metadata_version": 2}
        write_json(str(sidecar), original)
        source.unlink()
        new_source = self.photo("different.jpg", colour=(2, 3, 4))
        with new_source.open("ab") as output:
            output.write(b"ensure this fixture has a different file size")

        completed = self.finish()
        self.assertEqual(completed["counts"]["imported"], 1)
        self.assertTrue(any("unsupported metadata version" in issue["error"] for issue in completed["issues"]))
        self.assertEqual(len(self.managed()), 2)
        self.assertEqual(library.read_sidecar(str(sidecar)), original)

    def test_overlap_destination_ownership_and_preview_guard(self):
        for path in (self.cfg.root, self.cfg.roots[0].path, str(self.base), self.cfg.app_dir):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.manager.start(path)
        self.photo()
        self.preflight()
        other = application.App(self.cfg)
        self.addCleanup(other.close)
        other.index.scan()
        with self.assertRaises(import_service.ImportBusy):
            other.imports.start(str(self.source))
        manifest = self.manager._path().read_bytes()
        observer = application.App(self.cfg)
        observer.imports.status()
        observer.close()
        self.assertEqual(self.manager._path().read_bytes(), manifest)
        self.manager.cancel(self.manager.status()["id"])
        self.assertEqual(self.manager.status()["state"], "cancelled")
        other.imports.start(str(self.source))
        wait(other.imports, "preflight")
        other.imports.cancel(other.imports.status()["id"])
        preview = application.App(config.for_folder(str(self.source), app_dir=str(self.base / "preview-app")))
        self.addCleanup(preview.close)
        with self.assertRaises(application.Forbidden):
            preview.start_import(str(self.source))
        self.assertIsNone(preview._imports)

    def test_cancel_at_preference_commits_nothing_and_prevents_repeat_confirmation(self):
        path = self.photo("one.jpg")
        shutil.copy2(path, self.source / "two.jpg")
        planned = self.plan()
        self.manager.cancel(planned["id"])
        self.assertEqual(self.manager.status()["state"], "cancelled")
        self.assertEqual(self.managed(), [])
        with self.assertRaises(ValueError):
            self.manager.proceed(planned["id"], prefer="existing")

    def test_source_and_destination_changes_after_planning_are_not_overwritten(self):
        source = self.photo()
        self.finish()
        media, = self.managed()
        planned = self.plan()
        data_path = media.with_suffix(".json")
        data = library.read_sidecar(str(data_path))
        data["title"] = "External edit"
        write_json(str(data_path), data)
        external = data_path.read_bytes()
        self.manager.proceed(planned["id"], prefer="incoming")
        completed = wait(self.manager, "completed")
        self.assertEqual(completed["counts"]["needs_review"], 1)
        self.assertEqual(data_path.read_bytes(), external)
        planned = self.plan()
        source.write_bytes(b"changed while awaiting preference")
        self.manager.proceed(planned["id"], prefer="incoming")
        self.assertEqual(wait(self.manager, "completed")["counts"]["needs_review"], 1)
        self.assertEqual(data_path.read_bytes(), external)

    def test_destination_edit_while_inventory_decodes_metadata_is_not_overwritten(self):
        source = self.photo()
        write_json(str(source.with_suffix(".json")), {"title": "Inventory snapshot"})
        self.finish()
        media, = self.managed()
        sidecar = media.with_suffix(".json")
        write_json(str(source.with_suffix(".json")), {"title": "Incoming"})
        loads = json.loads
        external = None

        def edit_after_decode(*args, **kwargs):
            nonlocal external
            data = loads(*args, **kwargs)
            if external is None and isinstance(data, dict) and data.get("title") == "Inventory snapshot":
                external = json.dumps({**data, "title": "Newer destination edit"}).encode("utf-8")
                sidecar.write_bytes(external)
            return data

        with mock.patch.object(import_service.json, "loads", side_effect=edit_after_decode):
            planned = self.plan()
        self.assertIsNotNone(external)
        self.manager.proceed(planned["id"], prefer="existing")
        completed = wait(self.manager, "completed")
        self.assertEqual(completed["counts"]["needs_review"], 1)
        self.assertEqual(sidecar.read_bytes(), external)

    def test_failed_pair_publication_rolls_back_owned_media_and_keeps_source(self):
        source = self.photo()
        before = source.read_bytes()
        save = self.manager._save_operation
        failed = False

        def fail_sidecar(operation):
            nonlocal failed
            save(operation)
            if not failed and operation["state"] == "intent" and operation["sidecar"] in operation["created"]:
                failed = True
                raise OSError("disk full writing metadata")

        self.preflight()
        with mock.patch.object(self.manager, "_save_operation", side_effect=fail_sidecar):
            self.manager.proceed(self.manager.status()["id"])
            completed = wait(self.manager, "completed")
        self.assertEqual(completed["counts"]["failed"], 1)
        self.assertEqual(self.managed(), [])
        self.assertEqual(list(Path(self.cfg.roots[0].path).rglob("*.json")), [])
        self.assertEqual(source.read_bytes(), before)

    def test_source_change_during_copy_rolls_back_and_missing_destination_is_not_recreated(self):
        source = self.photo()
        self.preflight()
        copy_file = shutil.copyfileobj
        changed = False

        def mutate_after_copy(original, destination, length=0):
            nonlocal changed
            copy_file(original, destination, length)
            if not changed and getattr(original, "name", None) == str(source):
                changed = True
                source.write_bytes(b"externally changed source")

        with mock.patch.object(import_service.shutil, "copyfileobj", side_effect=mutate_after_copy):
            self.manager.proceed(self.manager.status()["id"])
            result = wait(self.manager, "completed")
        self.assertEqual(result["counts"]["needs_review"], 1)
        self.assertEqual(self.managed(), [])
        self.assertEqual(source.read_bytes(), b"externally changed source")

        write_jpeg(str(source), "2017:01:15 09:28:36", offset="+09:00")
        self.preflight()
        media = Path(self.cfg.roots[0].path)
        media.rename(media.with_name("OfflineMedia"))
        self.manager.proceed(self.manager.status()["id"])
        failed = wait(self.manager, "failed")
        self.assertIn("unavailable", failed["issues"][-1]["error"])
        self.assertFalse(media.exists())

    def test_committed_but_unacknowledged_job_recovers_after_restart_without_reimport(self):
        self.photo()
        self.preflight()
        with mock.patch.object(self.manager, "_acknowledge", side_effect=OSError("simulated journal acknowledgement failure")):
            self.manager.proceed(self.manager.status()["id"])
            interrupted = wait(self.manager, "recovery_required")
        self.assertEqual(len(self.managed()), 1)
        self.assertTrue(self.manager._path("pending.json").exists())
        self.manager.close()
        restarted = application.App(self.cfg)
        self.addCleanup(restarted.close)
        restarted.index.scan()
        jobs = restarted.imports
        self.assertEqual(jobs.status()["state"], "interrupted")
        jobs.resume(interrupted["id"])
        result = wait(jobs, "completed")
        self.assertEqual(result["counts"]["imported"], 1)
        self.assertEqual(len(self.managed()), 1)
        self.assertFalse(jobs._path("pending.json").exists())
        self.assertEqual(len(restarted.index.items), 1)

    def test_partial_pair_crash_is_recovered_before_resume_and_does_not_duplicate_provenance(self):
        source = self.photo()
        self.preflight()
        save = self.manager._save_operation

        def crash_after_exclusive_creation(operation):
            save(operation)
            if operation["state"] == "intent" and operation["sidecar"] in operation["created"]:
                raise SystemExit("simulated abrupt process exit before metadata write")

        with mock.patch.object(self.manager, "_save_operation", side_effect=crash_after_exclusive_creation):
            self.manager.proceed(self.manager.status()["id"])
            pending = wait(self.manager, "recovery_required")
        self.assertEqual(len(self.managed()), 1)
        self.manager.close()
        restarted = application.App(self.cfg)
        self.addCleanup(restarted.close)
        restarted.index.scan()
        jobs = restarted.imports
        jobs.resume(pending["id"])
        completed = wait(jobs, "completed")
        self.assertEqual(completed["counts"]["imported"], 1)
        media, = self.managed()
        data = library.read_sidecar(str(media.with_suffix(".json")))
        self.assertEqual(len(data["import_info"]), 1)
        self.assertEqual(data["import_info"][0]["import_date"],
                         self.manager.job["event_time"].replace("+00:00", "Z"))
        self.assertEqual(media.read_bytes(), source.read_bytes())
        self.assertEqual(list(media.parent.glob(".import-*.tmp")), [])

    def test_recovery_preserves_in_place_edits_to_outputs_published_before_commit(self):
        self.photo()
        self.preflight()
        save = self.manager._save_operation

        def interrupted_commit(operation):
            if operation["state"] == "committed":
                raise SystemExit("simulated crash before commit was recorded")
            save(operation)

        with mock.patch.object(self.manager, "_save_operation", side_effect=interrupted_commit):
            self.manager.proceed(self.manager.status()["id"])
            interrupted = wait(self.manager, "recovery_required")
        media, = self.managed()
        sidecar = media.with_suffix(".json")
        original_identity = sidecar.stat().st_ino
        data = library.read_sidecar(str(sidecar))
        external = json.dumps({**data, "title": "External edit before recovery"}).encode("utf-8")
        sidecar.write_bytes(external)
        self.assertEqual(sidecar.stat().st_ino, original_identity)

        self.manager.resume(interrupted["id"])
        result = wait(self.manager, "recovery_required")
        self.assertTrue(any("published output was externally changed" in issue["error"] for issue in result["issues"]))
        self.assertEqual(sidecar.read_bytes(), external)
        self.assertEqual(self.managed(), [media])
        self.assertTrue(self.manager._path("pending.json").exists())

    def test_interrupted_duplicate_relocation_recovery_keeps_canonical_id_history_and_collection_json(self):
        source = self.photo()
        self.finish()
        media, = self.managed()
        identity = library.read_sidecar(str(media.with_suffix(".json")))["id"]
        collection = Path(self.cfg.collections_dir, "trip.json")
        write_json(str(collection), {"id": "trip", "name": "Trip", "items": [identity]})
        before = collection.read_bytes()
        write_json(str(source.with_suffix(".json")), {"date_source": "manual",
                    "date_taken": "2016-12-31T23:59:59+09:00"})
        planned = self.plan()
        with mock.patch.object(self.manager, "_acknowledge", side_effect=OSError("lost acknowledgement after relocation")):
            self.manager.proceed(planned["id"], prefer="incoming", update_dates=True)
            wait(self.manager, "recovery_required")
        self.assertFalse(media.exists())
        self.manager.close()
        restarted = application.App(self.cfg)
        self.addCleanup(restarted.close)
        restarted.index.scan()
        jobs = restarted.imports
        jobs.resume(planned["id"])
        completed = wait(jobs, "completed")
        self.assertEqual(completed["counts"]["merged"], 1)
        moved, = self.managed()
        data = library.read_sidecar(str(moved.with_suffix(".json")))
        self.assertEqual(data["id"], identity)
        self.assertEqual(len(data["date_history"]), 1)
        self.assertEqual(collection.read_bytes(), before)
        self.assertEqual(restarted.index.resolve_ids([identity])[1], 0)

    def test_recovery_preserves_external_metadata_changes_instead_of_overwriting_them(self):
        self.photo()
        self.preflight()
        with mock.patch.object(self.manager, "_acknowledge", side_effect=OSError("lost acknowledgement")):
            self.manager.proceed(self.manager.status()["id"])
            pending = wait(self.manager, "recovery_required")
        media, = self.managed()
        path = media.with_suffix(".json")
        data = library.read_sidecar(str(path))
        data["title"] = "External edit after interruption"
        write_json(str(path), data)
        original = path.read_bytes()
        self.manager.resume(pending["id"])
        recovery = wait(self.manager, "recovery_required")
        self.assertIn("changed", recovery["issues"][-2]["error"] + recovery["issues"][-1]["error"])
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(self.manager._path("pending.json").exists())

    def test_legacy_provenance_and_heic_are_imported_without_rewriting_source_metadata(self):
        path = self.source / "phone.HEIC"
        exif = Image.Exif()
        exif[0x8769] = {0x9003: "2017:01:15 09:28:36", 0x9011: "+09:00"}
        Image.new("RGB", (32, 24), (10, 20, 30)).save(path, format="HEIF", exif=exif)
        source_meta = path.with_suffix(".json")
        write_json(str(source_meta), {"iphoto": {"asset_uuid": "keep-asset",
                   "original_filename": "phone.HEIC", "date_taken": "2017-01-15T00:28:36Z"},
                   "source_paths": ["old/phone.HEIC"], "previous_names": ["older.HEIC"]})
        before = source_meta.read_bytes()
        completed = self.finish()
        self.assertEqual(completed["counts"]["imported"], 1, completed)
        output, = list(Path(self.cfg.roots[0].path).rglob("*.heic"))
        data = library.read_sidecar(str(output.with_suffix(".json")))
        self.assertNotIn("iphoto", data)
        self.assertNotIn("previous_names", data)
        self.assertEqual(media_metadata.source_metadata(data, "iphoto")["asset_uuid"], "keep-asset")
        self.assertEqual(source_meta.read_bytes(), before)
        self.assertEqual(output.read_bytes(), path.read_bytes())

    def test_case_insensitive_metadata_names_are_recognized_and_unrelated_json_is_reported(self):
        source = self.photo()
        write_json(str(self.source / "IMG_1234.JSON"), {"title": "Metadata with uppercase extension"})
        (self.source / "export.json").write_text("unrelated export data", encoding="utf-8")
        completed = self.finish()
        self.assertEqual(completed["counts"]["imported"], 1)
        self.assertEqual(completed["counts"]["skipped"], 1)
        media, = self.managed()
        data = library.read_sidecar(str(media.with_suffix(".json")))
        self.assertEqual(data["title"], "Metadata with uppercase extension")
        self.assertEqual(media.read_bytes(), source.read_bytes())

    def test_destination_collision_is_preserved_and_cancel_keeps_completed_items(self):
        self.photo("one.jpg")
        self.photo("two.jpg", colour=(2, 3, 4))
        preflight = self.preflight()
        committed = self.manager._acknowledge

        def cancel_after_first(operation):
            committed(operation)
            self.manager.cancelled.set()

        with mock.patch.object(self.manager, "_acknowledge", side_effect=cancel_after_first):
            self.manager.proceed(preflight["id"])
            result = wait(self.manager, "cancelled")
        self.assertEqual(result["counts"]["imported"], 1)
        self.assertEqual(len(self.managed()), 1)
        self.assertEqual(len(self.app.index.items), 1)
        self.assertEqual(len(list(self.source.glob("*.jpg"))), 2)

        self.preflight()
        self.manager.proceed(self.manager.status()["id"])
        planned = wait(self.manager, "awaiting_preference")
        new_row = next(row for row in self.manager.job["rows"] if not row.get("duplicate"))
        collision = Path(new_row["path"])
        collision.parent.mkdir(parents=True, exist_ok=True)
        collision.write_bytes(b"other application's file")
        self.manager.proceed(planned["id"], prefer="existing")
        result = wait(self.manager, "completed")
        self.assertEqual(result["counts"]["needs_review"], 1)
        self.assertEqual(collision.read_bytes(), b"other application's file")
        self.assertFalse(collision.with_suffix(".json").exists())

    def test_unverified_lineage_never_merges_different_media_types(self):
        self.photo()
        self.finish()
        media, = self.managed()
        data = library.read_sidecar(str(media.with_suffix(".json")))
        data["id"] = "1111111111111111"
        data["type"] = "video"
        # A claimed conversion is not enough; the actual current digest still differs.
        original_digest = library.photo_id.file_digest(str(self.source / "IMG_1234.JPG"))
        data["converted_from"] = {"file": "original.mov", "sha256": original_digest}
        data["file"] = media.with_suffix(".mp4").name
        video = media.with_suffix(".mp4")
        media.rename(video)
        video.write_bytes(b"unverified converted bytes")
        write_json(str(video.with_suffix(".json")), data)
        # Differing types must not be used to merge an unrelated image.
        result = self.finish()
        self.assertEqual(result["counts"]["needs_review"], 1)
        self.assertEqual(library.read_sidecar(str(video.with_suffix(".json"))), data)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_video_conversion_validates_output_and_reimport_uses_output_bound_proof(self):
        path = self.source / "clip.avi"
        subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                        "testsrc=duration=1:size=32x32:rate=5", "-c:v", "mjpeg", "-pix_fmt", "yuvj420p",
                        "-metadata", "creation_time=2017-01-15T09:28:36", str(path)], check=True, capture_output=True)
        write_json(str(path.with_suffix(".json")),
                   {"date_taken": "2017-01-15T09:28:36", "date_source": "manual", "type": "video"})
        before = path.read_bytes()
        completed = self.finish()
        self.assertEqual(completed["counts"]["imported"], 1, completed)
        media, = list(Path(self.cfg.roots[0].path).rglob("*.mp4"))
        data = library.read_sidecar(str(media.with_suffix(".json")))
        self.assertEqual(data["converted_from"]["sha256"], library.photo_id.file_digest(str(path)))
        self.assertEqual(data["id"], library.photo_id.photo_id(library.photo_id.file_digest(str(media))))
        self.assertEqual(data["date_taken"], "2017-01-15T09:28:36")
        self.assertEqual(path.read_bytes(), before)
        reimport = self.finish()
        self.assertEqual(reimport["counts"]["merged"], 1, reimport)
        self.assertEqual(len(list(Path(self.cfg.roots[0].path).rglob("*.mp4"))), 1)

    def fake_osxphotos(self, mode="ok"):
        """An osxphotos stand-in that exports one generated photo with a template-shaped sidecar."""
        fixture = self.base / "photos-fixture.jpg"
        write_jpeg(str(fixture), "2017:01:15 09:28:36", offset="+09:00")
        script = self.base / "osxphotos"
        script.write_text("#!%s\n" % sys.executable + """
import json, os, shutil, sys, time
args = sys.argv[1:]
with open(%r, "a", encoding="utf-8") as calls:
    calls.write(json.dumps(args) + "\\n")
mode = open(%r, encoding="utf-8").read().strip()
if mode == "denied":
    print("Error: Operation not permitted")
    sys.exit(1)
print("Exporting 1 photos to " + args[1] + "...", flush=True)
if mode == "slow":
    time.sleep(60)
folder = os.path.join(args[1], "2017", "01")
os.makedirs(folder, exist_ok=True)
target = os.path.join(folder, "IMG_0001.jpg")
shutil.copy2(%r, target)
with open(target + ".json", "w", encoding="utf-8") as sidecar:
    json.dump({"title": "Beach", "description": "", "tags": ["holiday"], "people": ["Ann"],
               "date_taken": "2017-01-15T09:28:36+09:00", "date_source": "iphoto",
               "date_timezone_source": "iphoto",
               "iphoto": {"asset_uuid": "ABC-123", "original_filename": "IMG_0001.JPG",
                          "date_taken": "2017-01-15T09:28:36+09:00"}}, sidecar)
print("Exporting IMG_0001.JPG (IMG_0001.jpg) (1/1)", flush=True)
with open(os.path.join(folder, "IMG_0002.jpg.json"), "w", encoding="utf-8") as orphan:
    json.dump({"title": "Missing original"}, orphan)
print("Processed: 1 photo, exported: 1, missing: 1, error: 0", flush=True)
""" % (str(self.base / "osxphotos-calls.txt"), str(self.base / "osxphotos-mode"), str(fixture)), encoding="utf-8")
        script.chmod(0o755)
        (self.base / "osxphotos-mode").write_text(mode, encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"OSXPHOTOS": str(script)})
        patch.start()
        self.addCleanup(patch.stop)
        photos = self.base / "Photos Library.photoslibrary"
        photos.mkdir(exist_ok=True)
        return photos

    @unittest.skipUnless(sys.platform == "darwin", "Apple Photos export runs only on macOS")
    def test_apple_photos_library_exports_to_job_staging_then_imports_and_discards_staging(self):
        photos = self.fake_osxphotos()
        started = self.manager.start(str(photos))
        self.assertEqual(started["origin"], {"kind": "apple_photos", "library": str(photos)})
        preflight = wait(self.manager, "preflight")
        self.assertEqual(preflight["preflight"]["supported"], 1)
        self.assertEqual(preflight["preflight"]["unsupported"], 0)
        self.assertEqual([issue["kind"] for issue in preflight["issues"]], ["warning"])
        self.assertIn("1 items could not be exported", preflight["issues"][0]["error"])
        self.assertEqual(preflight["issues"][0]["file"], str(photos))
        args = json.loads((self.base / "osxphotos-calls.txt").read_text(encoding="utf-8"))
        self.assertEqual(args[args.index("--library") + 1], str(photos))
        self.assertTrue(args[args.index("--exportdb") + 1].startswith(str(self.manager._path().parent)))
        self.manager._issue(Path(preflight["source"], "2017", "01", "IMG_0001.jpg"), "needs_review", "check")
        self.assertEqual(self.manager.job["issues"].pop()["file"],
                         "Apple Photos: " + os.path.join("2017", "01", "IMG_0001.jpg"))
        self.manager.proceed(preflight["id"])
        completed = wait(self.manager, "completed")
        self.assertEqual(completed["counts"]["imported"], 1, completed)
        media, = self.managed()
        self.assertTrue(media.name.startswith("20170115-092836."))
        data = library.read_sidecar(str(media.with_suffix(".json")))
        self.assertEqual((data["title"], data["tags"], data["people"]), ("Beach", ["holiday"], ["Ann"]))
        self.assertEqual(data["date_taken"], "2017-01-15T09:28:36+09:00")
        self.assertIn("iphoto", [record["source"] for record in data["import_info"]])
        self.assertFalse((self.manager._path().parent / import_service.PHOTOS_STAGING).exists())
        self.assertIn("Processed: 1 photo", self.manager._path("photos-export.log").read_text(encoding="utf-8"))
        self.assertEqual(list(photos.iterdir()), [])

    @unittest.skipUnless(sys.platform == "darwin", "Apple Photos export runs only on macOS")
    def test_apple_photos_rejects_inner_folders_missing_tool_and_reports_permissions(self):
        photos = self.fake_osxphotos("denied")
        inner = photos / "originals"
        inner.mkdir()
        with self.assertRaisesRegex(ValueError, "inside an Apple Photos library"):
            self.manager.start(str(inner))
        with mock.patch.dict(os.environ, {"OSXPHOTOS": str(self.base / "missing")}):
            with self.assertRaisesRegex(ValueError, "requires osxphotos.*uv tool install"):
                self.manager.start(str(photos))
        self.manager.start(str(photos))
        failed = None
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            failed = self.manager.status()
            if failed["state"] == "failed":
                break
            time.sleep(0.01)
        self.assertEqual(failed["state"], "failed")
        self.assertIn("Full Disk Access", json.dumps(failed))

    @unittest.skipUnless(sys.platform == "darwin", "Apple Photos export runs only on macOS")
    def test_apple_photos_cancel_stops_export_and_restart_resumes_it(self):
        photos = self.fake_osxphotos("slow")
        started = self.manager.start(str(photos))
        deadline = time.monotonic() + 30
        while "Exporting" not in self.manager._path("photos-export.log").read_text(encoding="utf-8") \
                if self.manager._path("photos-export.log").exists() else True:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        began = time.monotonic()
        self.manager.close()
        self.assertLess(time.monotonic() - began, 15)
        (self.base / "osxphotos-mode").write_text("ok", encoding="utf-8")
        restarted = application.App(self.cfg)
        self.addCleanup(restarted.close)
        restarted.index.scan()
        jobs = restarted.imports
        self.assertEqual(jobs.status()["state"], "interrupted")
        jobs.resume(started["id"])
        self.assertEqual(wait(jobs, "preflight")["preflight"]["supported"], 1)
        self.assertEqual(len((self.base / "osxphotos-calls.txt").read_text(encoding="utf-8").splitlines()), 2)
        jobs.cancel(started["id"])
        self.assertFalse((jobs._path().parent / import_service.PHOTOS_STAGING).exists())

    def test_nested_photos_library_in_ordinary_source_is_skipped(self):
        self.photo()
        nested = self.source / "Old.photoslibrary" / "originals"
        nested.mkdir(parents=True)
        write_jpeg(str(nested / "inner.jpg"), "2018:01:01 00:00:00", colour=(9, 9, 9))
        preflight = self.preflight()
        self.assertEqual(preflight["preflight"]["supported"], 1)
        self.assertTrue(any("Apple Photos library skipped" in issue["error"] for issue in preflight["issues"]))


class ImportApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        patch = mock.patch.object(import_service, "LOCK_DIRECTORY", base / "locks")
        patch.start()
        self.addCleanup(patch.stop)
        root = base / "library"
        root.mkdir()
        self.cfg = config.load(str(base / "app" / "config.json"), str(root))
        self.source = base / "source"
        self.source.mkdir()
        write_jpeg(str(self.source / "image.jpg"), "2017:01:15 09:28:36", offset="+09:00")
        self.httpd = server.make_server(self.cfg, port=0)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        deadline = time.monotonic() + 10
        while self.get("/api/status")[1]["state"] != "ready":
            if time.monotonic() > deadline:
                self.fail("server scan did not finish")
            time.sleep(.01)

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)

    def get(self, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.url + path, data=data,
                                         headers=headers if headers is not None else {"X-Viewer": "1", "Origin": self.url})
        try:
            response = urllib.request.urlopen(request, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def test_api_import_from_empty_grid_is_persistent_and_requires_copy_confirmation(self):
        status = self.get("/api/status")[1]
        self.assertTrue(status["capabilities"]["import"])
        authorization = self.get("/api/import")[1]
        self.assertIsNone(authorization["job"])
        token = authorization["token"]
        code, result = self.get("/api/import", {"source": str(self.source), "token": token})
        self.assertEqual(code, 202, result)
        identity = result["id"]
        preflight = wait(self.httpd.app.imports, "preflight")
        self.assertEqual(self.get("/api/import/" + identity)[1]["state"], "preflight")
        self.assertEqual(self.get("/api/import", {"source": str(self.source), "token": token})[0], 409)
        self.assertEqual(list(Path(self.cfg.roots[0].path).rglob("*.jpg")), [])
        self.assertEqual(self.get("/api/import/%s/continue" % identity, {"token": token})[0], 200)
        completed = wait(self.httpd.app.imports, "completed")
        self.assertEqual(completed["counts"]["imported"], 1)
        self.assertEqual(self.get("/api/index")[1]["items"][0][1], "2017-01-15T09:28:36+09:00")
        self.assertEqual(self.get("/api/import")[1]["job"]["id"], identity)
        self.assertTrue((self.source / "image.jpg").is_file())
        self.assertEqual(preflight["preflight"]["supported"], 1)

    def test_tokens_origin_protection_and_preview_reject_import_before_reading_sources(self):
        for headers, body in (
            ({}, {"token": "invalid"}),
            ({"X-Viewer": "1"}, {"token": "invalid"}),
            ({"X-Viewer": "1", "Origin": "http://example.test"}, {}),
        ):
            with self.subTest(headers=headers):
                code, result = self.get("/api/import", {"source": str(self.source), **body}, headers)
                self.assertEqual(code, 403, result)
        self.assertIsNone(self.httpd.app._imports.status() if self.httpd.app._imports else None)
        self.httpd.app.cfg.folder = str(self.source)
        self.assertEqual(self.get("/api/import")[0], 403)
        with mock.patch.object(import_service.ImportJobs, "start", side_effect=AssertionError("imported in Preview")):
            self.assertEqual(self.get("/api/import", {"source": str(self.source)})[0], 403)


if __name__ == "__main__":
    unittest.main()
