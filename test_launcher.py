from concurrent.futures import ThreadPoolExecutor
import contextlib
import hashlib
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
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


class LauncherWindowTests(unittest.TestCase):
    def test_documentation_errors_are_logged_and_shown_without_silent_fallback(self):
        from tkinter import messagebox
        for problem in ("browser refused", "browser failed", "missing bundled guide"):
            with self.subTest(problem=problem), tempfile.TemporaryDirectory() as folder:
                info = launcher.InfoWindow.__new__(launcher.InfoWindow)
                info.window = mock.sentinel.window
                frozen = problem == "missing bundled guide"
                with mock.patch.object(launcher, "__file__", str(Path(folder, "launcher.py"))), \
                        mock.patch.object(sys, "frozen", frozen, create=True), \
                        mock.patch.object(launcher.webbrowser, "open", return_value=False) as browser, \
                        mock.patch.object(messagebox, "showerror") as notify, \
                        self.assertLogs(level="ERROR") as logged:
                    if problem == "browser failed":
                        browser.side_effect = OSError("browser unavailable")
                    info.open_documentation("README.md")
                notify.assert_called_once()
                self.assertEqual(notify.call_args.kwargs["parent"], mock.sentinel.window)
                self.assertIn("Could not open documentation", logged.output[0])
                if frozen:
                    browser.assert_not_called()
                    self.assertIn("bundled documentation is missing", notify.call_args.args[1])
                else:
                    browser.assert_called_once()

    def test_quit_confirmation_counts_only_active_viewers(self):
        for count, wording in enumerate((None, "The viewer will stop.", "Both viewers will stop.")):
            with self.subTest(count=count):
                window = launcher.LauncherWindow.__new__(launcher.LauncherWindow)
                window.root = mock.sentinel.root
                window.quitting = False
                window.messagebox = mock.Mock()
                window.services = {}
                for index, name in enumerate(("standard", "preview")):
                    service = mock.Mock(httpd=None)
                    service.snapshot.return_value = {"state": "running" if index < count else "stopped"}
                    window.services[name] = service
                window.quit()
                prompt = window.messagebox.askokcancel
                if wording:
                    prompt.assert_called_once()
                    self.assertTrue(prompt.call_args.args[1].startswith(wording))
                else:
                    prompt.assert_not_called()
                self.assertTrue(window.quitting)
                for service in window.services.values():
                    service.stop.assert_called_once_with()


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

    def test_first_start_uses_native_selection_and_leaves_cancelled_setup_untouched(self):
        window = launcher.LauncherWindow.__new__(launcher.LauncherWindow)
        window.quitting = False
        window.root = mock.sentinel.root
        window.services = {"standard": self.standard}
        window.opened, window.errors = {}, {}
        with mock.patch.object(launcher, "choose_library_directory", return_value=None):
            window.start_standard()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.standard.snapshot()["state"], "stopped")

        mixed = self.folder()
        empty = self.base / "New library"
        empty.mkdir()
        start = self.standard.start
        with (mock.patch.object(self.standard, "start",
                                side_effect=lambda folder, **kwargs: start(folder, port=0, **kwargs)),
              mock.patch.object(launcher, "choose_library_directory", side_effect=[str(mixed), str(empty)])):
            window.start_standard()
            self.assertIn("import this folder", wait(self.standard, "error")["error"])
            self.assertFalse(self.path.exists())
            self.standard.worker.join(5)
            window.start_standard()
            wait(self.standard, "running")
        self.assertEqual(config.load(str(self.path)).root, str(empty))
        self.assertEqual({entry.name for entry in empty.iterdir()}, {"Media", "Collections"})

    def test_library_directory_dialog_builds_with_native_tk_and_returns_entered_or_browsed_path(self):
        import tkinter
        from tkinter import filedialog, messagebox
        root = tkinter.Tk()
        root.withdraw()
        try:
            dialog = launcher.LibraryDirectoryDialog(root)
            with mock.patch.object(messagebox, "showerror") as error:
                dialog.ok()
            error.assert_called_once()
            self.assertTrue(dialog.window.winfo_exists())
            with mock.patch.object(filedialog, "askdirectory", return_value="/Volumes/Photos/My \\ library"):
                dialog.browse()
            dialog.ok()
            self.assertEqual(dialog.result, "/Volumes/Photos/My \\ library")
            self.assertFalse(dialog.window.winfo_exists())

            dialog = launcher.LibraryDirectoryDialog(root)
            dialog.path.insert(0, " typed path ")
            dialog.cancel()
            self.assertIsNone(dialog.result)
        finally:
            root.destroy()

    def test_info_window_shows_live_tool_status_and_copyable_paths(self):
        import tkinter
        root = tkinter.Tk()
        root.withdraw()
        try:
            tools = tkinter.StringVar(master=root, value="Checking...")
            info = launcher.InfoWindow(root, tools, "/Config dir/config.json", "/Logs/launcher.log")
            label = [w for w in info.window.winfo_children()[0].winfo_children()
                     if str(w.cget("textvariable") if "textvariable" in w.keys() else "") == str(tools)]
            tools.set("Video tools available: FFmpeg and ffprobe.")
            self.assertEqual(label[0].cget("text"), "Video tools available: FFmpeg and ffprobe.")
            self.assertEqual({name: field.get() for name, field in info.paths.items()},
                             {"Configuration": "/Config dir/config.json", "Diagnostics": "/Logs/launcher.log"})
            self.assertEqual(str(info.paths["Configuration"].cget("state")), "readonly")
            buttons = {child.cget("text"): child
                       for frame in info.window.winfo_children()[0].winfo_children()
                       for child in frame.winfo_children() if isinstance(child, tkinter.ttk.Button)}
            for frozen in (False, True):
                with self.subTest(frozen=frozen), tempfile.TemporaryDirectory(prefix="guide with spaces ") as folder:
                    module = Path(folder, "launcher.py")
                    (module.parent / "docs").mkdir()
                    for name in ("README", "INSTALL"):
                        (module.parent / "docs" / (name + ".html")).write_text("<html>Offline guide</html>")
                    with mock.patch.object(sys, "frozen", frozen, create=True), \
                            mock.patch.object(launcher, "__file__", str(module)), \
                            mock.patch.object(launcher.webbrowser, "open", return_value=True) as browser:
                        for label, name in (("User guide", "README"), ("Installation", "INSTALL")):
                            buttons[label].invoke()
                            expected = ((module.parent / "docs" / (name + ".html")).as_uri() if frozen else
                                        "https://github.com/skottmckay/MediaMongoose/blob/main/" + name + ".md")
                            self.assertEqual(browser.call_args.args, (expected,))
                        self.assertEqual(browser.call_count, 2)
        finally:
            root.destroy()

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
            self.assertEqual(self.standard.snapshot()["state"], "stopping")
            self.assertFalse(self.standard.stop())
            self.assertEqual(self.standard.snapshot()["url"], "")
            release.set()
            wait(self.standard, "stopped")
            self.standard.worker.join(5)
        self.assertIsNone(self.standard.httpd)

    def test_stop_drains_setup_confirmation_before_closing_the_activated_app(self):
        self.standard.start(port=0)
        url = wait(self.standard, "running")["url"]
        httpd = self.standard.httpd
        entered, release, closing = threading.Event(), threading.Event(), threading.Event()
        initialize, close_server, close_app = config.initialize, httpd.server_close, runtime.server.App.close
        closed_apps = []

        def delayed(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("setup test timed out")
            return initialize(*args, **kwargs)

        def observe_server_close():
            closing.set()
            close_server()

        def observe_app_close(app):
            close_app(app)
            closed_apps.append(app)

        root = str(self.base / "library")
        checked = config.inspect_directory(root, str(self.path.parent), create=True)
        body = {"root": root, "revision": checked["revision"], "create": True,
                "token": get(self.standard)["setup_token"]}

        def confirm():
            request = urllib.request.Request(url + "api/setup", json.dumps(body).encode("utf-8"),
                                             {"X-Viewer": "1", "Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=5) as response:
                return json.load(response)

        with mock.patch.object(config, "initialize", side_effect=delayed), \
                mock.patch.object(httpd, "server_close", side_effect=observe_server_close), \
                mock.patch.object(runtime.server.App, "close", observe_app_close), ThreadPoolExecutor(1) as pool:
            request = pool.submit(confirm)
            try:
                self.assertTrue(entered.wait(5))
                self.assertTrue(self.standard.stop())
                self.assertTrue(closing.wait(5))
                self.standard.worker.join(.1)
                self.assertEqual(self.standard.snapshot()["state"], "stopping")
                self.assertEqual(closed_apps, [])
            finally:
                release.set()
            self.assertTrue(request.result(5)["started"])
            wait(self.standard, "stopped")
        self.assertEqual(closed_apps, [httpd.app])
        self.assertEqual(config.load(str(self.path)).root, root)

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
        with mock.patch.object(self.standard.httpd, "handle_error") as handle_error:
            self.standard.stop()
            wait(self.standard, "stopped", timeout=5)
            handle_error.assert_not_called()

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
    def test_smoke_startup_timeout_identifies_the_blocked_owned_worker(self):
        with tempfile.TemporaryDirectory() as folder:
            service = runtime.ViewerProcess("standard", str(Path(folder, "config.json")))
            entered, release = threading.Event(), threading.Event()
            make_server = runtime.server.make_setup_server

            def blocked_setup(*args, **kwargs):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("blocked startup fixture was not released")
                return make_server(*args, **kwargs)

            with mock.patch.object(runtime.server, "make_setup_server", side_effect=blocked_setup):
                service.start(port=0)
                try:
                    self.assertTrue(entered.wait(5))
                    with self.assertRaises(RuntimeError) as error:
                        launcher._wait_smoke_viewer(service, timeout=.05)
                    self.assertIn("Standard server startup timed out (state: starting)", str(error.exception))
                    self.assertIn("blocked_setup", str(error.exception))
                    self.assertIn("make_setup_server", str(error.exception))
                    self.assertEqual(service.snapshot()["state"], "starting")
                finally:
                    release.set()
                    launcher._stop_smoke_viewer(service)
            self.assertEqual(service.snapshot()["state"], "stopped")

    @unittest.skipUnless(importlib.util.find_spec("markdown"), "Markdown is a build-only dependency")
    def test_bundled_guides_render_tables_code_anchors_and_offline_navigation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in build_app.DOCUMENTATION:
                (root / name).write_text("""# Guide

## Dependencies

[Install](INSTALL.md#dependencies) [Guide](./README.md) [Developer](DEVELOPER.md#testing)
[Source](launcher.py) [External](https://example.com/page) [Section](#dependencies)

| Tool | Use |
| --- | --- |
| FFmpeg | Video |

```powershell
Write-Output "<hello>"
```
""", encoding="utf-8")
            output = root / "docs"
            with mock.patch.object(build_app, "ROOT", root):
                build_app.render_documentation(output, "1.2.3")
            self.assertEqual({path.name for path in output.iterdir()},
                             {"README.html", "INSTALL.html", "DEVELOPER.html"})
            for page in output.iterdir():
                text = page.read_text(encoding="utf-8")
                self.assertIn("<table>", text)
                self.assertIn('<pre><code class="language-powershell">', text)
                self.assertIn("&lt;hello&gt;", text)
                self.assertIn('id="dependencies"', text)
                for href in ("INSTALL.html#dependencies", "README.html", "DEVELOPER.html#testing",
                             "https://github.com/skottmckay/MediaMongoose/blob/v1.2.3/launcher.py",
                             "https://example.com/page", "#dependencies"):
                    self.assertIn('href="' + href + '"', text)
                self.assertIn("MediaMongoose 1.2.3", text)

    def test_release_tag_must_match_the_literal_app_version(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "launcher.py").write_text('VERSION = "1.2.3"\n', encoding="utf-8")
            with mock.patch.object(build_app, "ROOT", root):
                self.assertEqual(build_app.launcher_version(), "1.2.3")
                self.assertEqual(build_app.launcher_version("v1.2.3"), "1.2.3")
                for tag in ("v1.2.4", "1.2.3", "main", "v1.2.3\n"):
                    with self.subTest(tag=tag), self.assertRaisesRegex(ValueError, "must match"):
                        build_app.launcher_version(tag)

    def _zip_fixture(self, base):
        root, dist, work = base / "source", base / "dist", base / "work"
        resources = dist / "MediaMongoose" / "_internal"
        for name in ("LICENSE", "logo.png", "photos_sidecar.mako", "static/app.js"):
            source = root / name
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(("fixture " + name).encode())
            output = resources / name
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, output)
        work.mkdir()
        for name in build_app.DOCUMENTATION:
            source = work / "docs" / (Path(name).stem + ".html")
            source.parent.mkdir(exist_ok=True)
            source.write_text("<html>Current guide</html>", encoding="utf-8")
            output = resources / "docs" / source.name
            output.parent.mkdir(exist_ok=True)
            shutil.copyfile(source, output)
        inventory = dist / "MediaMongoose-1.2.3-windows-x64-unsigned.dependencies.json"
        inventory.write_text('{"version": "1.2.3"}', encoding="utf-8")
        (resources / "third_party").mkdir()
        shutil.copyfile(inventory, resources / "third_party" / "dependencies.json")
        (dist / "MediaMongoose" / "MediaMongoose.exe").write_bytes(b"fixture executable")
        archive = dist / "MediaMongoose-1.2.3-windows-x64-unsigned.zip"
        build_app.archive_app(dist / "MediaMongoose", archive, "windows-x64")
        return root, archive, inventory, work

    def test_zip_verification_runs_the_extracted_app_and_exports_bound_smoke_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            root, archive, inventory, work = self._zip_fixture(Path(folder))

            def smoke(command, **kwargs):
                self.assertEqual(command, [str(work / "zip-check" / "MediaMongoose" / "MediaMongoose.exe"),
                                           "--smoke-test", str(work / "smoke-report.json")])
                self.assertEqual(kwargs, {"check": True, "timeout": 120})
                Path(command[2]).write_text(json.dumps({"success": True, "frozen": True,
                                                       "version": "1.2.3", "platform": "win32"}))

            with mock.patch.object(build_app, "ROOT", root), \
                    mock.patch.object(build_app.subprocess, "run", side_effect=smoke):
                report = build_app.verify_package(archive, inventory, work, "windows-x64", "1.2.3")
            data = json.loads(report.read_text())
            self.assertEqual((data["archive"], data["target"]), (archive.name, "windows-x64"))
            self.assertTrue(archive.with_suffix(".zip.sha256").read_text().startswith(data["sha256"] + "  "))
            self.assertEqual(report.parent, work)
            self.assertFalse(archive.with_suffix(".smoke-report.json").exists())
            preview = work / "zip-check"
            manifest = preview / (archive.stem + ".files.sha256")
            self.assertEqual({path.name for path in preview.iterdir()},
                             {"MediaMongoose", inventory.name, manifest.name})
            self.assertEqual((preview / inventory.name).read_bytes(), inventory.read_bytes())
            checksums = {}
            for line in manifest.read_text(encoding="utf-8").splitlines():
                digest, relative = line.split("  ", 1)
                self.assertEqual(hashlib.sha256((preview / relative).read_bytes()).hexdigest(), digest)
                checksums[relative] = digest
            self.assertEqual(set(checksums),
                             {path.relative_to(preview).as_posix() for path in preview.rglob("*")
                              if path.is_file() and path != manifest})
            self.assertIn("MediaMongoose/MediaMongoose.exe", checksums)
            self.assertIn("MediaMongoose/_internal/static/app.js", checksums)
            self.assertIn("MediaMongoose/_internal/docs/README.html", checksums)

    def test_zip_verification_rejects_corruption_and_stale_assets_before_launching(self):
        for problem in ("checksum", "static asset", "inventory", "documentation"):
            with self.subTest(problem=problem), tempfile.TemporaryDirectory() as folder:
                root, archive, inventory, work = self._zip_fixture(Path(folder))
                if problem == "checksum":
                    with archive.open("ab") as output:
                        output.write(b"changed")
                elif problem == "static asset":
                    (root / "static" / "app.js").write_bytes(b"new source revision")
                elif problem == "inventory":
                    inventory.write_text('{"version": "different"}')
                else:
                    (work / "docs" / "README.html").write_text("<html>New guide</html>")
                with mock.patch.object(build_app, "ROOT", root), \
                        mock.patch.object(build_app.subprocess, "run") as run:
                    with self.assertRaisesRegex(ValueError, "checksum|stale or incorrect"):
                        build_app.verify_package(archive, inventory, work, "windows-x64", "1.2.3")
                run.assert_not_called()
                self.assertFalse((work / (archive.stem + ".smoke-report.json")).exists())

    def test_zip_verification_rejects_failed_unfrozen_or_mismatched_smoke_reports(self):
        for invalid in ({"success": False}, {"frozen": False}, {"version": "0.0.0"}, {"platform": "darwin"}):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as folder:
                root, archive, inventory, work = self._zip_fixture(Path(folder))

                def smoke(command, **kwargs):
                    Path(command[2]).write_text(json.dumps({"success": True, "frozen": True,
                                                           "version": "1.2.3", "platform": "win32", **invalid}))

                with mock.patch.object(build_app, "ROOT", root), \
                        mock.patch.object(build_app.subprocess, "run", side_effect=smoke):
                    with self.assertRaisesRegex(ValueError, "smoke report failed"):
                        build_app.verify_package(archive, inventory, work, "windows-x64", "1.2.3")
                self.assertFalse((work / (archive.stem + ".smoke-report.json")).exists())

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

    def test_app_icon_is_generated_from_logo_and_referenced_by_spec(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as folder:
            for target, suffix, largest in (("macos-arm64", ".icns", 1024), ("windows-x64", ".ico", 256)):
                icon = build_app.write_app_icon(folder, target)
                self.assertEqual(icon.suffix, suffix)
                with Image.open(icon) as image:
                    self.assertEqual(max(image.size), largest)
                    image = image.convert("RGBA")
                    self.assertEqual(image.getpixel((0, 0))[3], 0)
                    self.assertEqual(image.getpixel((largest // 2, largest // 2))[3], 255)
                spec = build_app.spec_text(Path(folder, "notices"), "9.9", target, icon=icon)
                self.assertIn(f"icon={str(icon)!r}", spec)
                self.assertIn('(str(root / "photos_sidecar.mako"), ".")', spec)

    def _fake_build(self, root, pyinstaller_ok=True):
        def run(command, **kwargs):
            if "PyInstaller" in command:
                if not pyinstaller_ok:
                    raise build_app.subprocess.CalledProcessError(1, command)
                staged = Path(command[command.index("--distpath") + 1]) / "MediaMongoose.app"
                (staged / "Contents" / "MacOS").mkdir(parents=True)
                (staged / "Contents" / "MacOS" / "MediaMongoose").write_text("new")
            return mock.Mock(returncode=0)

        def notices(destination, version, target):
            destination.mkdir(parents=True)
            (destination / "inventory.json").write_text("{}")
            return destination / "inventory.json"

        def archive(application, archive_path, target):
            archive_path.write_text("zip")
            checksum = archive_path.with_suffix(".zip.sha256")
            checksum.write_text("sum")
            return checksum

        return [mock.patch.object(build_app, "ROOT", root),
                mock.patch.object(build_app, "native_target", return_value="macos-arm64"),
                mock.patch.object(build_app, "launcher_version", return_value="9.9"),
                mock.patch.object(build_app, "check_dependencies"),
                mock.patch.object(build_app, "dependency_notices", side_effect=notices),
                mock.patch.object(build_app, "render_documentation"),
                mock.patch.object(build_app, "tkinter_resources", return_value=[]),
                mock.patch.object(build_app, "write_app_icon", return_value=None),
                mock.patch.object(build_app, "archive_app", side_effect=archive),
                mock.patch.object(build_app.subprocess, "run", side_effect=run),
                mock.patch.object(build_app.sys, "version_info", (3, 13, 0))]

    def _run_build(self, root, argv=(), pyinstaller_ok=True):
        with contextlib.ExitStack() as stack:
            for patch in self._fake_build(root, pyinstaller_ok):
                stack.enter_context(patch)
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            try:
                return build_app.main(list(argv))
            except SystemExit as exit_:
                return exit_.code

    def test_default_build_replaces_previous_package_only_after_success(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            package = root / "package" / "macos-arm64"
            (package / "older" / "MediaMongoose.app").mkdir(parents=True)
            (package / "MediaMongoose-0.1-macos-arm64-unsigned.zip").write_text("old")
            (root / "build" / "macos-arm64" / "stale").mkdir(parents=True)

            with mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(self._run_build(root, pyinstaller_ok=False), 1)
            self.assertTrue((package / "older").is_dir())

            self.assertEqual(self._run_build(root), 0)
            self.assertEqual(sorted(path.name for path in package.iterdir()),
                             ["MediaMongoose-9.9-macos-arm64-unsigned.dependencies.json",
                              "MediaMongoose-9.9-macos-arm64-unsigned.zip",
                              "MediaMongoose-9.9-macos-arm64-unsigned.zip.sha256",
                              "MediaMongoose.app"])
            self.assertFalse((root / "build" / "macos-arm64" / "stale").exists())

    def test_custom_build_paths_are_never_cleared(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            dist = root / "custom-dist"
            (dist / "MediaMongoose.app").mkdir(parents=True)
            work = root / "custom-work"
            with mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(self._run_build(root, ["--dist-dir", str(dist), "--work-dir", str(work)]), 1)
            self.assertTrue((dist / "MediaMongoose.app").is_dir())
            (work / "keep").mkdir(parents=True)
            with mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(self._run_build(root, ["--dist-dir", str(root / "new-dist"),
                                                        "--work-dir", str(work)]), 1)
            self.assertTrue((work / "keep").is_dir())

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

    def test_smoke_reports_failure_when_standard_shutdown_does_not_finish_cleanly(self):
        stop = runtime.ViewerProcess._stop

        def failing_standard_stop(service):
            stop(service)
            if service.mode == "standard":
                with service.lock:
                    service.state, service.error = "error", "shutdown failure fixture"

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(runtime.ViewerProcess, "_stop", failing_standard_stop):
            report = Path(folder, "report.json")
            self.assertEqual(launcher.smoke_test(str(report)), 1)
            data = json.loads(report.read_text())
            self.assertFalse(data["success"])
            self.assertIn("Standard did not stop cleanly", data["error"])

    def test_frozen_smoke_fails_on_tk_initialization_errors(self):
        import tkinter
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(tkinter, "Tk", side_effect=tkinter.TclError("Tk unavailable fixture")):
            report = Path(folder, "report.json")
            self.assertEqual(launcher.smoke_test(str(report)), 1)
            data = json.loads(report.read_text())
            self.assertTrue(data["frozen"])
            self.assertFalse(data["success"])
            self.assertIn("Tcl/Tk splash/setup dialog startup failed", data["error"])

if __name__ == "__main__":
    unittest.main()
