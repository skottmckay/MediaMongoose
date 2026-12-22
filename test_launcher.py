import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.request
import zipfile
from PIL import Image

import build_app
import config
import launcher
import launcher_runtime as runtime
from test_library import write_jpeg


def wait(service, state, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = service.snapshot()
        if found["state"] == state:
            return found
        if found["state"] == "error" and state != "error":
            raise AssertionError(found["error"])
        time.sleep(.01)
    raise AssertionError("lifecycle timed out: %s" % service.snapshot())


def get(service, path="api/status"):
    with urllib.request.urlopen(service.snapshot()["url"] + path, timeout=5) as response:
        return json.load(response)


class LauncherOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.owner = runtime.SingleInstance(self.base)
        self.addCleanup(self.owner.close)

    def test_second_process_activates_existing_instance_without_starting_another_server(self):
        self.assertTrue(self.owner.acquire())
        script = ("import sys; from launcher_runtime import SingleInstance; "
                  "owner=SingleInstance(sys.argv[1]); print(owner.acquire()); owner.close()")
        result = subprocess.run([sys.executable, "-c", script, str(self.base)], capture_output=True, text=True,
                                timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "False")
        self.assertTrue(self.owner.focus_requested.wait(2))
        self.owner.close()
        fresh = runtime.SingleInstance(self.base)
        self.addCleanup(fresh.close)
        self.assertTrue(fresh.acquire())

    def test_os_lock_recovers_after_process_exit_and_ignores_stale_activation_metadata(self):
        script = ("import os,sys; from launcher_runtime import SingleInstance; "
                  "owner=SingleInstance(sys.argv[1]); assert owner.acquire(); os._exit(0)")
        result = subprocess.run([sys.executable, "-c", script, str(self.base)], capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.owner.acquire())
        self.assertFalse(self.owner.focus_requested.is_set())

    def test_invalid_activation_cannot_invoke_focus_or_any_server_action(self):
        self.assertTrue(self.owner.acquire())
        with self.owner.path.open("rb") as record:
            record.seek(1)
            endpoint = json.load(record)
        with socket.create_connection(("127.0.0.1", endpoint["port"]), timeout=2) as connection:
            connection.sendall(json.dumps({"action": "stop", "token": endpoint["token"]}).encode() + b"\n")
            self.assertEqual(connection.recv(16), b"")
        self.assertFalse(self.owner.focus_requested.is_set())
        self.assertIsNotNone(self.owner.file)


class LauncherRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.path = self.base / "app" / "config.json"
        self.standard = runtime.ViewerProcess("standard", str(self.path))
        self.preview = runtime.ViewerProcess("preview", str(self.path))
        self.addCleanup(self.close_services)

    def close_services(self):
        for service in (self.standard, self.preview):
            service.stop()
            if service.worker:
                service.worker.join(15)

    def folder(self):
        folder = self.base / "Preview photos"
        write_jpeg(str(folder / "photo.jpg"), "2017:01:15 09:28:36", offset="+09:00")
        return folder

    def configured(self):
        root = self.base / "library"
        root.mkdir()
        return config.load(str(self.path), str(root))

    def test_owned_standard_and_preview_run_together_and_stop_independently(self):
        source = self.folder()
        self.assertTrue(self.standard.start(port=0))
        self.assertFalse(self.standard.start(port=0))
        self.assertTrue(self.preview.start(str(source), port=0))
        wait(self.standard, "running")
        wait(self.preview, "running")
        self.assertEqual(get(self.standard)["state"], "setup")
        self.assertFalse(self.path.exists())
        deadline = time.monotonic() + 10
        while get(self.preview)["state"] != "ready":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        self.assertFalse(get(self.preview)["capabilities"]["import"])
        self.assertNotEqual(self.standard.snapshot()["url"], self.preview.snapshot()["url"])
        self.assertTrue(self.preview.stop())
        wait(self.preview, "stopped")
        self.assertEqual(get(self.standard)["state"], "setup")
        self.assertEqual(sorted(p.name for p in source.iterdir()), ["photo.jpg"])
        self.preview.start(str(source), port=0)
        wait(self.preview, "running")
        self.assertEqual(get(self.preview)["folder"], str(source))

    def test_unavailable_and_invalid_config_use_browser_recovery_without_rewriting(self):
        self.path.parent.mkdir()
        for content, expected in ((b"invalid JSON", "configuration_error"),
                                  (json.dumps({"root": str(self.base / "Offline")}).encode(), "library_unavailable")):
            with self.subTest(expected=expected):
                self.path.write_bytes(content)
                self.standard.start(port=0)
                wait(self.standard, "running")
                self.assertEqual(get(self.standard)["state"], expected)
                self.assertTrue(self.standard.details())
                self.standard.stop()
                wait(self.standard, "stopped")
                self.standard.worker.join(5)
                self.assertEqual(self.path.read_bytes(), content)
                self.assertFalse((self.base / "Offline").exists())

    def test_terminal_started_viewer_is_never_adopted_or_stopped(self):
        cfg = self.configured()
        terminal = runtime.server.make_server(cfg, port=0, scan=False)
        thread = threading.Thread(target=terminal.serve_forever, daemon=True)
        thread.start()
        try:
            original = self.path.read_bytes()
            self.standard.start(port=terminal.server_address[1])
            failed = wait(self.standard, "error")
            self.assertIn("No existing process", failed["error"])
            self.assertIsNone(self.standard.httpd)
            self.standard.stop()
            self.standard.worker.join(5)
            connection = http.client.HTTPConnection("127.0.0.1", terminal.server_address[1], timeout=3)
            try:
                connection.request("GET", "/api/status", headers={"Connection": "close"})
                self.assertEqual(connection.getresponse().status, 200)
            finally:
                connection.close()
            self.assertEqual(self.path.read_bytes(), original)
        finally:
            terminal.shutdown()
            terminal.server_close()
            thread.join(5)

    def test_stop_during_startup_waits_for_owned_server_and_does_not_leave_threads(self):
        entered, release = threading.Event(), threading.Event()
        make = runtime.server.make_setup_server
        def delayed(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("startup test timed out")
            return make(*args, **kwargs)
        with mock.patch.object(runtime.server, "make_setup_server", side_effect=delayed):
            self.standard.start(port=0)
            self.assertTrue(entered.wait(5))
            self.assertTrue(self.standard.stop())
            self.assertEqual(self.standard.snapshot()["state"], "starting")
            release.set()
            wait(self.standard, "stopped")
            self.standard.worker.join(5)
        self.assertIsNone(self.standard.httpd)

    def test_idle_browser_keepalive_does_not_prevent_graceful_stop(self):
        self.standard.start(port=0)
        snapshot = wait(self.standard, "running")
        port = int(snapshot["url"].rstrip("/").rsplit(":", 1)[1])
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        self.addCleanup(connection.close)
        connection.request("GET", "/api/status")
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        response.read()  # leave the browser-style keepalive socket open
        self.standard.stop()
        wait(self.standard, "stopped", timeout=5)

    def test_graceful_stop_preserves_active_import_job_for_resume(self):
        import import_service
        self.configured()
        self.standard.start(port=0)
        wait(self.standard, "running")
        app = self.standard.httpd.app
        deadline = time.monotonic() + 5
        while app.index.progress["state"] != "ready":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        source = self.folder()
        with mock.patch.object(import_service, "LOCK_DIRECTORY", self.base / "locks"):
            jobs = app.imports
            jobs.start(str(source))
            deadline = time.monotonic() + 5
            while jobs.status()["state"] != "preflight":
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.01)
            jobs.thread.join(5)
            job_id = jobs.status()["id"]
            self.standard.stop()
            wait(self.standard, "stopped")
            self.standard.worker.join(5)
            self.standard.start(port=0)
            wait(self.standard, "running")
            recovered = self.standard.httpd.app.imports.status()
            self.assertEqual(recovered["id"], job_id)
            self.assertEqual(recovered["state"], "interrupted")
            self.assertEqual(sorted(p.name for p in source.iterdir()), ["photo.jpg"])

    def test_optional_tool_guidance_is_explicit_and_never_installs_dependencies(self):
        with mock.patch.object(runtime.programs, "find", return_value=None), \
                mock.patch.object(runtime.panorama, "tools", side_effect=runtime.panorama.PanoramaError("Hugin missing")):
            guidance = runtime.dependency_status()
        self.assertIn("ffmpeg", guidance)
        self.assertIn("restart", guidance)
        self.assertIn("Hugin", guidance)


class LauncherPackagingTests(unittest.TestCase):
    def test_logo_is_scaled_without_distortion_and_transparency_is_composited(self):
        with tempfile.TemporaryDirectory() as folder:
            module = Path(folder, "launcher.py")
            source = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
            for x in range(10, 30):
                for y in range(5, 15):
                    source.putpixel((x, y), (10, 120, 140, 255))
            source.save(module.with_name("logo.png"))
            with mock.patch.object(launcher, "__file__", str(module)):
                artwork = launcher.logo_image((80, 80), background="white")
            self.assertEqual(artwork.size, (80, 80))
            self.assertEqual(artwork.mode, "RGB")
            self.assertEqual(artwork.getpixel((0, 0)), (255, 255, 255))
            self.assertEqual(artwork.getpixel((40, 40)), (10, 120, 140))
            self.assertEqual(artwork.getpixel((40, 10)), (255, 255, 255))

    def test_native_zipfs_tcl_scripts_are_collected_for_frozen_windowed_launch(self):
        import tkinter
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            scripts = base / "tcl"
            scripts.mkdir()
            for package, marker in (("tcl", "init.tcl"), ("tk", "tk.tcl")):
                with zipfile.ZipFile(scripts / ("lib%s9.0.5.zip" % package), "w") as archive:
                    archive.writestr(package + "_library/" + marker, "native script fixture")
                    archive.writestr(package + "_library/msgs/en.msg", "message fixture")
            work = base / "work"
            with mock.patch.object(build_app.sys, "platform", "win32"), \
                    mock.patch.object(build_app.sys, "base_prefix", str(base)), \
                    mock.patch.object(tkinter, "Tcl") as interpreter:
                interpreter.return_value.eval.return_value = "//zipfs:/lib/tcl/tcl_library"
                resources = build_app.tkinter_resources(work)
            self.assertEqual(resources, [(str(work / "_tcl_data"), "_tcl_data"),
                                         (str(work / "_tk_data"), "_tk_data")])
            self.assertEqual((work / "_tcl_data" / "init.tcl").read_text(), "native script fixture")
            self.assertEqual((work / "_tk_data" / "tk.tcl").read_text(), "native script fixture")

    def test_isolated_smoke_report_checks_standalone_assets_and_lifecycle(self):
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder, "report.json")
            self.assertEqual(launcher.smoke_test(str(report)), 0, report.read_text() if report.exists() else "")
            data = json.loads(report.read_text())
            self.assertTrue(data["success"])
            self.assertIn("HEIF thumbnail", data["checks"])
            self.assertIn("single-instance activation", data["checks"])
            self.assertIn("independent graceful shutdown", data["checks"])
            self.assertIn("splash and launcher artwork", data["checks"])
            with self.assertRaises(ValueError):
                launcher.smoke_test(str(report))


if __name__ == "__main__":
    unittest.main()
