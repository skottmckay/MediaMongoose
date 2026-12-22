import os
import struct
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import recycle  # noqa: E402

WINDOWS = sys.platform == "win32"


@unittest.skipUnless(WINDOWS, "the Recycle Bin is a Windows thing")
class FakeBinTests(unittest.TestCase):
    """restore() against a bin laid out like Windows does it: $I<id><ext> records next to $R<id><ext> files."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.library = os.path.join(tmp.name, "library")
        self.user_bin = os.path.join(tmp.name, "bin", "S-1-5-21-1000")
        os.makedirs(self.library)
        os.makedirs(self.user_bin)
        patch = mock.patch.object(recycle, "_bin_folders", lambda drive: [os.path.dirname(self.user_bin), self.user_bin])
        patch.start()
        self.addCleanup(patch.stop)
        self.ids = iter(range(100))

    def in_bin(self, path, content=b"x", version=2, deleted_at=None, keep_file=True, ext=None):
        """What Windows leaves when `path` is deleted: a record of where it was, and the file itself."""
        name = "%06X" % next(self.ids) + (os.path.splitext(path)[1] if ext is None else ext)
        header = struct.pack("<qqq", version, len(content), 0)
        encoded = path.encode("utf-16-le")
        if version == 2:
            record = header + struct.pack("<i", len(path) + 1) + encoded + b"\0\0"
        else:
            record = header + encoded.ljust(520, b"\0")
        record_path = os.path.join(self.user_bin, "$I" + name)
        with open(record_path, "wb") as f:
            f.write(record)
        if deleted_at is not None:
            os.utime(record_path, (deleted_at, deleted_at))
        if keep_file:
            with open(os.path.join(self.user_bin, "$R" + name), "wb") as f:
                f.write(content)
        return record_path

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def test_a_file_goes_back_where_it_was_with_its_content_and_its_record_is_dropped(self):
        for name in ("plain.jpg", "with spaces.JPG", "ünï clip.MOV"):
            with self.subTest(name=name):
                path = os.path.join(self.library, "2015", "07", name)
                record = self.in_bin(path, name.encode("utf-8"))

                outcome = recycle.restore([path], time.time() - 1)

                self.assertEqual(outcome, {path: None})
                self.assertEqual(self.read(path), name.encode("utf-8"))
                self.assertFalse(os.path.exists(record))
                self.assertEqual(os.listdir(self.user_bin), [])

    def test_the_older_record_layout_is_read_too(self):
        path = os.path.join(self.library, "old.jpg")
        self.in_bin(path, b"v1", version=1)

        self.assertEqual(recycle.restore([path], time.time() - 1), {path: None})
        self.assertEqual(self.read(path), b"v1")

    def test_a_file_is_not_put_over_one_that_is_there(self):
        path = os.path.join(self.library, "p.jpg")
        with open(path, "wb") as f:
            f.write(b"new")
        self.in_bin(path, b"old")

        outcome = recycle.restore([path], time.time() - 1)

        self.assertIn("already exists", outcome[path])
        self.assertEqual(self.read(path), b"new")
        self.assertEqual(len(os.listdir(self.user_bin)), 2)  # still there to restore by hand

    def test_what_is_not_in_the_bin_is_reported_and_does_not_stop_the_rest(self):
        found, missing = os.path.join(self.library, "found.jpg"), os.path.join(self.library, "missing.jpg")
        orphan = os.path.join(self.library, "orphan.jpg")
        self.in_bin(found)
        self.in_bin(orphan, keep_file=False)  # a record whose file was emptied from the bin

        outcome = recycle.restore([found, missing, orphan], time.time() - 1)

        self.assertEqual(outcome, {found: None, missing: recycle.NOT_FOUND, orphan: recycle.NOT_FOUND})
        self.assertFalse(os.path.exists(orphan))

    def test_deletions_from_before_the_one_being_undone_are_left_alone(self):
        path = os.path.join(self.library, "p.jpg")
        self.in_bin(path, deleted_at=time.time() - 3600)

        self.assertEqual(recycle.restore([path], time.time()), {path: recycle.NOT_FOUND})
        self.assertFalse(os.path.exists(path))

    def test_a_file_deleted_twice_gets_the_latest_copy_back(self):
        path = os.path.join(self.library, "p.jpg")
        now = time.time()
        self.in_bin(path, b"first", deleted_at=now - 20)
        self.in_bin(path, b"second", deleted_at=now - 10)

        self.assertEqual(recycle.restore([path], now - 60), {path: None})
        self.assertEqual(self.read(path), b"second")

    def test_a_record_locked_for_a_moment_is_read_again_rather_than_skipped(self):
        path = os.path.join(self.library, "p.jpg")
        now = time.time()
        self.in_bin(path, b"first", deleted_at=now - 2)
        latest = self.in_bin(path, b"second", deleted_at=now - 1)
        refused = []

        def locked_twice(name, *args):
            if name == latest and len(refused) < 2:
                refused.append(name)
                raise PermissionError(13, "Permission denied")
            return open(name, *args)

        with mock.patch.object(recycle, "READ_WAIT", 0), mock.patch.object(recycle, "open", locked_twice, create=True):
            outcome = recycle.restore([path], now - 60)

        self.assertEqual(len(refused), 2)
        self.assertEqual(outcome, {path: None})
        self.assertEqual(self.read(path), b"second")

    def test_an_older_copy_is_not_put_back_when_a_newer_record_cannot_be_read(self):
        path = os.path.join(self.library, "p.jpg")
        other = os.path.join(self.library, "q.jpg")
        now = time.time()
        self.in_bin(path, b"first", deleted_at=now - 2)
        locked = self.in_bin(path, b"second", deleted_at=now - 1)

        def locked_always(name, *args):
            if name == locked:
                raise PermissionError(13, "Permission denied")
            return open(name, *args)

        with mock.patch.object(recycle, "READ_TRIES", 2), mock.patch.object(recycle, "READ_WAIT", 0), \
                mock.patch.object(recycle, "open", locked_always, create=True):
            outcome = recycle.restore([path, other], now - 60)

        self.assertEqual(outcome, {path: recycle.UNREADABLE, other: recycle.UNREADABLE})
        self.assertFalse(os.path.exists(path))
        self.assertEqual(len(os.listdir(self.user_bin)), 4)  # both copies are still in the bin

    def test_the_folder_is_made_again_if_it_is_gone_and_case_does_not_matter(self):
        path = os.path.join(self.library, "2015", "07", "p.jpg")
        self.in_bin(path)

        outcome = recycle.restore([path.upper()], time.time() - 1)

        self.assertEqual(outcome, {path.upper(): None})
        self.assertTrue(os.path.isfile(path))

    def test_records_for_other_files_are_not_touched(self):
        wanted, other = os.path.join(self.library, "a.jpg"), os.path.join(self.library, "b.jpg")
        self.in_bin(wanted)
        self.in_bin(other)

        recycle.restore([wanted], time.time() - 1)

        self.assertTrue(os.path.exists(wanted))
        self.assertFalse(os.path.exists(other))
        self.assertEqual(len(os.listdir(self.user_bin)), 2)  # b.jpg's record and file


class MacTrashTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.library = os.path.join(tmp.name, "library")
        self.trash = os.path.join(tmp.name, "Trash")
        os.makedirs(self.library)
        os.makedirs(self.trash)
        self.platform = mock.patch.object(recycle.sys, "platform", "darwin")
        self.platform.start()
        self.addCleanup(self.platform.stop)
        with recycle._MAC_LOCK:
            recycle._MAC_RECORDS.clear()
        self.addCleanup(recycle._MAC_RECORDS.clear)

    def move_to_trash(self, path):
        if path.endswith("fail.jpg"):
            raise OSError("permission denied")
        name = os.path.basename(path)
        stored = os.path.join(self.trash, name)
        n = 1
        while os.path.exists(stored):
            stored = os.path.join(self.trash, "%s.%d" % (name, n))
            n += 1
        os.replace(path, stored)
        return stored

    def write(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def test_native_destination_restores_exact_item_and_recreates_parent(self):
        path = os.path.join(self.library, "gone", "ünï clip.mov")
        self.write(path, b"wanted")
        started = time.time() - 1
        with mock.patch("macos.trash", side_effect=self.move_to_trash):
            self.assertEqual(recycle.trash(path), {})

        os.rmdir(os.path.dirname(path))
        self.write(os.path.join(self.trash, "other", "ünï clip.mov"), b"older")
        outcome = recycle.restore([path], started)

        self.assertEqual(outcome, {path: None})
        self.assertEqual(self.read(path), b"wanted")

    def test_repeated_deletion_restores_only_the_requested_latest_copy(self):
        path = os.path.join(self.library, "same.jpg")
        self.write(path, b"first")
        with mock.patch("macos.trash", side_effect=self.move_to_trash):
            recycle.trash(path)
            self.write(path, b"second")
            started = time.time() - 1
            recycle.trash(path)

        self.assertEqual(recycle.restore([path], started), {path: None})
        self.assertEqual(self.read(path), b"second")
        self.assertTrue(os.path.isfile(os.path.join(self.trash, "same.jpg")))

    def test_collision_missing_item_and_partial_batch_are_independent(self):
        moved, collision = os.path.join(self.library, "moved.jpg"), os.path.join(self.library, "collision.jpg")
        failed = os.path.join(self.library, "fail.jpg")
        self.write(moved, b"moved")
        self.write(collision, b"old")
        self.write(failed, b"new")
        with mock.patch("macos.trash", side_effect=self.move_to_trash):
            self.assertIn("permission denied", recycle.trash([moved, failed])[failed])
            started = time.time() - 1
            recycle.trash(collision)
        self.write(collision, b"new")
        os.remove(os.path.join(self.trash, "moved.jpg"))

        outcome = recycle.restore([moved, collision, failed], started)

        self.assertEqual(outcome[moved], recycle.MAC_NOT_FOUND)
        self.assertIn("already exists", outcome[collision])
        self.assertEqual(outcome[failed], recycle.MAC_NOT_FOUND)
        self.assertEqual(self.read(collision), b"new")


@unittest.skipUnless(WINDOWS and os.environ.get("MEDIAMONGOOSE_TEST_REAL_TRASH") == "1",
                     "real Windows Recycle Bin testing requires explicit opt-in")
class RealBinTest(unittest.TestCase):
    def test_a_file_sent_to_the_recycle_bin_comes_back(self):
        from send2trash import send2trash

        with tempfile.TemporaryDirectory(prefix="mv_undo_test_", ignore_cleanup_errors=True) as folder:
            path = os.path.join(folder, "ünï %s.jpg" % uuid.uuid4().hex[:8])
            with open(path, "wb") as f:
                f.write(b"content")
            started = time.time()
            send2trash(path)
            self.assertFalse(os.path.exists(path))

            outcome = recycle.restore([path], started)

            self.assertEqual(outcome, {path: None})
            with open(path, "rb") as f:
                self.assertEqual(f.read(), b"content")


if __name__ == "__main__":
    unittest.main()
