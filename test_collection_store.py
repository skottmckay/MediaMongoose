import datetime as dt
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import collection_store  # noqa: E402
import recycle  # noqa: E402
from library import write_json  # noqa: E402


class CollectionStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.directory = os.path.join(tmp.name, "collections")
        self.trash = os.path.join(tmp.name, "trash")
        os.makedirs(self.trash)
        patch = mock.patch.object(recycle, "trash", self.fake_trash)
        patch.start()
        self.addCleanup(patch.stop)
        self.store = collection_store.CollectionStore(self.directory)

    def fake_trash(self, path):
        paths = [path] if isinstance(path, str) else list(path)
        for item in paths:
            shutil.move(item, os.path.join(self.trash, os.path.basename(item)))
        return {}

    def files(self):
        return sorted(os.listdir(self.directory))

    def test_create_removes_duplicate_items_and_can_use_an_explicit_id(self):
        data = self.store.create("Trip", ["a", "b", "a"], description="d", cid="my-trip")

        self.assertEqual((data["id"], data["items"], data["description"]), ("my-trip", ["a", "b"], "d"))
        self.assertEqual(self.store.get("my-trip"), data)
        self.assertEqual(self.store.list()[0]["count"], 2)

    def test_file_name_comes_from_the_name_with_invalid_characters_replaced(self):
        self.store.create('A/B: C?')

        self.assertEqual(self.files(), ["A-B- C.json"])

    def test_a_second_collection_with_the_same_name_gets_another_file_name(self):
        first = self.store.create("Trip")
        second = self.store.create("Trip")

        self.assertEqual(self.files(), ["Trip-2.json", "Trip.json"])
        self.assertEqual({c["id"] for c in self.store.list()}, {first["id"], second["id"]})

    def test_create_rejects_bad_input(self):
        self.store.create("Existing", cid="taken")
        for kwargs in ({"name": "x", "cid": "bad id!"}, {"name": "x", "cid": "../up"}, {"name": "   "},
                       {"name": "x", "cid": "taken"}):
            with self.subTest(**kwargs):
                with self.assertRaises(collection_store.CollectionError):
                    self.store.create(**kwargs)
        self.assertEqual(self.files(), ["Existing.json"])

    def test_add_and_remove_report_how_many_ids_changed(self):
        cid = self.store.create("Trip", ["a"])["id"]

        self.assertEqual(self.store.add(cid, ["a", "b", "c", "b"]), 2)
        self.assertEqual(self.store.add(cid, ["a"]), 0)
        self.assertEqual(self.store.get(cid)["items"], ["a", "b", "c"])
        self.assertEqual(self.store.remove(cid, ["b", "zzz"]), 1)
        self.assertEqual(self.store.get(cid)["items"], ["a", "c"])

    def test_missing_collection_raises(self):
        for call in (lambda: self.store.add("nope", ["a"]), lambda: self.store.remove("nope", ["a"]),
                     lambda: self.store.rename("nope", "x"), lambda: self.store.delete("nope")):
            with self.assertRaises(collection_store.CollectionError):
                call()

    def test_rename_changes_name_and_description(self):
        cid = self.store.create("Old", ["a"], description="d")["id"]

        self.store.rename(cid, name=" New ")
        self.assertEqual(self.store.list()[0]["name"], "New")
        self.assertEqual(self.store.list()[0]["description"], "d")
        self.store.rename(cid, description="changed")
        self.assertEqual(self.store.get(cid)["description"], "changed")
        with self.assertRaises(collection_store.CollectionError):
            self.store.rename(cid, name="  ")

    def test_delete_moves_the_file_to_the_trash(self):
        cid = self.store.create("Trip")["id"]

        path = self.store.delete(cid)

        self.assertEqual(path, os.path.join(self.directory, "Trip.json"))
        self.assertEqual(self.store.list(), [])
        self.assertEqual(os.listdir(self.trash), ["Trip.json"])

    def test_list_can_order_the_collections_by_when_their_first_photo_was_taken(self):
        taken = {"a": dt.datetime(2015, 6, 1), "b": dt.datetime(2012, 1, 1), "c": dt.datetime(2020, 1, 1)}
        self.store.create("Zulu", ["a", "c"])
        self.store.create("Mike", ["a", "b"])
        self.store.create("Beta", ["c"])
        self.store.create("Alpha", ["c"])
        self.store.create("Empty", [])
        self.store.create("Gone", ["unknown"])

        def first_taken(ids):
            return min((taken[i] for i in ids if i in taken), default=None)

        listed = self.store.list(first_taken)

        self.assertEqual([c["name"] for c in listed], ["Mike", "Zulu", "Alpha", "Beta", "Empty", "Gone"])
        self.assertEqual([c["first"] for c in listed],
                         ["2012-01-01T00:00:00", "2015-06-01T00:00:00", "2020-01-01T00:00:00", "2020-01-01T00:00:00",
                          None, None])
        self.assertEqual([c["name"] for c in self.store.list()],
                         ["Alpha", "Beta", "Empty", "Gone", "Mike", "Zulu"])
        self.assertNotIn("first", self.store.list()[0])

    def test_containing_lists_the_collections_with_a_photo(self):
        trip = self.store.create("Trip", ["a", "b"])["id"]
        self.store.create("Other", ["c"])
        both = self.store.create("Both", ["b"])["id"]

        self.assertEqual({c["id"] for c in self.store.containing("b")}, {trip, both})
        self.assertEqual(self.store.containing("zzz"), [])

    def test_files_that_are_not_collections_are_ignored(self):
        os.makedirs(self.directory)
        valid = {"id": "ok", "name": "Valid", "items": []}
        write_json(os.path.join(self.directory, "_hidden.json"), {**valid, "id": "hidden"})
        write_json(os.path.join(self.directory, "no-items.json"), {"id": "x", "name": "n"})
        write_json(os.path.join(self.directory, "no-id.json"), {"name": "n", "items": []})
        write_json(os.path.join(self.directory, "no-name.json"), {"id": "y", "items": []})
        write_json(os.path.join(self.directory, "valid.json"), valid)
        with open(os.path.join(self.directory, "broken.json"), "w") as f:
            f.write("{not json")

        self.store.refresh()
        self.assertEqual([c["id"] for c in self.store.list()], ["ok"])

    def test_an_external_edit_is_picked_up(self):
        data = self.store.create("Trip", ["a"], cid="trip")
        self.assertEqual(self.store.list()[0]["count"], 1)

        write_json(os.path.join(self.directory, "Trip.json"),
                   {**data, "name": "Trip, edited by hand", "items": ["a", "b", "c"]})

        self.store.refresh()
        (summary,) = self.store.list()
        self.assertEqual((summary["name"], summary["count"]), ("Trip, edited by hand", 3))
        self.assertEqual(self.store.affected(["b"]), ["trip"])

    def test_reverse_memberships_follow_edits_without_scanning_all_files(self):
        self.store.create("Trip", ["a", "b"], cid="trip")
        self.store.create("Other", ["b", "c"], cid="other")
        with mock.patch.object(self.store, "_paths", side_effect=AssertionError("unexpected full scan")):
            self.assertEqual(self.store.affected(["b", "c"]), ["other", "trip"])
            self.store.remove("trip", ["b"])
            self.store.add("trip", ["c"])
            self.store.rename("other", "Renamed")
            self.assertEqual(self.store.affected(["b"]), ["other"])
            self.assertEqual({c["name"] for c in self.store.containing("c")}, {"Trip", "Renamed"})
            self.store.delete("other")
            self.assertEqual(self.store.affected(["b"]), [])
            self.assertEqual(self.store.affected(["c"]), ["trip"])
            self.assertEqual(len(self.store.list()), 1)

    def test_restoring_memberships_keeps_later_edits_and_original_positions(self):
        self.store.create("Trip", ["a", "b", "c"], cid="trip")
        record = self.store.detach("trip", {"a", "b"})
        self.store.add("trip", ["new"])
        self.store.rename("trip", "Edited")

        self.store.restore_memberships(record, {"a", "b", "c"})

        self.assertEqual(self.store.get("trip")["items"], ["a", "b", "c", "new"])
        self.assertEqual(self.store.get("trip")["name"], "Edited")
        self.store.restore_memberships(record, {"a", "b", "c"})
        self.assertEqual(self.store.get("trip")["items"], ["a", "b", "c", "new"])
        self.store.delete("trip")
        with self.assertRaises(collection_store.CollectionError):
            self.store.restore_memberships(record, {"a", "b"})
        self.assertEqual(self.store.list(), [])


if __name__ == "__main__":
    unittest.main()
