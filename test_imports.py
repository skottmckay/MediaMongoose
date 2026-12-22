import json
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
import normalize_dates  # noqa: E402
from test_library import IndexTestCase, write_jpeg  # noqa: E402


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


class DateCleanupTests(IndexTestCase):
    def fixture(self, rel="2017/01/20170115-002836.photo.jpg", current="2017-01-15T00:28:36",
                embedded="2017:01:15 09:28:36", offset=None, **extra):
        path = os.path.join(self.root, *rel.split("/"))
        write_jpeg(path, embedded, offset=offset)
        sidecar = os.path.splitext(path)[0] + ".json"
        data = {"id": rel, "file": os.path.basename(path), "title": "Keep me",
                "date_taken": current, "date_source": "iphoto",
                "iphoto": {"date_taken": "2017-01-15T00:28:36.175454+00:00"}, **extra}
        library.write_json(sidecar, data)
        return path, sidecar

    def plan(self):
        return normalize_dates.make_plan(self.index.cfg.roots)

    def test_japan_local_utc_pair_dry_run_apply_backup_and_idempotence(self):
        path, sidecar = self.fixture(original_date_taken="2017-01-15T09:28:36")
        original = Path(sidecar).read_bytes()
        media = Path(path).read_bytes()
        stamp = os.stat(path).st_mtime_ns
        plan = self.plan()
        row, = plan["entries"]
        self.assertEqual(row["status"], "change")
        self.assertEqual(row["date"], "2017-01-15T09:28:36+09:00")
        self.assertEqual(row["timezone_source"], "matched_local_utc")
        self.assertEqual(Path(sidecar).read_bytes(), original)
        backup = os.path.join(self.tmp, "date-backup")
        self.assertEqual(normalize_dates.apply_plan(plan, self.index.cfg.roots, backup), 1)
        new_path = os.path.join(self.root, row["target_rel"])
        self.assertFalse(os.path.exists(path))
        self.assertEqual(Path(new_path).read_bytes(), media)
        self.assertEqual(os.stat(new_path).st_mtime_ns, stamp)
        updated = library.read_sidecar(os.path.join(self.root, row["target_sidecar_rel"]))
        self.assertEqual(updated["date_taken"], row["date"])
        self.assertEqual(updated["id"], json.loads(original)["id"])
        self.assertEqual(updated["iphoto"], json.loads(original)["iphoto"])
        self.assertEqual(Path(backup, "sidecars", "0", row["sidecar_rel"]).read_bytes(), original)
        self.assertEqual(json.loads(Path(backup, "journal.json").read_text())["state"], "complete")
        self.assertEqual(self.plan()["entries"][0]["status"], "unchanged")
        self.index.scan()
        self.assertEqual(self.index.items[0].date.isoformat(), row["date"])

    def test_migrated_provider_evidence_still_resolves_capture_timezone(self):
        _, sidecar = self.fixture(original_date_taken="2017-01-15T09:28:36")
        data = library.read_sidecar(sidecar)
        data["import_info"] = [{"source": "iphoto", "metadata": data.pop("iphoto")}]
        data["metadata_version"] = 1
        library.write_json(sidecar, data)
        row, = self.plan()["entries"]
        self.assertEqual(row["status"], "change")
        self.assertEqual(row["date"], "2017-01-15T09:28:36+09:00")
        self.assertEqual(row["timezone_source"], "matched_local_utc")

    def test_midnight_month_relocation_and_unorganized_prefix_rules(self):
        old, _ = self.fixture("2017/01/20170101-003000.id.jpg", "2017-01-01T00:30:00",
                              "2016:12:31 17:30:00", offset="-07:00",
                              iphoto={"date_taken": "2017-01-01T00:30:00+00:00"})
        other, _ = self.fixture("holiday/IMG_1.jpg")
        plan = self.plan()
        rows = {row["rel"]: row for row in plan["entries"]}
        organized = rows[os.path.relpath(old, self.root)]
        self.assertEqual(organized["target_rel"], os.path.join("2016", "12", "20161231-173000.id.jpg"))
        unorganized = rows[os.path.relpath(other, self.root)]
        self.assertEqual(unorganized["target_rel"], os.path.join("holiday", "IMG_1.jpg"))
        self.assertEqual(normalize_dates.apply_plan(plan, self.index.cfg.roots,
                                                   os.path.join(self.tmp, "backup")), 2)
        self.assertTrue(Path(self.root, "holiday", "IMG_1.jpg").exists())

    def test_manual_and_large_legacy_corrections_are_protected(self):
        cases = [
            ("manual-small.jpg", "2017-01-15T09:29:36", "manual", "protected_manual"),
            ("legacy-large.jpg", "2017-01-17T09:28:37", "sidecar", "protected_legacy"),
            ("legacy-boundary.jpg", "2017-01-17T09:28:36", "sidecar", "change"),
        ]
        for name, date, source, _ in cases:
            self.fixture(name, date, date_source=source)
        rows = {row["rel"]: row for row in self.plan()["entries"]}
        for name, _, _, status in cases:
            self.assertEqual(rows[name]["status"], status)

    def test_disagreeing_offsets_original_clocks_and_missing_zone_are_unresolved(self):
        cases = [
            ("offset.jpg", {"offset": "+10:00"}),
            ("original.jpg", {"original_date_taken": "2017-01-15T08:28:36"}),
            ("no-pair.jpg", {"iphoto": {}}),
        ]
        for name, values in cases:
            self.fixture(name, **values)
        for row in self.plan()["entries"]:
            self.assertEqual(row["status"], "unresolved", row)

    def test_preserve_unknown_local_clock_when_no_offset_evidence_exists(self):
        self.fixture("unknown.jpg", current="2017-01-15T09:28:36", iphoto={})
        row, = self.plan()["entries"]
        self.assertEqual(row["status"], "unchanged")
        self.assertEqual(row["date"], "2017-01-15T09:28:36")

    def test_small_clock_differences_prefer_embedded_and_match_utc_offset(self):
        self.fixture("small.jpg", original_date_taken="2017-01-15T09:32:35",
                     iphoto={"date_taken": "2017-01-15T00:32:35+00:00"})
        self.fixture("boundary.jpg", original_date_taken="2017-01-15T09:33:36")
        self.fixture("pair-boundary.jpg", iphoto={"date_taken": "2017-01-15T00:33:36+00:00"})
        self.fixture("unknown-small.jpg", current="2017-01-15T09:32:35", iphoto={})
        rows = {row["rel"]: row for row in self.plan()["entries"]}
        self.assertEqual(rows["small.jpg"]["date"], "2017-01-15T09:28:36+09:00")
        self.assertEqual(rows["small.jpg"]["source"], "exif")
        self.assertEqual(rows["small.jpg"]["timezone_source"], "matched_local_utc")
        self.assertEqual(rows["small.jpg"]["status"], "change")
        self.assertEqual(rows["boundary.jpg"]["status"], "unresolved")
        self.assertEqual(rows["pair-boundary.jpg"]["status"], "unresolved")
        self.assertEqual(rows["unknown-small.jpg"]["date"], "2017-01-15T09:28:36")
        self.assertEqual(rows["unknown-small.jpg"]["status"], "change")

    def test_small_instant_differences_prefer_embedded_offset_then_apple_source(self):
        data = {"date_taken": "2017-01-15T00:28:36", "date_source": "video",
                "iphoto": {"date_taken": "2017-01-15T00:30:36+00:00"}}
        probe = {"tags": {"creation_time": "2017-01-15T00:32:36Z",
                          "com.apple.quicktime.creationdate": "2017-01-15T09:28:36+09:00"}}
        with mock.patch.object(normalize_dates.metadata, "probe_video", return_value=probe):
            result = normalize_dates.choose_date(data, "clip.mov", "video", "ffprobe")
        self.assertEqual(result["date"], "2017-01-15T09:28:36+09:00")
        self.assertEqual(result["timezone_source"], "embedded")
        probe["tags"]["creation_time"] = "2017-01-15T00:35:36Z"
        with mock.patch.object(normalize_dates.metadata, "probe_video", return_value=probe):
            result = normalize_dates.choose_date(data, "clip.mov", "video", "ffprobe")
        self.assertEqual(result["date"], "2017-01-15T09:28:36+09:00")
        self.assertEqual(result["ignored_container_date"], "2017-01-15T00:35:36+00:00")
        probe["tags"]["creation_time"] = "2017-01-15T00:30:36Z"
        probe["tags"]["com.apple.quicktime.creationdate"] = "2017-01-15T09:25:36+09:00"
        with mock.patch.object(normalize_dates.metadata, "probe_video", return_value=probe):
            result = normalize_dates.choose_date(data, "clip.mov", "video", "ffprobe")
        self.assertEqual(result["status"], "unresolved")
        self.assertEqual(result["reason"], "embedded offset and source instant disagree")

    def test_agreeing_apple_capture_sources_override_later_container_creation_only(self):
        data = {"date_taken": "2025-01-21T01:52:57", "date_source": "iphoto",
                "original_date_taken": "2025-01-21T11:52:57",
                "iphoto": {"date_taken": "2025-01-21T01:52:57+00:00"}}
        probe = {"tags": {"creation_time": "2026-11-27T02:01:53Z",
                          "com.apple.quicktime.creationdate": "2025-01-21T11:52:57+10:00"}}
        with mock.patch.object(normalize_dates.metadata, "probe_video", return_value=probe):
            result = normalize_dates.choose_date(data, "clip.mp4", "video", "ffprobe")
        self.assertEqual(result["date"], "2025-01-21T11:52:57+10:00")
        self.assertEqual(result["source"], "video")
        self.assertEqual(result["timezone_source"], "embedded")
        self.assertEqual(result["ignored_container_date"], "2026-11-27T02:01:53+00:00")
        for capture in (None, "2025-01-21T11:52:57", "2025-01-21T10:52:57+10:00",
                        "2025-01-21T11:57:57+10:00"):
            with self.subTest(capture=capture):
                probe["tags"]["com.apple.quicktime.creationdate"] = capture
                with mock.patch.object(normalize_dates.metadata, "probe_video", return_value=probe):
                    result = normalize_dates.choose_date(data, "clip.mp4", "video", "ffprobe")
                self.assertEqual(result["status"], "unresolved")
                self.assertNotIn("ignored_container_date", result)
        probe["tags"]["com.apple.quicktime.creationdate"] = "2025-01-21T11:52:57+10:00"
        del data["iphoto"]
        with mock.patch.object(normalize_dates.metadata, "probe_video", return_value=probe):
            result = normalize_dates.choose_date(data, "clip.mp4", "video", "ffprobe")
        self.assertEqual(result["status"], "unresolved")
        self.assertNotIn("ignored_container_date", result)

    def test_later_container_creation_is_audited_in_plan_and_apply_keeps_video_bytes(self):
        path, sidecar = self.fixture("clip.mp4", "2025-01-21T01:52:57",
                                    original_date_taken="2025-01-21T11:52:57",
                                    iphoto={"date_taken": "2025-01-21T01:52:57+00:00"})
        before = Path(path).read_bytes()
        probe = {"tags": {"creation_time": "2026-11-27T02:01:53Z",
                          "com.apple.quicktime.creationdate": "2025-01-21T11:52:57+10:00"}}
        with mock.patch.object(normalize_dates.metadata, "probe_video", return_value=probe):
            plan = self.plan()
            row, = plan["entries"]
            self.assertEqual(row["status"], "change")
            self.assertEqual(row["ignored_container_date"], "2026-11-27T02:01:53+00:00")
            self.assertEqual(normalize_dates.apply_plan(plan, self.index.cfg.roots,
                                                       os.path.join(self.tmp, "backup")), 1)
        self.assertEqual(Path(path).read_bytes(), before)
        self.assertEqual(library.read_sidecar(sidecar)["date_taken"], "2025-01-21T11:52:57+10:00")

    def test_refresh_resolves_small_differences_preserves_decisions_and_backs_up_plan(self):
        self.fixture("small.jpg", original_date_taken="2017-01-15T09:29:36")
        self.fixture("manual.jpg", current="2017-01-15T09:29:36", date_source="manual")
        with mock.patch.object(normalize_dates, "SMALL_DIFFERENCE_SECONDS", 3):
            previous = self.plan()
        self.assertEqual(previous["entries"][1]["status"], "unresolved")
        plan_path = os.path.join(self.tmp, "plan.json")
        library.write_json(plan_path, previous)
        original = Path(plan_path).read_bytes()
        result = subprocess.run([sys.executable, "normalize_dates.py", "--root", self.root, "--plan", plan_path,
                                 "--refresh"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Moved out of unresolved: 1", result.stdout)
        self.assertEqual(Path(plan_path + ".before-refresh").read_bytes(), original)
        refreshed = json.loads(Path(plan_path).read_text())
        self.assertEqual(refreshed["entries"][0], previous["entries"][0])
        self.assertEqual(refreshed["entries"][1]["status"], "change")
        self.assertEqual(refreshed["entries"][1]["date"], "2017-01-15T09:28:36+09:00")
        for row in previous["entries"]:
            self.assertTrue(os.path.exists(os.path.join(self.root, row["rel"])))
        self.assertEqual(normalize_dates.apply_plan(refreshed, self.index.cfg.roots,
                                                   os.path.join(self.tmp, "backup")), 1)

    def test_online_only_media_and_sidecars_are_not_opened(self):
        path, sidecar = self.fixture()
        with mock.patch.object(library, "is_local", side_effect=lambda p: p != path):
            with mock.patch.object(normalize_dates.Image, "open", side_effect=AssertionError("download")):
                row, = self.plan()["entries"]
        self.assertEqual(row["status"], "online_only")
        with mock.patch.object(library, "is_local", side_effect=lambda p: p != sidecar):
            with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("download")):
                row, = self.plan()["entries"]
        self.assertEqual(row["status"], "online_only")

    def test_stale_plan_and_destination_collision_fail_before_any_changes(self):
        path, sidecar = self.fixture()
        plan = self.plan()
        original = Path(sidecar).read_bytes()
        data = json.loads(original)
        data["title"] = "Changed since plan"
        library.write_json(sidecar, data)
        with self.assertRaisesRegex(ValueError, "source changed"):
            normalize_dates.apply_plan(plan, self.index.cfg.roots, os.path.join(self.tmp, "backup"))
        self.assertTrue(os.path.isfile(path))
        self.assertFalse(Path(self.tmp, "backup").exists())
        Path(sidecar).write_bytes(original)
        row = plan["entries"][0]
        target = Path(self.root, row["target_rel"])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"another photo")
        with self.assertRaisesRegex(ValueError, "already exists"):
            normalize_dates.apply_plan(plan, self.index.cfg.roots, os.path.join(self.tmp, "backup"))
        self.assertEqual(target.read_bytes(), b"another photo")
        self.assertEqual(Path(sidecar).read_bytes(), original)

    def test_failed_second_item_restores_first_item_and_original_sidecar_bytes(self):
        originals = [self.fixture("a.jpg"), self.fixture("b.jpg")]
        before = {p: Path(p).read_bytes() for pair in originals for p in pair}
        plan = self.plan()
        save = normalize_dates.application.App.change_date
        count = 0

        def fail_second(app, *args, **kwargs):
            nonlocal count
            count += 1
            if count >= 2:
                raise PermissionError("second photo is in use")
            return save(app, *args, **kwargs)

        backup = os.path.join(self.tmp, "backup")
        with mock.patch.object(normalize_dates.application.App, "change_date", fail_second):
            with self.assertRaisesRegex(PermissionError, "second photo"):
                normalize_dates.apply_plan(plan, self.index.cfg.roots, backup)
        self.assertEqual({p: Path(p).read_bytes() for p in before}, before)
        self.assertEqual(json.loads(Path(backup, "journal.json").read_text())["state"], "rolled_back")

    def test_transient_permission_failure_retries_only_after_verified_rollback(self):
        path, sidecar = self.fixture()
        plan = self.plan()
        move = normalize_dates.application.App._move_date_file
        attempts = 0

        def fail_once(source, target):
            nonlocal attempts
            if source == sidecar:
                attempts += 1
                if attempts == 1:
                    raise PermissionError("OneDrive temporarily has the sidecar open")
            return move(source, target)

        with mock.patch.object(normalize_dates.application.App, "_move_date_file", side_effect=fail_once):
            self.assertEqual(normalize_dates.apply_plan(plan, self.index.cfg.roots,
                                                       os.path.join(self.tmp, "backup")), 1)
        self.assertEqual(attempts, 2)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(library.read_sidecar(os.path.join(self.root, plan["entries"][0]["target_sidecar_rel"]))[
            "date_taken"], plan["entries"][0]["date"])

    def test_transient_journal_permission_failure_does_not_roll_back_completed_media(self):
        path, sidecar = self.fixture()
        plan = self.plan()
        backup = os.path.join(self.tmp, "backup")
        write = normalize_dates.write_json
        failed = False

        def fail_once(target, data):
            nonlocal failed
            if target.endswith("journal.json") and data["completed"] and not failed:
                failed = True
                raise PermissionError("journal is temporarily open")
            return write(target, data)

        with mock.patch.object(normalize_dates, "write_json", side_effect=fail_once):
            self.assertEqual(normalize_dates.apply_plan(plan, self.index.cfg.roots, backup), 1)
        self.assertTrue(failed)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(json.loads(Path(backup, "journal.json").read_bytes())["state"], "complete")

    def test_duplicate_targets_and_tampered_plan_cannot_write_outside_root(self):
        self.fixture()
        plan = self.plan()
        plan["entries"][0]["target_rel"] = os.path.join("..", "outside.jpg")
        with self.assertRaisesRegex(ValueError, "leaves"):
            normalize_dates.apply_plan(plan, self.index.cfg.roots, os.path.join(self.tmp, "backup"))
        with self.assertRaisesRegex(ValueError, "outside media roots"):
            normalize_dates._outside_roots(os.path.join(self.root, "plan.json"), self.index.cfg.roots)

    def test_two_proposals_to_the_same_destination_are_reported_not_applied(self):
        self.fixture("2017/01/20170115-002836.id.jpg")
        self.fixture("2017/01/20170115-003000.id.jpg")
        for row in self.plan()["entries"]:
            self.assertEqual(row["status"], "unresolved")
            self.assertIn("share a destination", row["reason"])

    def test_cli_plan_is_non_destructive_and_apply_requires_reviewed_unchanged_plan(self):
        path, sidecar = self.fixture()
        before = Path(sidecar).read_bytes()
        plan = os.path.join(self.tmp, "plan.json")
        backup = os.path.join(self.tmp, "backup")
        result = subprocess.run([sys.executable, "normalize_dates.py", "--root", self.root, "--plan", plan],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Dry run", result.stdout)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(Path(sidecar).read_bytes(), before)
        result = subprocess.run([sys.executable, "normalize_dates.py", "--root", self.root, "--plan", plan,
                                 "--apply", "--backup-dir", backup], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Applied 1 corrections", result.stdout)

    def test_video_utc_without_capture_zone_is_not_automatically_shifted(self):
        data = {"date_taken": "2017-01-15T00:28:36", "date_source": "video"}
        probe = {"tags": {"creation_time": "2017-01-15T00:28:36Z"}}
        with mock.patch.object(normalize_dates.metadata, "probe_video", return_value=probe):
            result = normalize_dates.choose_date(data, "clip.mov", "video", "ffprobe")
        self.assertEqual(result["status"], "leave_as_is")
        probe["tags"]["com.apple.quicktime.creationdate"] = "2017-01-15T09:28:36+09:00"
        with mock.patch.object(normalize_dates.metadata, "probe_video", return_value=probe):
            result = normalize_dates.choose_date(data, "clip.mov", "video", "ffprobe")
        self.assertEqual(result["date"], "2017-01-15T09:28:36+09:00")

    def test_unknown_capture_local_time_is_left_as_is_in_plan_refresh_and_apply(self):
        path, sidecar = self.fixture("unknown.jpg", embedded=None)
        before = {p: Path(p).read_bytes() for p in (path, sidecar)}
        plan = self.plan()
        row, = plan["entries"]
        self.assertEqual(row["status"], "leave_as_is")
        self.assertEqual(row["reason"], "capture-local time unknown; GPS alone requires confirmation")
        self.assertNotIn("date", row)
        with mock.patch.object(normalize_dates, "choose_date", side_effect=AssertionError("reconsidered")):
            self.assertEqual(normalize_dates.make_plan(self.index.cfg.roots, plan), plan)
        self.assertEqual(normalize_dates.apply_plan(plan, self.index.cfg.roots,
                                                   os.path.join(self.tmp, "backup")), 0)
        self.assertEqual({p: Path(p).read_bytes() for p in before}, before)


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
