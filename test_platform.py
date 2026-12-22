import errno
import os
import posixpath
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import macos  # noqa: E402
import panorama  # noqa: E402
import programs  # noqa: E402


class FakeURL:
    def __init__(self, values):
        self.values = values

    def getResourceValue_forKey_error_(self, _value, key, _error):
        return True, self.values.get(key), None


class MacAvailabilityTests(unittest.TestCase):
    def foundation(self, values, attributes=()):
        Foundation = types.SimpleNamespace(
            NSURLIsUbiquitousItemKey="ubiquitous",
            NSURLUbiquitousItemDownloadingStatusKey="status",
            NSURLUbiquitousItemDownloadingStatusDownloaded="downloaded",
            NSURLUbiquitousItemDownloadingStatusCurrent="current",
            NSURL=types.SimpleNamespace(fileURLWithPath_=lambda path: FakeURL(values)),
        )
        patches = (mock.patch.object(macos, "_foundation", return_value=Foundation),
                   mock.patch.object(macos, "_provider_attributes", return_value=attributes))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_ordinary_and_downloaded_icloud_files_are_local(self):
        self.foundation({"ubiquitous": False})
        self.assertEqual(macos.availability("/tmp/a.jpg"), "local")
        self.foundation({"ubiquitous": True, "status": "current"})
        self.assertEqual(macos.availability("/tmp/a.jpg"), "local")

    def test_non_downloaded_icloud_and_provider_unknown_are_not_local(self):
        self.foundation({"ubiquitous": True, "status": "not-downloaded"})
        self.assertEqual(macos.availability("/tmp/a.jpg"), "online-only")
        self.foundation({"ubiquitous": None}, ("com.apple.fileprovider.pinned",))
        self.assertEqual(macos.availability("/tmp/a.jpg"), "unknown")

    def test_missing_native_status_fails_closed(self):
        self.foundation({"ubiquitous": True, "status": None})
        self.assertEqual(macos.availability("/tmp/a.jpg"), "unknown")
        self.foundation({"ubiquitous": None}, None)
        self.assertEqual(macos.availability("/tmp/a.jpg"), "unknown")


class NativeTrashTests(unittest.TestCase):
    def test_trash_returns_the_exact_native_destination(self):
        resulting = types.SimpleNamespace(path=lambda: "/Volumes/Drive/.Trashes/501/mv.jpg")
        urls = []
        manager = types.SimpleNamespace(
            trashItemAtURL_resultingItemURL_error_=lambda url, result, error: (True, resulting, None))
        Foundation = types.SimpleNamespace(
            NSURL=types.SimpleNamespace(fileURLWithPath_=lambda path: urls.append(path) or path),
            NSFileManager=types.SimpleNamespace(defaultManager=lambda: manager))
        resolved = "/Users/me/Library/CloudStorage/OneDrive-Account/mv.jpg"
        with mock.patch.object(macos, "_foundation", return_value=Foundation), \
                mock.patch.object(macos.os.path, "realpath", return_value=resolved):
            self.assertEqual(macos.trash("/Users/me/mv.jpg"), resulting.path())
        self.assertEqual(urls, [resolved])

    def test_file_provider_failure_falls_back_to_finder(self):
        error = types.SimpleNamespace(localizedDescription=lambda: "permission denied")
        manager = types.SimpleNamespace(
            trashItemAtURL_resultingItemURL_error_=lambda url, result, failure: (False, None, error))
        Foundation = types.SimpleNamespace(
            NSURL=types.SimpleNamespace(fileURLWithPath_=lambda path: path),
            NSFileManager=types.SimpleNamespace(defaultManager=lambda: manager))
        with mock.patch.object(macos, "_foundation", return_value=Foundation), \
                mock.patch.object(macos, "_finder_trash", return_value="/Users/me/.Trash/mv.jpg") as finder:
            self.assertEqual(macos.trash("/Users/me/OneDrive/mv.jpg"), "/Users/me/.Trash/mv.jpg")
        finder.assert_called_once_with("/Users/me/OneDrive/mv.jpg")

    def test_finder_error_preserves_both_native_failures(self):
        completed = types.SimpleNamespace(
            returncode=1, stdout="", stderr='Finder got an error: “mv.jpg” could not be moved')
        error = types.SimpleNamespace(localizedDescription=lambda: "permission denied")
        manager = types.SimpleNamespace(
            trashItemAtURL_resultingItemURL_error_=lambda url, result, failure: (False, None, error))
        Foundation = types.SimpleNamespace(
            NSURL=types.SimpleNamespace(fileURLWithPath_=lambda path: path),
            NSFileManager=types.SimpleNamespace(defaultManager=lambda: manager))
        with mock.patch.object(macos, "_foundation", return_value=Foundation), \
                mock.patch.object(macos.subprocess, "run", return_value=completed):
            with self.assertRaisesRegex(OSError, "permission denied; Finder also could not move it"):
                macos.trash("/Users/me/OneDrive/mv.jpg")


class MacPublicationTests(unittest.TestCase):
    def test_native_exclusive_rename_surfaces_a_destination_collision(self):
        source, destination = "staging file.tmp", "destination.jpg"
        with mock.patch.object(macos.ctypes, "CDLL") as library, \
                mock.patch.object(macos.ctypes, "get_errno", return_value=errno.EEXIST):
            rename = library.return_value.renamex_np
            rename.return_value = -1
            with self.assertRaises(FileExistsError) as error:
                macos.rename_exclusive(source, destination)
        rename.assert_called_once_with(os.fsencode(source), os.fsencode(destination), 4)
        self.assertEqual(error.exception.filename2, destination)


class ProgramDiscoveryTests(unittest.TestCase):
    def test_missing_hugin_explains_apple_silicon_homebrew_install(self):
        with mock.patch.object(panorama.sys, "platform", "darwin"), \
                mock.patch.object(panorama.platform, "machine", return_value="arm64"), \
                mock.patch.object(panorama.os.path, "isfile", return_value=False), \
                mock.patch.object(panorama.programs, "find", return_value=None):
            with self.assertRaises(panorama.PanoramaError) as error:
                panorama.tools()

        message = str(error.exception)
        self.assertIn("https://github.com/danwald/homebrew-hugin", message)
        self.assertIn("compatibility updates", message)
        self.assertIn("All eight Hugin command-line tools", message)
        self.assertIn("INSTALL.md", message)
        self.assertIn("MediaMongoose", message)

    def test_macos_finds_homebrew_even_when_the_launching_gui_has_no_path_entry(self):
        def is_file(path):
            return path == "/opt/homebrew/bin/ffmpeg"

        with mock.patch.object(programs.sys, "platform", "darwin"), \
                mock.patch.object(programs.os.path, "join", posixpath.join), \
                mock.patch.object(programs.shutil, "which", return_value=None), \
                mock.patch.object(programs.os.path, "isfile", side_effect=is_file), \
                mock.patch.object(programs.os, "access", return_value=True):
            self.assertEqual(programs.find("ffmpeg"), "/opt/homebrew/bin/ffmpeg")

    def test_macos_checks_hugin_application_bundle_folders(self):
        expected = "/Applications/Hugin.app/Contents/MacOS/nona"
        with mock.patch.object(programs.sys, "platform", "darwin"), \
                mock.patch.object(programs.os.path, "join", posixpath.join), \
                mock.patch.object(programs.shutil, "which", return_value=None), \
                mock.patch.object(programs.os.path, "isfile", side_effect=lambda path: path == expected), \
                mock.patch.object(programs.os, "access", return_value=True):
            self.assertEqual(programs.find("nona", ("Hugin.app",)), expected)

    def test_macos_checks_danwald_homebrew_hugin_formula(self):
        expected = "/opt/homebrew/opt/hugin-src-2025/Applications/Hugin.app/Contents/MacOS/nona"
        with mock.patch.object(programs.sys, "platform", "darwin"), \
                mock.patch.object(programs.os.path, "join", posixpath.join), \
                mock.patch.object(programs.shutil, "which", return_value=None), \
                mock.patch.object(programs.os.path, "isfile", side_effect=lambda path: path == expected), \
                mock.patch.object(programs.os, "access", return_value=True):
            self.assertEqual(programs.find("nona", ("Hugin.app",)), expected)

    def test_windows_does_not_search_macos_locations(self):
        with mock.patch.object(programs.sys, "platform", "win32"), \
                mock.patch.object(programs.shutil, "which", return_value=None), \
                mock.patch.object(programs.os.path, "isfile", return_value=False) as is_file:
            self.assertIsNone(programs.find("ffmpeg"))
        self.assertTrue(all("/opt/" not in call.args[0] and "/usr/" not in call.args[0]
                            for call in is_file.call_args_list))

    def test_windows_gui_finds_winget_video_tools_without_a_shell_path(self):
        expected = os.path.join(r"C:\Local", "Microsoft", "WinGet", "Links", "ffmpeg.exe")
        with mock.patch.object(programs.sys, "platform", "win32"), \
                mock.patch.dict(programs.os.environ, {"LOCALAPPDATA": r"C:\Local"}), \
                mock.patch.object(programs.shutil, "which", return_value=None), \
                mock.patch.object(programs.os.path, "isfile", side_effect=lambda path: path == expected), \
                mock.patch.object(programs.os, "access", return_value=True):
            self.assertEqual(programs.find("ffmpeg"), expected)

    def test_frozen_windows_tools_do_not_spawn_console_windows(self):
        with mock.patch.object(programs.sys, "platform", "win32"), \
                mock.patch.object(programs.sys, "frozen", True, create=True), \
                mock.patch.object(programs.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
            self.assertEqual(programs.subprocess_options(), {"creationflags": 0x08000000})
        with mock.patch.object(programs.sys, "platform", "darwin"), \
                mock.patch.object(programs.sys, "frozen", True, create=True):
            self.assertEqual(programs.subprocess_options(), {})


if __name__ == "__main__":
    unittest.main()
