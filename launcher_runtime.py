"""Owned viewer lifecycles and per-user launcher activation; no native UI dependencies."""
import errno
import http.client
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import sys
import threading
import time

import apple_photos
import config
import panorama
import programs
import server

LOG = logging.getLogger(__name__)


class SingleInstance:
    """Hold an OS file lock and accept only authenticated activation requests on loopback."""
    def __init__(self, directory):
        self.path = Path(directory, "launcher.lock")
        self.file = self.listener = self.thread = None
        self.focus_requested = threading.Event()
        self.stopping = threading.Event()
        self.token = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        try:
            if self.path.stat().st_size == 0:
                handle.write(b"\n")
                handle.flush()
            handle.seek(0)
            try:
                if sys.platform == "win32":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                self._notify(handle)
                handle.close()
                return False
            self.file = handle
            if sys.platform != "win32":
                os.chmod(self.path, 0o600)
            self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.listener.bind(("127.0.0.1", 0))
            self.listener.listen(4)
            self.listener.settimeout(0.25)
            self.token = secrets.token_urlsafe(32)
            record = {"port": self.listener.getsockname()[1], "token": self.token, "pid": os.getpid()}
            handle.seek(1)
            handle.truncate()
            handle.write(json.dumps(record).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
            self.thread = threading.Thread(target=self._listen, name="launcher-activation", daemon=True)
            self.thread.start()
            return True
        except Exception:
            if self.file is not None:
                self.close()
            else:
                handle.close()
            raise

    def _notify(self, handle):
        deadline = time.monotonic() + 3
        error = None
        while time.monotonic() < deadline:
            try:
                handle.seek(1)
                record = json.loads(handle.read(4096))
                if (type(record.get("port")) is not int or not 1 <= record["port"] <= 65535
                        or not isinstance(record.get("token"), str)):
                    raise ValueError("invalid launcher activation record")
                with socket.create_connection(("127.0.0.1", record["port"]), timeout=0.5) as connection:
                    connection.sendall(json.dumps({"action": "focus", "token": record["token"]}).encode() + b"\n")
                    if connection.recv(16) != b"ok\n":
                        raise ValueError("existing launcher rejected activation")
                return
            except (OSError, ValueError) as found:
                error = found
                time.sleep(0.05)
        raise RuntimeError("MediaMongoose is already running but could not be activated. "
                           "Close its existing window and try again. No processes were stopped. %s" % error)

    def _listen(self):
        while not self.stopping.is_set():
            try:
                connection, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                if not self.stopping.is_set():
                    LOG.exception("Launcher activation listener failed")
                return
            with connection:
                connection.settimeout(1)
                try:
                    content = bytearray()
                    while b"\n" not in content and len(content) <= 4096:
                        chunk = connection.recv(4096 - len(content) + 1)
                        if not chunk:
                            break
                        content.extend(chunk)
                    if len(content) > 4096:
                        raise ValueError("activation request too large")
                    value = json.loads(content)
                    if (not isinstance(value, dict) or value.get("action") != "focus"
                            or not isinstance(value.get("token"), str)
                            or not secrets.compare_digest(value["token"], self.token)):
                        raise ValueError("invalid activation request")
                    self.focus_requested.set()
                    connection.sendall(b"ok\n")
                except (OSError, ValueError) as error:
                    LOG.warning("Rejected launcher activation: %s", error)

    def close(self):
        self.stopping.set()
        if self.listener is not None:
            self.listener.close()
        if self.thread is not None:
            self.thread.join(timeout=2)
        if self.file is not None:
            self.file.close()
        self.file = self.listener = self.thread = None


class ViewerProcess:
    """Own exactly one in-process HTTP server; never adopt or stop another listener."""
    def __init__(self, mode, config_path, preview_app_dir=None):
        if mode not in ("standard", "preview"):
            raise ValueError("unknown viewer mode")
        self.mode = mode
        self.config_path = os.path.abspath(config_path)
        self.preview_app_dir = preview_app_dir or os.path.dirname(self.config_path)
        self.lock = threading.RLock()
        self.httpd = self.worker = self.serving = None
        self.state, self.error, self.url, self.folder = "stopped", "", "", ""

    def snapshot(self):
        with self.lock:
            return {"state": self.state, "error": self.error, "url": self.url, "folder": self.folder}

    def start(self, folder=None, port=None, *, default_directory=None):
        with self.lock:
            if self.state not in ("stopped", "error"):
                return False
            if self.worker and self.worker.is_alive():
                return False
            if self.httpd is not None:
                raise RuntimeError("The previous server did not close; retry Stop before starting again.")
            if self.mode == "preview" and not folder:
                raise ValueError("Choose a folder to preview.")
            self.state, self.error, self.url = "starting", "", ""
            self.folder = os.path.abspath(folder) if folder else ""
            self.worker = threading.Thread(target=self._start, args=(port, default_directory),
                                           name=self.mode + "-startup", daemon=True)
            self.worker.start()
            return True

    def _start(self, port, default_directory):
        httpd = serving = None
        try:
            if self.mode == "preview":
                cfg = config.for_folder(self.folder, app_dir=self.preview_app_dir)
                # The launcher owns one Preview server. Port zero avoids adopting a terminal viewer.
                httpd = server.make_server(cfg, port=0 if port is None else port)
            else:
                cfg, error = server.standard_configuration(self.config_path, default_directory)
                if cfg is None:
                    httpd = server.make_setup_server(self.config_path, port=port, error=error)
                else:
                    httpd = server.make_server(cfg, port=port)
            httpd.daemon_threads = False  # drain request handlers before server_close closes the app
            httpd.RequestHandlerClass.timeout = 1  # bound class: only launcher-owned idle connections
            serving = threading.Thread(target=httpd.serve_forever, name=self.mode + "-http", daemon=True)
            serving.start()
            connection = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
            try:
                connection.request("GET", "/api/status", headers={"Connection": "close"})
                response = connection.getresponse()
                if response.status != 200 or not isinstance(json.loads(response.read(65536)), dict):
                    raise RuntimeError("The viewer did not respond to its startup check.")
            finally:
                connection.close()
        except Exception as error:
            if httpd is not None:
                if serving is not None and serving.is_alive():
                    httpd.stopping = True
                    httpd.shutdown()
                httpd.server_close()
            message = str(error) or type(error).__name__
            if isinstance(error, OSError) and (error.errno in (errno.EADDRINUSE, errno.EACCES)
                                               or getattr(error, "winerror", None) in (10048, 10013)):
                message = ("The viewer port is already in use or unavailable. A terminal-started viewer or "
                           "another application may be running. Stop it yourself, or choose another port in "
                           "the configuration. No existing process was stopped or adopted.")
            LOG.exception("%s server startup failed", self.mode)
            with self.lock:
                self.state, self.error = "error", message
            return
        with self.lock:
            self.httpd, self.serving = httpd, serving
            if self.state == "starting":
                self.url = "http://127.0.0.1:%d/" % httpd.server_address[1]
                self.state = "running"
                return
        self._stop()

    def stop(self):
        with self.lock:
            if self.state == "starting":
                self.state = "stopping"  # the startup worker still owns cleanup
                return True
            if self.state == "stopping":
                return False
            if self.httpd is None:
                self.state = "stopped"
                return True
            self.state = "stopping"
            self.worker = threading.Thread(target=self._stop, name=self.mode + "-shutdown", daemon=True)
            self.worker.start()
            return True

    def _stop(self):
        with self.lock:
            httpd, serving = self.httpd, self.serving
        try:
            if httpd is not None:
                # An import may be blocked on a browser request; first reject new HTTP requests,
                # then let owned handlers/imports finish at their existing safe boundaries.
                httpd.stopping = True
                httpd.shutdown()
                httpd.server_close()
                if serving is not None:
                    serving.join()
            with self.lock:
                self.httpd, self.serving = None, None
                self.state, self.error, self.url = "stopped", "", ""
        except Exception as error:
            LOG.exception("%s server shutdown failed", self.mode)
            with self.lock:
                self.state, self.error = "error", "Could not finish stopping: %s. Retry Stop." % error

    def details(self):
        with self.lock:
            httpd = self.httpd
            if self.state != "running" or httpd is None:
                return ""
            app = httpd.app
            if app is None:
                return (httpd.setup_error or {}).get("error") or "First run: choose the library folder in your browser."
            progress = dict(app.index.progress)
            if app._imports is not None:
                job = app._imports.job
                if job and job["state"] not in ("completed", "cancelled", "failed"):
                    return "Import: %s. Stop waits for a safe boundary; Resume is offered next time." % job["state"]
            if progress["state"] == "error":
                return "Scan failed: " + progress.get("error", "unknown error")
            if progress["state"] != "ready":
                return "Scanning: %s of %s" % (progress.get("done", 0), progress.get("total", 0))
            if app.index.missing_roots:
                return "Library folder unavailable. Reconnect it and select Rescan in the viewer."
            return "%d photos and videos" % len(app.index.items)


def dependency_status():
    video = [name for name in ("ffmpeg", "ffprobe") if not programs.find(name)]
    if video:
        hint = "brew install ffmpeg" if sys.platform == "darwin" else "winget install --id Gyan.FFmpeg -e"
        video_status = "Video tools missing (%s). Install separately: %s. Then restart MediaMongoose." % (
            ", ".join(video), hint)
    else:
        video_status = "Video tools available: FFmpeg and ffprobe."
    try:
        panorama.tools()
        panorama_status = "Panoramas available: Hugin tools found."
    except panorama.PanoramaError as error:
        panorama_status = "Panoramas optional: %s" % error
    lines = [video_status, panorama_status]
    if sys.platform == "darwin":
        lines.append("Apple Photos import available: osxphotos found." if apple_photos.find_osxphotos()
                     else "Apple Photos import optional: osxphotos not found. " + apple_photos.INSTALL_HINT)
    return "\n".join(lines)
