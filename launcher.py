"""Double-click desktop entry point for MediaMongoose."""
import argparse
from contextlib import ExitStack
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import queue
import sys
import threading
import time
import webbrowser

VERSION = "0.2.0"
BRAND_BACKGROUND = "#edf7f6"


def documentation_url(filename):
    if getattr(sys, "frozen", False):
        path = Path(__file__).with_name("docs") / (Path(filename).stem + ".html")
        if not path.is_file():
            raise FileNotFoundError(f"The bundled documentation is missing: {path}")
        return path.as_uri()
    return "https://github.com/skottmckay/MediaMongoose/blob/main/" + filename


def logo_image(size, background=BRAND_BACKGROUND):
    from PIL import Image, ImageOps

    with Image.open(Path(__file__).with_name("logo.png")) as source:
        image = ImageOps.contain(source.convert("RGBA"), size, Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", size, background)
    canvas.alpha_composite(image, ((size[0] - image.width) // 2, (size[1] - image.height) // 2))
    return canvas.convert("RGB")


class StartupSplash:
    def __init__(self, root):
        import tkinter as tk
        from PIL import ImageTk

        self.window = tk.Toplevel(root, background=BRAND_BACKGROUND)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.image = ImageTk.PhotoImage(logo_image((360, 360)), master=self.window)
        tk.Label(self.window, image=self.image, background=BRAND_BACKGROUND).pack(padx=18, pady=(12, 0))
        tk.Label(self.window, text="Starting MediaMongoose...", background=BRAND_BACKGROUND,
                 foreground="#075563", font=("TkDefaultFont", 11)).pack(pady=(0, 18))
        self.window.update_idletasks()
        width, height = self.window.winfo_reqwidth(), self.window.winfo_reqheight()
        x = max(0, (self.window.winfo_screenwidth() - width) // 2)
        y = max(0, (self.window.winfo_screenheight() - height) // 2)
        self.window.geometry("%dx%d+%d+%d" % (width, height, x, y))
        self.window.deiconify()
        self.window.update()

    def close(self):
        if self.window is not None:
            self.window.destroy()
            self.window = None


class LibraryDirectoryDialog:
    # Not tkinter.simpledialog.Dialog: on macOS it calls a Tk 8-only window-style command removed in Tk 9.
    def __init__(self, parent):
        import tkinter as tk
        from tkinter import ttk

        self.result = None
        self.window = window = tk.Toplevel(parent)
        window.withdraw()
        window.title("Set up your media library")
        window.resizable(False, False)
        window.transient(parent)
        window.protocol("WM_DELETE_WINDOW", self.cancel)
        frame = ttk.Frame(window, padding=16)
        frame.grid(sticky="nsew")
        ttk.Label(frame, text="Enter the full path to an empty folder or an existing MediaMongoose library.",
                  wraplength=420).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        self.path = ttk.Entry(frame, width=50)
        self.path.grid(row=1, column=0, sticky="ew")
        ttk.Button(frame, text="Browse...", command=self.browse).grid(row=1, column=1, padx=(8, 0))
        buttons = ttk.Frame(frame)
        buttons.grid(row=2, column=0, columnspan=2, sticky="e", pady=(16, 0))
        ttk.Button(buttons, text="Cancel", command=self.cancel).pack(side="right")
        ttk.Button(buttons, text="OK", command=self.ok, default="active").pack(side="right", padx=(0, 8))
        window.bind("<Return>", lambda event: self.ok())
        window.bind("<Escape>", lambda event: self.cancel())
        window.update_idletasks()
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - window.winfo_reqwidth()) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - window.winfo_reqheight()) // 3)
        window.geometry("+%d+%d" % (x, y))
        window.deiconify()
        self.path.focus_set()

    def browse(self):
        from tkinter import filedialog

        directory = filedialog.askdirectory(parent=self.window, title="Choose a library folder", mustexist=True)
        if directory:
            self.path.delete(0, "end")
            self.path.insert(0, directory)

    def ok(self):
        from tkinter import messagebox

        if not self.path.get().strip():
            messagebox.showerror("Choose a library folder", "Enter a folder path or select Browse.",
                                 parent=self.window)
            return
        self.result = self.path.get()
        self.window.destroy()

    def cancel(self):
        self.result = None
        self.window.destroy()

    def show(self):
        self.window.wait_visibility()
        self.window.grab_set()
        self.window.wait_window()
        return self.result


def choose_library_directory(parent):
    return LibraryDirectoryDialog(parent).show()


class InfoWindow:
    def __init__(self, parent, tools, config_path, log_path):
        import tkinter as tk
        from tkinter import ttk

        self.window = window = tk.Toplevel(parent)
        window.title("MediaMongoose information")
        window.resizable(False, False)
        window.transient(parent)
        window.bind("<Escape>", lambda event: window.destroy())
        frame = ttk.Frame(window, padding=16)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Optional tools", font=("TkDefaultFont", 13, "bold")).pack(anchor="w")
        ttk.Label(frame, textvariable=tools, wraplength=560).pack(anchor="w", pady=(4, 12))
        ttk.Label(frame, text="Closing browser tabs leaves servers running. Stop here before changing libraries.",
                  wraplength=560).pack(anchor="w", pady=(0, 12))
        guides = ttk.Frame(frame)
        guides.pack(anchor="w", pady=(0, 12))
        for label, filename in (("User guide", "README.md"), ("Installation", "INSTALL.md")):
            ttk.Button(guides, text=label,
                       command=lambda name=filename: self.open_documentation(name)).pack(side="left", padx=(0, 8))
        self.paths = {}
        for label, value in (("Configuration", config_path), ("Diagnostics", log_path)):
            ttk.Label(frame, text=label, font=("TkDefaultFont", 13, "bold")).pack(anchor="w")
            field = ttk.Entry(frame, width=72)
            field.insert(0, str(value))
            field.configure(state="readonly")  # selectable for copying, not editable
            field.pack(anchor="w", fill="x", pady=(4, 12))
            self.paths[label] = field
        ttk.Button(frame, text="Close", command=window.destroy).pack(anchor="e")

    def open_documentation(self, filename):
        from tkinter import messagebox

        try:
            url = documentation_url(filename)
            if not webbrowser.open(url):
                raise RuntimeError(f"The default browser could not be opened. Open {url} manually.")
        except (OSError, RuntimeError, webbrowser.Error) as error:
            logging.exception("Could not open documentation")
            messagebox.showerror("Could not open documentation", str(error), parent=self.window)


class LauncherWindow:
    def __init__(self, root, owner, config_path, log_path, *, open_browser=True):
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk
        from PIL import ImageTk
        from launcher_runtime import ViewerProcess

        self.root, self.owner = root, owner
        self.messages, self.quitting = queue.Queue(), False
        self.open_browser, self.opened, self.errors = open_browser, {}, {}
        self.messagebox = messagebox
        self.services = {name: ViewerProcess(name, config_path) for name in ("standard", "preview")}
        self.controls = {}
        root.title("MediaMongoose")
        root.minsize(900, 620)
        root.protocol("WM_DELETE_WINDOW", self.quit)
        self.logo = ImageTk.PhotoImage(logo_image((260, 260)), master=root)
        self.icon = ImageTk.PhotoImage(logo_image((64, 64)), master=root)
        root.iconphoto(True, self.icon)
        artwork = tk.Frame(root, background=BRAND_BACKGROUND, width=260)
        artwork.pack(side="left", fill="y")
        artwork.pack_propagate(False)
        tk.Label(artwork, image=self.logo, background=BRAND_BACKGROUND).place(
            relx=0.5, rely=0.38, anchor="center")
        tk.Label(artwork, text="Your memories.\nYour library.", background=BRAND_BACKGROUND,
                 foreground="#075563", font=("TkDefaultFont", 15), justify="center").place(
                     relx=0.5, rely=0.68, anchor="center")
        frame = ttk.Frame(root, padding=18)
        frame.pack(side="left", fill="both", expand=True)
        ttk.Label(frame, text="MediaMongoose", font=("TkDefaultFont", 18, "bold")).pack(anchor="w")
        ttk.Label(frame, text="Your photos and videos, in your browser. Version " + VERSION).pack(anchor="w", pady=(2, 12))

        ttk.Style(root).configure("Launcher.TLabelframe.Label", font=("TkDefaultFont", 14, "bold"))
        for name, title in (("standard", "Library"), ("preview", "Preview a folder")):
            section = ttk.LabelFrame(frame, text=title, padding=12, style="Launcher.TLabelframe")
            section.pack(fill="x", pady=(0, 12))
            status, details = tk.StringVar(value="Stopped"), tk.StringVar(value="")
            ttk.Label(section, textvariable=status).pack(anchor="w")
            ttk.Label(section, textvariable=details, wraplength=590).pack(anchor="w", pady=(3, 8))
            bar = ttk.Frame(section)
            bar.pack(fill="x")
            if name == "standard":
                start = ttk.Button(bar, text="Start library", command=self.start_standard)
                start.pack(side="left")
                start.focus_set()
                ttk.Label(section, text="First run will ask you to choose an empty folder or an existing library.",
                          wraplength=590).pack(anchor="w", pady=(8, 0))
            else:
                start = ttk.Button(bar, text="Choose folder...", command=lambda: self.start_preview(filedialog))
                start.pack(side="left")
                ttk.Label(section, text="View and inspect media, delete and undo deletion. No editing or import.",
                          wraplength=590).pack(anchor="w", pady=(8, 0))
            browse = ttk.Button(bar, text="Open browser", command=lambda mode=name: self.browse(mode))
            browse.pack(side="left", padx=8)
            stop = ttk.Button(bar, text="Stop", command=lambda mode=name: self.stop(mode))
            stop.pack(side="left")
            self.controls[name] = {"start": start, "browse": browse, "stop": stop, "status": status, "details": details}
        self.dependencies = tk.StringVar(value="Checking optional video and panorama tools...")
        self.config_path, self.log_path, self.info = config_path, str(log_path), None
        footer = ttk.Frame(frame)
        footer.pack(fill="x")
        ttk.Button(footer, text="Quit", command=self.quit).pack(side="right")
        ttk.Button(footer, text="Info", command=self.show_info).pack(side="left")
        self.check_tools()
        root.bind("<Return>", lambda event: self.start_standard() if not self.quitting else None)
        self.tick()

    def show_info(self):
        if self.info is not None and self.info.window.winfo_exists():
            self.info.window.deiconify()
            self.info.window.lift()
            return
        self.info = InfoWindow(self.root, self.dependencies, self.config_path, self.log_path)

    def check_tools(self):
        from launcher_runtime import dependency_status
        def check():
            try:
                self.messages.put(("dependencies", dependency_status()))
            except Exception as error:
                logging.exception("Could not check external tools")
                self.messages.put(("dependencies", "Tool check failed: %s" % error))
        threading.Thread(target=check, name="tool-discovery", daemon=True).start()

    def start_standard(self):
        service = self.services["standard"]
        if self.quitting or service.snapshot()["state"] not in ("stopped", "error"):
            return
        directory = None
        try:
            os.lstat(service.config_path)
        except FileNotFoundError:
            directory = choose_library_directory(self.root)
            if not directory or self.quitting:
                return
        except OSError:
            pass  # Let startup report existing configuration problems through recovery.
        self._start("standard", default_directory=directory)

    def start_preview(self, dialog):
        if self.quitting:
            return
        folder = dialog.askdirectory(parent=self.root, title="Choose a folder to preview", mustexist=True)
        if folder:
            self._start("preview", folder)

    def _start(self, mode, folder=None, *, default_directory=None):
        try:
            self.services[mode].start(folder, default_directory=default_directory)
            self.opened.pop(mode, None)
            self.errors.pop(mode, None)
        except (OSError, ValueError, RuntimeError) as error:
            logging.exception("Could not start %s", mode)
            self.messagebox.showerror("Could not start viewer", str(error), parent=self.root)

    def stop(self, mode):
        self.services[mode].stop()

    def browse(self, mode):
        url = self.services[mode].snapshot()["url"]
        if not url:
            return
        def open_page():
            try:
                if not webbrowser.open(url):
                    raise RuntimeError("The default browser could not be opened. Open %s manually." % url)
            except Exception as error:
                logging.exception("Could not open browser")
                self.messages.put(("error", str(error)))
        threading.Thread(target=open_page, name="open-browser", daemon=True).start()

    def focus(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def quit(self):
        if self.quitting:
            return
        running = sum(s.snapshot()["state"] not in ("stopped", "error") or s.httpd is not None
                      for s in self.services.values())
        if running and not self.messagebox.askokcancel(
                "Stop viewer and quit?" if running == 1 else "Stop viewers and quit?",
                ("The viewer will stop." if running == 1 else "Both viewers will stop.")
                + " Active imports finish the current safe step and can be resumed "
                "next time. This can take time for large files or conversions. Deletion Undo history will be lost.",
                parent=self.root):
            return
        self.quitting = True
        for service in self.services.values():
            service.stop()

    def tick(self):
        from tkinter import TclError
        try:
            while True:
                kind, text = self.messages.get_nowait()
                if kind == "dependencies":
                    self.dependencies.set(text)
                else:
                    self.messagebox.showerror("MediaMongoose", text, parent=self.root)
        except queue.Empty:
            pass
        if self.owner.focus_requested.is_set():
            self.owner.focus_requested.clear()
            self.focus()
        stopped = True
        for name, service in self.services.items():
            snapshot = service.snapshot()
            phase = snapshot["state"]
            controls = self.controls[name]
            active = phase in ("starting", "running", "stopping")
            controls["start"].configure(state="disabled" if active or self.quitting else "normal")
            controls["browse"].configure(state="normal" if phase == "running" and not self.quitting else "disabled")
            controls["stop"].configure(state="normal" if service.httpd is not None and phase != "stopping" else "disabled")
            controls["status"].set(phase.capitalize() + (": " + snapshot["url"] if snapshot["url"] else ""))
            controls["details"].set(snapshot["error"] or service.details() or snapshot["folder"])
            if phase == "running" and self.opened.get(name) != snapshot["url"]:
                self.opened[name] = snapshot["url"]
                if self.open_browser and not self.quitting:
                    self.browse(name)
            if phase == "error" and self.errors.get(name) != snapshot["error"]:
                self.errors[name] = snapshot["error"]
                self.messagebox.showerror("Viewer error", snapshot["error"], parent=self.root)
            if phase != "stopped" and (phase != "error" or service.httpd is not None):
                stopped = False
            if service.worker and service.worker.is_alive():
                stopped = False
        if self.quitting and stopped:
            self.root.destroy()
            return
        try:
            self.root.after(200, self.tick)
        except TclError:
            logging.exception("Launcher window closed before shutdown completed")
            raise


def _check_native_splash():
    import tkinter as tk

    try:
        root = tk.Tk()
        try:
            root.withdraw()
            StartupSplash(root).close()
            LibraryDirectoryDialog(root).cancel()
            InfoWindow(root, tk.StringVar(master=root, value="tools"), "config.json", "launcher.log").window.destroy()
        finally:
            root.destroy()
    except tk.TclError as error:
        raise RuntimeError(f"Native Tcl/Tk splash/setup dialog startup failed: {error}") from error


def _stop_smoke_viewer(service):
    service.stop()
    worker = service.worker
    if worker is not None:
        worker.join(30)
    status = service.snapshot()
    worker_alive = worker is not None and worker.is_alive()
    if status["state"] != "stopped" or worker_alive:
        detail = f": {status['error']}" if status["error"] else ""
        raise RuntimeError(f"{service.mode.capitalize()} did not stop cleanly "
                           f"(state: {status['state']}, worker alive: {worker_alive}){detail}")


def _wait_smoke_viewer(service, timeout=30):
    import traceback

    deadline = time.monotonic() + timeout
    while True:
        status = service.snapshot()
        if status["state"] != "starting":
            if status["state"] != "running":
                raise RuntimeError(f"{service.mode.capitalize()} did not start "
                                   f"(state: {status['state']}): {status['error']}")
            return
        if time.monotonic() > deadline:
            worker = service.worker
            frame = sys._current_frames().get(worker.ident) if worker is not None else None
            stack = "".join(traceback.format_stack(frame)) if frame is not None else "No startup worker stack available."
            raise RuntimeError(f"{service.mode.capitalize()} server startup timed out "
                               f"(state: {status['state']}). Startup worker stack:\n{stack}")
        time.sleep(.02)


def smoke_test(report_path):
    """Verify a frozen directory without opening any real library/config or relying on installed tools."""
    report_path = Path(report_path)
    if not report_path.is_absolute() or report_path.exists():
        raise ValueError("Smoke report must be a new absolute file path.")
    report = {"version": VERSION, "platform": sys.platform, "frozen": bool(getattr(sys, "frozen", False)),
              "checks": [], "success": False}
    try:
        import tempfile
        import urllib.request
        from PIL import Image
        import pillow_heif
        import places
        from launcher_runtime import SingleInstance, ViewerProcess
        from json_files import write_json

        logo = logo_image((360, 360))
        if logo.size != (360, 360) or len(logo.getcolors(360 * 360)) < 2:
            raise RuntimeError("The packaged splash/background logo could not be rendered.")
        report["checks"].append("splash and launcher artwork")
        if report["frozen"]:
            _check_native_splash()
            report["checks"].append("native Tcl/Tk splash and setup dialog")
            for filename in ("README.md", "INSTALL.md", "DEVELOPER.md"):
                documentation_url(filename)
            report["checks"].append("offline documentation")
        with tempfile.TemporaryDirectory(prefix="mediamongoose-bundle-check-") as temporary, ExitStack() as cleanup:
            base = Path(temporary)
            owner, second = SingleInstance(base / "owner"), SingleInstance(base / "owner")
            standard = ViewerProcess("standard", str(base / "app" / "config.json"))
            preview = ViewerProcess("preview", str(base / "app" / "config.json"))
            cleanup.callback(owner.close)
            cleanup.callback(second.close)
            cleanup.callback(_stop_smoke_viewer, standard)
            try:
                if not owner.acquire() or second.acquire() or not owner.focus_requested.wait(2):
                    raise RuntimeError("Single-instance activation failed.")
                report["checks"].append("single-instance activation")
                folder = base / "photos"
                folder.mkdir()
                pillow_heif.register_heif_opener()
                Image.new("RGB", (32, 24), (10, 100, 160)).save(folder / "photo.heic", format="HEIF")
                write_json(str(folder / "photo.json"), {"id": "fixture", "file": "photo.heic",
                                                       "date_taken": "2017-01-15T09:28:36+09:00"})
                standard.start(port=0)
                preview.start(str(folder), port=0)
                for service in (standard, preview):
                    _wait_smoke_viewer(service)
                def get(service, path):
                    with urllib.request.urlopen(service.snapshot()["url"] + path, timeout=10) as response:
                        return response.read()
                if json.loads(get(standard, "api/status"))["state"] != "setup":
                    raise RuntimeError("First-run setup was not served.")
                deadline = time.monotonic() + 30
                while json.loads(get(preview, "api/status"))["state"] != "ready":
                    if time.monotonic() > deadline:
                        raise RuntimeError("Preview scan timed out.")
                    time.sleep(.02)
                row = json.loads(get(preview, "api/index"))["items"][0]
                if not get(preview, "thumb/" + row[0]).startswith(b"\xff\xd8"):
                    raise RuntimeError("HEIF thumbnail decoder failed.")
                if b"setupLibrary" not in get(standard, "setup.js") or b"initImport" not in get(standard, "imports.js"):
                    raise RuntimeError("Packaged static assets are incomplete.")
                places._nearest(-27.47, 153.02)  # surface missing native modules/data in the smoke report
                if not places.describe(-27.47, 153.02):
                    raise RuntimeError("Offline reverse-geocoding data is missing.")
                report["checks"].extend(["simultaneous Standard/Preview", "first-run setup", "static assets",
                                         "HEIF thumbnail", "offline geocoding"])
            finally:
                _stop_smoke_viewer(preview)
            if json.loads(get(standard, "api/status"))["state"] != "setup":
                raise RuntimeError("Stopping Preview affected Standard.")
            if Path(standard.config_path).exists():
                raise RuntimeError("Smoke check unexpectedly created a config.")
        report["checks"].append("independent graceful shutdown")
        report["success"] = True
    except Exception as error:
        report["error"] = "%s: %s" % (type(error).__name__, error)
        logging.exception("Standalone smoke test failed")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
    return 0 if report["success"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="MediaMongoose desktop launcher")
    parser.add_argument("--config", help="use a separate configuration file")
    parser.add_argument("--no-browser", action="store_true", help="start servers without automatically opening a browser")
    parser.add_argument("--smoke-test", metavar="REPORT", help="run an isolated packaging check and write a new JSON report")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args(argv)
    if args.smoke_test:
        return smoke_test(args.smoke_test)

    import config
    import tkinter as tk
    from tkinter import messagebox
    path = os.path.abspath(args.config or os.path.join(config.APP_DIR, "config.json"))
    root = tk.Tk()
    root.withdraw()
    owner, stream, splash = None, None, None
    try:
        splash = StartupSplash(root)
        from launcher_runtime import SingleInstance
        owner = SingleInstance(config.APP_DIR)
        if not owner.acquire():
            splash.close()
            root.destroy()
            return 0
        log_path = Path(os.path.dirname(path), "logs", "launcher.log")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(log_path, maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logging.getLogger().addHandler(handler)
        logging.getLogger().setLevel(logging.INFO)
        def callback_error(kind, error, traceback):
            logging.error("Launcher action failed", exc_info=(kind, error, traceback))
            messagebox.showerror("MediaMongoose action failed",
                                 "%s\n\nDiagnostics: %s" % (error, log_path), parent=root)
        root.report_callback_exception = callback_error
        # Frozen windowed applications do not have stdout/stderr. Preserve native diagnostics in the log.
        if sys.stderr is None or sys.stdout is None:
            stream = log_path.with_name("server.log").open("a", encoding="utf-8", buffering=1)
            if sys.stderr is None:
                sys.stderr = stream
            if sys.stdout is None:
                sys.stdout = stream
        window = LauncherWindow(root, owner, path, log_path, open_browser=not args.no_browser)
        logging.info("MediaMongoose %s launcher started", VERSION)
        root.deiconify()
        root.after_idle(splash.close)
        root.mainloop()
        if not window.quitting:
            raise RuntimeError("Launcher exited before its servers were stopped.")
        return 0
    except Exception as error:
        logging.exception("Desktop launcher failed")
        if splash is not None:
            splash.close()
        messagebox.showerror("MediaMongoose could not start", str(error), parent=root)
        root.destroy()
        return 1
    finally:
        if owner is not None:
            owner.close()
        if stream:
            stream.flush()


if __name__ == "__main__":
    raise SystemExit(main())
