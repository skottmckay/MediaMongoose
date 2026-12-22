import copy
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import capture_dates
import collection_store
import config
import import_metadata as imports
import library
import library_layout
from json_files import write_json
from test_library import write_jpeg

DATE = "2017-01-15T09:28:36+09:00"
EVENT = "2026-12-22T13:00:00+10:00"
OLD_ID, NEW_ID = "0123456789abcdef", "fedcba9876543210"
DIGEST = hashlib.sha256(b"original media").hexdigest()


def item(identity=OLD_ID, **extra):
    return {"metadata_version": 1, "id": identity, "type": "image",
            "file": "20170115-092836.%s.jpg" % identity, "date_taken": DATE, "date_source": "sidecar",
            "import_info": [], **extra}


class CaptureDecisionTests(unittest.TestCase):
    def test_fresh_dates_and_approximate_suggestions_are_not_cleanup_defaults(self):
        unknown = capture_dates.choose_date({}, "image", embedded="2017-01-15T09:28:36", fresh=True)
        self.assertEqual(unknown["date"], "2017-01-15T09:28:36")
        self.assertIsNone(unknown["timezone_source"])
        self.assertEqual(capture_dates.choose_date({}, "image", embedded=DATE)["status"], "unresolved")
        fallback = {"date_taken": "2017-01-15T00:28:36Z", "date_source": "filename_utc"}
        review = capture_dates.choose_date(fallback, "image", fresh=True,
                                          suggestions=[("2017-01-01", "folder")])
        self.assertEqual(review["status"], "needs_review")
        self.assertEqual(review["suggestions"][0]["date"], "2017-01-15T00:28:36+00:00")
        self.assertEqual(review["suggestions"][1]["source"], "folder")
        resolved = capture_dates.choose_date(fallback, "image", embedded=DATE, fresh=True)
        self.assertEqual(resolved["date"], DATE)
        utc = capture_dates.choose_date({"date_taken": "2017-01-15T00:28:36Z"}, "image", fresh=True)
        self.assertEqual(utc["date"], "2017-01-15T00:28:36+00:00")
        gps_only = capture_dates.choose_date({"location": {"lat": 35, "lon": 139}}, "image", fresh=True)
        self.assertEqual(gps_only["status"], "needs_review")

    def test_tolerance_boundaries_and_manual_or_large_legacy_corrections(self):
        for seconds, expected in ((299, "candidate"), (300, "unresolved")):
            original = dt.datetime.fromisoformat(DATE).replace(tzinfo=None) + dt.timedelta(seconds=seconds)
            decision = capture_dates.choose_date(
                {"date_taken": DATE, "original_date_taken": original.isoformat()}, "image", embedded=DATE[:-6])
            self.assertEqual(decision["status"], expected)
        manual = capture_dates.choose_date({"date_taken": DATE, "date_source": "manual"}, "image",
                                          embedded="2006-01-01T00:00:00+09:00")
        self.assertEqual(manual["status"], "protected_manual")
        for seconds, expected in ((48 * 3600, "candidate"), (48 * 3600 + 1, "protected_legacy")):
            current = dt.datetime.fromisoformat(DATE) + dt.timedelta(seconds=seconds)
            decision = capture_dates.choose_date({"date_taken": current.isoformat()}, "image", embedded=DATE)
            self.assertEqual(decision["status"], expected)

    def test_all_provider_records_participate_and_conversion_container_dates_are_audited(self):
        data = {"import_info": [{"source": "iphoto", "metadata": {"date_taken": "2017-01-15T00:28:36Z"}}]}
        result = capture_dates.choose_date(data, "video", embedded=DATE, container="2026-11-27T02:01:53Z", fresh=True)
        self.assertEqual(result["date"], DATE)
        self.assertEqual(result["ignored_container_date"], "2026-11-27T02:01:53+00:00")
        data["import_info"].append({"source": "iphoto", "metadata": {"date_taken": "2017-01-16T00:28:36Z"}})
        result = capture_dates.choose_date(data, "video", embedded=DATE, fresh=True)
        self.assertEqual(result["status"], "unresolved")
        self.assertIn("sources disagree", result["reason"])
        data["import_info"] = [{"source": "iphoto", "metadata": {"date_taken": date}}
                               for date in ("2017-01-15T00:28:36Z", "2017-01-15T00:24:36Z",
                                            "2017-01-15T00:32:36Z")]
        self.assertEqual(capture_dates.choose_date(data, "video", embedded=DATE, fresh=True)["status"], "unresolved")
        result = capture_dates.choose_date({}, "video", container="2017-01-15T00:28:36Z", fresh=True)
        self.assertEqual(result["status"], "needs_review")


class MetadataMergeTests(unittest.TestCase):
    def test_batch_preference_fills_missing_fields_and_preserves_false_zero_whole_locations_and_inputs(self):
        old = item(title="Existing", description="", tags=["walk", "view"], people=["Alice"],
                   location={"lat": 0, "lon": 0, "source": "manual"}, place=None, favorite=True, rating=5,
                   rotation=90, source="panorama")
        new = item(NEW_ID, title="Incoming", description="Only incoming has this", tags="view, trip",
                   people=["Bob", "Alice"], location={"lat": 35, "lon": 139, "source": "exif"},
                   place="A place", favorite=False, rating=0, rotation=180, source="filesystem", custom={"keep": True})
        before = copy.deepcopy((old, new))
        for preference in ("existing", "incoming"):
            result = imports.merge_metadata(old, new, imports.MergePolicy(preference))
            merged = result["metadata"]
            self.assertEqual(merged["title"], old["title"] if preference == "existing" else new["title"])
            self.assertEqual(merged["description"], new["description"])
            self.assertEqual(merged["location"], old["location"] if preference == "existing" else new["location"])
            self.assertEqual(merged["place"], "A place")
            self.assertEqual((merged["favorite"], merged["rating"]), (True, 5) if preference == "existing" else (False, 0))
            self.assertEqual(merged["tags"], ["walk", "view", "trip"])
            self.assertEqual(merged["people"], ["Alice", "Bob"])
            self.assertEqual((merged["id"], merged["file"], merged["rotation"]), (old["id"], old["file"], 90))
            self.assertEqual(merged["source"], "panorama")
            self.assertEqual(merged["custom"], {"keep": True})
            self.assertEqual(merged["date_taken"], DATE)
            self.assertFalse(result["date_changed"])
            self.assertIsNone(result["relocation"])
            merged["tags"].append("detached")
            merged["import_info"][0]["metadata"]["file"] = "detached"
        self.assertEqual((old, new), before)

    def test_structured_conflicts_and_invalid_metadata_require_review_without_partial_results(self):
        for old, new, field in (
            (item(custom={"a": 1}), item(NEW_ID, custom={"b": 2}), "custom"),
            (item(custom=["a"]), item(NEW_ID, custom="text"), "custom"),
            (item(), item(NEW_ID, type="video"), "type"),
        ):
            with self.subTest(field=field), self.assertRaises(imports.MetadataConflict) as error:
                imports.merge_metadata(old, new, imports.MergePolicy("incoming"))
            self.assertIn(field, error.exception.fields)
        for data in (item(location={"lat": 1}), item(import_info="invalid"), item(metadata_version=2),
                     item(date_taken="invalid"), item(date_source=[]),
                     item(iphoto={"asset_uuid": "put provider records in import_info"})):
            with self.subTest(data=data), self.assertRaises(ValueError):
                imports.merge_metadata(item(), data, imports.MergePolicy("existing"))

    def test_provenance_histories_and_date_changes_are_idempotent_and_relocation_keeps_identity(self):
        record = imports.import_record(os.path.join(tempfile.gettempdir(), "camera", "IMG_1234.JPG"), DIGEST, EVENT)
        old = item(date_taken="2017-01-31T23:59:59+09:00", file="20170131-235959.%s.jpg" % OLD_ID,
                   import_info=[{"source": "filesystem", "original_filename": "historical.jpg"}],
                   date_history=[{"date_taken": "2016-01-01T00:00:00"}])
        new = item(NEW_ID, date_taken="2017-02-01T01:02:03+09:00", import_info=[record],
                   date_history=[{"date_taken": "2015-01-01T00:00:00"}])
        decision = capture_dates.choose_date(old, "image", embedded=new["date_taken"])
        policy = imports.MergePolicy("incoming", update_dates=True)
        result = imports.merge_metadata(old, new, policy, decision=decision, imported_at=EVENT)
        merged = result["metadata"]
        self.assertTrue(result["date_changed"])
        self.assertEqual(merged["id"], OLD_ID)
        expected = "20170201-010203.%s" % OLD_ID
        self.assertEqual(merged["file"], expected + ".jpg")
        self.assertEqual(result["relocation"], {"media": os.path.join("2017", "02", expected + ".jpg"),
                                               "metadata": os.path.join("2017", "02", expected + ".json")})
        event = merged["date_history"][-1]
        self.assertEqual(event["date_taken"], old["date_taken"])
        self.assertEqual(event["new_date_taken"], new["date_taken"])
        self.assertEqual(event["changed_at"], "2026-12-22T03:00:00Z")
        replay = imports.merge_metadata(merged, new, policy, decision=decision, imported_at=EVENT)
        self.assertEqual(replay["metadata"], merged)
        self.assertFalse(replay["date_changed"])
        self.assertIsNone(replay["relocation"])

    def test_retained_or_manual_dates_never_move_and_same_utc_spelling_does_not_invent_history(self):
        old, new = item(), item(NEW_ID, date_taken="2017-02-01T01:02:03+09:00")
        candidate = capture_dates.choose_date(old, "image", embedded=new["date_taken"])
        retained = imports.merge_metadata(old, new, imports.MergePolicy("incoming"), decision=candidate)
        self.assertEqual(retained["metadata"]["date_taken"], DATE)
        manual = imports.merge_metadata(item(date_source="manual"), new, imports.MergePolicy("incoming", True),
                                         decision=candidate)
        self.assertEqual(manual["metadata"]["date_source"], "manual")
        self.assertNotIn("date_history", manual["metadata"])
        self.assertFalse(manual["date_changed"])
        incoming_manual = {**new, "date_source": "manual"}
        authoritative = imports.merge_metadata(old, incoming_manual, imports.MergePolicy("incoming", True),
                                               decision=capture_dates.choose_date(incoming_manual, "image"),
                                               imported_at=EVENT)
        self.assertEqual(authoritative["metadata"]["date_taken"], incoming_manual["date_taken"])
        self.assertEqual(authoritative["metadata"]["date_source"], "manual")
        self.assertTrue(authoritative["date_changed"])
        with self.assertRaises(imports.MetadataConflict):
            imports.merge_metadata(old, new, imports.MergePolicy("incoming", True),
                                   decision={"status": "unresolved", "reason": "conflicting evidence"})
        utc = imports.merge_metadata(item(date_taken="2017-01-15T00:28:36Z"), item(NEW_ID),
                                     imports.MergePolicy("incoming", True),
                                     decision={"status": "candidate", "date": "2017-01-15T00:28:36+00:00",
                                               "source": "exif", "timezone_source": "embedded"})
        self.assertFalse(utc["date_changed"])
        self.assertNotIn("date_history", utc["metadata"])
        self.assertEqual(utc["metadata"]["date_source"], "exif")

    def test_prepared_metadata_preserves_existing_ids_and_separates_original_from_output_digest(self):
        original_path = os.path.join(tempfile.gettempdir(), "camera", "original.MOV")
        record = imports.import_record(original_path, DIGEST, EVENT)
        data = {"id": "12345", "type": "video", "title": "Keep me"}
        decision = capture_dates.choose_date(data, "video", embedded=DATE, fresh=True)
        options = dict(root=os.path.join(tempfile.gettempdir(), "library"), extension=".MP4",
                       digest="a" * 64, decision=decision, record=record)
        result = imports.prepare_metadata(data, **options)
        self.assertEqual(result["metadata"]["id"], "12345")
        self.assertEqual(result["metadata"]["file"], "20170115-092836.12345.mp4")
        self.assertEqual(result["metadata"]["import_info"][0]["sha256"], DIGEST)
        self.assertEqual(result["metadata"]["import_info"][0]["import_date"], "2026-12-22T03:00:00Z")
        self.assertEqual(imports.prepare_metadata(result["metadata"], **options), result)
        manual = {**data, "date_taken": "2006-01-01T00:00:00", "date_source": "manual"}
        prepared = imports.prepare_metadata(manual, **options)
        self.assertEqual(prepared["metadata"]["date_taken"], manual["date_taken"])
        self.assertIn("20060101-000000.12345.mp4", prepared["media_path"])
        for changed in ({"record": {}}, {"digest": "short"}, {"extension": ".txt"},
                        {"extension": ".jpg/../../outside.jpg"}, {"extension": ".jpg\\outside.jpg"},
                        {"decision": {"status": "needs_review"}}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                imports.prepare_metadata(data, **{**options, **changed})


class DuplicateEvidenceTests(unittest.TestCase):
    def test_only_full_current_digests_prove_exact_duplicates_and_id_collisions_are_conflicts(self):
        old, new = item(), item(NEW_ID)
        self.assertEqual(imports.duplicate_match(old, new, existing_digest=DIGEST,
                                                incoming_digest=DIGEST)["status"], "exact")
        first, second = OLD_ID + "a" * 48, OLD_ID + "b" * 48
        self.assertEqual(imports.duplicate_match(old, item(), existing_digest=first,
                                                incoming_digest=second)["status"], "conflict")
        self.assertEqual(imports.duplicate_match(old, new, existing_digest=None,
                                                incoming_digest=DIGEST)["status"], "unverified")
        self.assertEqual(imports.duplicate_match(old, new, existing_digest=first,
                                                incoming_digest=second)["status"], "different")
        with self.assertRaisesRegex(ValueError, "full SHA-256"):
            imports.duplicate_match(old, new, existing_digest=DIGEST[:16], incoming_digest=DIGEST)

    def test_whole_video_conversion_needs_proof_bound_to_current_output_and_never_hides_a_trim(self):
        output = "b" * 64
        converted = item(type="video", converted_from={"file": "original.mov", "sha256": DIGEST})
        original = item(NEW_ID, type="video")
        proof = {"original_sha256": DIGEST, "output_sha256": output}
        options = {"existing_digest": output, "incoming_digest": DIGEST}
        self.assertEqual(imports.duplicate_match(converted, original, **options)["status"], "unverified")
        self.assertEqual(imports.duplicate_match(converted, original, **options,
                                                verified_conversion={**proof, "output_sha256": "c" * 64})["status"],
                         "unverified")
        self.assertEqual(imports.duplicate_match(converted, original, **options,
                                                verified_conversion=proof)["status"], "converted")
        self.assertEqual(imports.duplicate_match(original, converted, existing_digest=DIGEST,
                                                incoming_digest=output, verified_conversion=proof)["status"], "converted")
        converted["trimmed_from"] = {"file": "original.mov", "sha256": DIGEST, "start": 2, "end": 5}
        self.assertEqual(imports.duplicate_match(converted, original, **options,
                                                verified_conversion=proof)["status"], "different")


class FoundationIntegrationTests(unittest.TestCase):
    def test_generated_photo_probes_prepare_managed_metadata_accepted_by_onboarding_index_and_collections(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            source = base / "camera" / "IMG_1234.JPG"
            write_jpeg(str(source), "2017:01:01 00:30:00", offset="+14:00")
            original, mtime = source.read_bytes(), source.stat().st_mtime_ns
            found = library.probe_image(str(source))
            decision = capture_dates.choose_date({}, "image", embedded=found["taken"], fresh=True)
            digest = library.photo_id.file_digest(str(source))
            record = imports.import_record(str(source), digest, EVENT)
            root = base / "library"
            prepared = imports.prepare_metadata({}, root=str(root), extension=".JPG", digest=digest,
                                                decision=decision, record=record)
            self.assertIn(os.path.join("Media", "2017", "01", "20170101-003000"), prepared["media_path"])
            path = Path(prepared["media_path"])
            path.parent.mkdir(parents=True)
            (root / "Collections").mkdir()
            shutil.copy2(source, path)
            write_json(prepared["metadata_path"], prepared["metadata"])
            write_json(str(root / "Collections" / "trip.json"), {
                "id": "trip", "name": "Trip", "items": [prepared["metadata"]["id"]],
            })
            checked = library_layout.inspect(str(root), str(base / "app"), tempfile.gettempdir())
            self.assertEqual((checked["media_count"], checked["collection_count"]), (1, 1))
            index = library.Index(config.from_dict({"root": str(root)}, str(base / "app")), ffprobe="")
            index.scan()
            self.assertEqual(index.items[0].date.isoformat(), "2017-01-01T00:30:00+14:00")
            store = collection_store.CollectionStore(str(root / "Collections"))
            resolved, missing = index.resolve_ids(store.get("trip")["items"])
            self.assertEqual(missing, 0)
            self.assertEqual(resolved[0].id, prepared["metadata"]["id"])
            self.assertEqual((source.read_bytes(), source.stat().st_mtime_ns), (original, mtime))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(sorted(p.name for p in source.parent.iterdir()), ["IMG_1234.JPG"])


if __name__ == "__main__":
    unittest.main()
