"""Local web server for the media viewer.
python server.py [[--config PATH] [--default-directory PATH] | --folder PATH [--clean-cache]] [--port N] [--no-browser]

Without configuration, Standard starts an interactive library setup page.

Everything is addressed by item key (see library.item_key), never by path, so a request can only reach
files that are in the index. The server listens on 127.0.0.1 only; it rejects other Host headers
(DNS rebinding) and requires an 'X-Viewer: 1' header on every change (which a web page on another
site cannot add without a CORS preflight that this server never approves).
"""
import argparse
import errno
import http.client
import json
import mimetypes
import os
import re
import secrets
import socket
import socketserver
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import apple_photos
import collection_store
import config
import import_service
import media
import panorama
from application import App, Forbidden, NotFound

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CHUNK = 1 << 18
GROUP = re.compile(r"[A-Za-z0-9_-]{1,40}")


# ---- HTTP ----------------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    app = None
    routes = []

    def log_request(self, code="-", size="-"):
        if str(code).startswith(("4", "5")):
            super().log_request(code, size)

    # -- plumbing

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self.close_connection = True  # browsers can disconnect between keep-alive requests too

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 10_000_000:
            raise ValueError("request too large")
        return json.loads(self.rfile.read(length) or b"{}") if length else {}

    def send_file(self, path, ctype, max_age=3600):
        size = os.path.getsize(path)
        start, end, status = 0, size - 1, 200
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
        if m and (m[1] or m[2]) and size:
            if m[1]:
                start = int(m[1])
                end = min(int(m[2]), size - 1) if m[2] else size - 1
            else:
                start = max(0, size - int(m[2]))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "private, max-age=%d" % max_age if max_age else "no-cache")
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    if getattr(self.server, "stopping", False):
                        self.close_connection = True
                        break
                    chunk = f.read(min(CHUNK, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionError, OSError):
            self.close_connection = True  # the browser cancelled (e.g. scrolled past a thumbnail)

    def dispatch(self, method):
        if getattr(self.server, "stopping", False):
            self.close_connection = True
            return self.send_json({"error": "The viewer is stopping."}, 503)
        url = urlsplit(self.path)
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in ("127.0.0.1", "localhost"):
            return self.send_json({"error": "forbidden host"}, 403)
        if method != "GET" and self.headers.get("X-Viewer") != "1":
            return self.send_json({"error": "missing X-Viewer header"}, 403)
        query = {k: v[-1] for k, v in parse_qs(url.query).items()}
        try:
            if (self.app is None and url.path.startswith("/api/")
                    and url.path not in ("/api/status", "/api/setup", "/api/setup/validate", "/api/setup/retry")):
                self.close_connection = True
                return self.send_json({"error": "Finish library setup before using the viewer."}, 409)
            if (self.app is not None and self.app.cfg.folder is not None and method != "GET"
                    and url.path not in ("/api/delete", "/api/undo", "/api/rescan")):
                self.close_connection = True  # rejected request bodies must not become the next request
                raise Forbidden("Only deletion, deletion Undo and rescanning are available in Preview.")
            for verb, pattern, func in self.routes:
                m = pattern.fullmatch(url.path)
                if verb == method and m:
                    return func(self, query, *m.groups())
            if method == "GET":
                return self.static(url.path)
            self.send_json({"error": "not found"}, 404)
        except NotFound as e:
            self.send_json({"error": str(e)}, 404)
        except Forbidden as e:
            self.send_json({"error": str(e)}, 403)
        except (import_service.ImportBusy, import_service.RecoveryRequired) as e:
            self.send_json({"error": str(e)}, 409)
        except (collection_store.CollectionError, ValueError, KeyError, TypeError) as e:
            self.send_json({"error": str(e) or type(e).__name__}, 400)
        except (ConnectionError, BrokenPipeError):
            self.close_connection = True
        except Exception as e:
            self.send_json({"error": "%s: %s" % (type(e).__name__, e)}, 500)

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def static(self, path):
        name = "index.html" if path in ("", "/") else path.lstrip("/")
        full = os.path.normpath(os.path.join(STATIC, name))
        if not full.startswith(STATIC + os.sep) or not os.path.isfile(full):
            raise NotFound("not found")
        self.send_file(full, mimetypes.guess_type(full)[0] or "application/octet-stream", max_age=0)

    # -- routes

    def status(self, query):
        if self.app is None:
            return self.send_json(self.server.startup_status())
        idx = self.app.index
        self.send_json({**idx.progress, "viewer": "MediaView", "folder": self.app.cfg.folder,
                        "capabilities": self.app.capabilities,
                        "roots": [r.name for r in self.app.cfg.roots],
                        "missing_roots": idx.missing_roots, "count": len(idx.items),
                        "ffmpeg": bool(self.app.media.ffmpeg)})

    def setup_request(self):
        if self.app is not None or not getattr(self.server, "setup_path", None):
            raise Forbidden("Library setup is only available before a configuration has been loaded.")
        origin = self.headers.get("Origin")
        if origin is not None and origin != "http://" + self.headers.get("Host", ""):
            self.close_connection = True
            raise Forbidden("Library setup must be requested from this viewer.")
        body = self.read_body()
        if not isinstance(body, dict):
            raise ValueError("Expected a setup request object.")
        token = body.get("token")
        if not isinstance(token, str) or not secrets.compare_digest(token, self.server.setup_token):
            raise Forbidden("This setup session is invalid. Reload the page and try again.")
        return body

    def validate_setup(self, query):
        body = self.setup_request()
        if self.server.setup_error:
            raise ValueError("Resolve the existing configuration problem and retry startup first.")
        create = body.get("create", False)
        if not isinstance(create, bool):
            raise ValueError("Create folder must be true or false.")
        self.send_json(config.inspect_directory(body.get("root"), os.path.dirname(self.server.setup_path),
                                                create=create))

    def complete_setup(self, query):
        body = self.setup_request()
        with self.server.setup_lock:
            if self.server.app is not None:
                return self.send_json({"started": True, "root": self.server.app.cfg.root})
            if self.server.setup_error:
                raise ValueError("Resolve the existing configuration problem and retry startup first.")
            if not isinstance(body.get("revision"), str) or not body["revision"]:
                raise ValueError("Check the library folder before confirming setup.")
            create = body.get("create", False)
            if not isinstance(create, bool):
                raise ValueError("Create folder must be true or false.")
            cfg = config.initialize(self.server.setup_path, body.get("root"), create=create,
                                    revision=body["revision"])
            self.server.activate(cfg)
        self.send_json({"started": True, "root": cfg.root})

    def retry_setup(self, query):
        self.setup_request()
        with self.server.setup_lock:
            if self.server.app is not None:
                return self.send_json({"started": True})
            try:
                cfg = config.load(self.server.setup_path)
                self.server.activate(cfg)
            except config.ConfigMissing:
                self.server.setup_error = None
            except config.LibraryUnavailable as error:
                self.server.setup_error = {"state": "library_unavailable", "error": str(error)}
            except (OSError, ValueError) as error:
                self.server.setup_error = {"state": "configuration_error", "error": str(error)}
        self.send_json(self.server.startup_status() if self.server.app is None else {"started": True})

    def listing(self, query):
        if self.app.index.progress["state"] != "ready":
            return self.send_json({"error": "still scanning"}, 503)
        self.send_json(self.app.listing(query.get("collection")))

    def import_status(self, query):
        manager = self.app.imports
        self.send_json({"job": manager.status(), "token": manager.token, "photos": apple_photos.status()})

    def import_job(self, query, identity):
        self.send_json(self.app.imports.status(identity))

    def import_request(self):
        self.app.require("import")
        origin = self.headers.get("Origin")
        if origin is not None and origin != "http://" + self.headers.get("Host", ""):
            self.close_connection = True
            raise Forbidden("Import must be requested from this viewer.")
        body = self.read_body()
        if not isinstance(body, dict):
            raise ValueError("Expected an import request object.")
        token = body.get("token")
        if not isinstance(token, str) or not secrets.compare_digest(token, self.app.imports.token):
            raise Forbidden("This import session is invalid. Reload the page and try again.")
        return body

    def create_import(self, query):
        self.send_json(self.app.start_import(self.import_request().get("source")), 202)

    def continue_import(self, query, identity):
        body = self.import_request()
        self.send_json(self.app.imports.proceed(identity, allow_download=body.get("allow_download", False),
                                                prefer=body.get("prefer"), update_dates=body.get("update_dates", False)))

    def cancel_import(self, query, identity):
        self.import_request()
        self.send_json(self.app.imports.cancel(identity))

    def resume_import(self, query, identity):
        self.import_request()
        self.send_json(self.app.imports.resume(identity))

    def rescan(self, query):
        self.send_json({"started": self.app.start_scan()})

    def detail(self, query, key):
        self.send_json(self.app.detail(key))

    def fields(self, query):
        self.send_json(self.app.fields())

    def thumb(self, query, key):
        item = self.app.item(key)
        try:
            path = self.app.media.thumbnail(item, int(query.get("s", 256)), allow_download=True)
        except media.NoPreview as e:
            return self.send_json({"error": str(e)}, 404)
        except Exception as e:
            return self.send_json({"error": "%s: %s" % (type(e).__name__, e)}, 500)
        self.send_file(path, "image/jpeg", max_age=86400)

    def prepare(self, query, key):
        item = self.app.item(key)
        self.app.index.hydrate_sidecar_for_open(item)
        if item.kind != "video":
            return self.send_json({"state": "ready", "url": "/media/" + key})
        state, detail = self.app.media.video_source(item, hevc=query.get("hevc") == "1")
        self.send_json({"state": state, "url": "/media/%s?hevc=%s&v=%s" % (key, query.get("hevc", "0"), item.version),
                        "error": detail if state == "error" else None,
                        "codec": self.app.media.video_codecs(item)[0]})  # of the original file

    def media_file(self, query, key):
        item = self.app.item(key)
        self.app.index.hydrate_sidecar_for_open(item)
        with self.app.media.source(item, hevc=query.get("hevc") == "1") as (state, path, ctype):
            if state != "ready":
                return self.send_json({"state": state}, 409)
            self.send_file(path, ctype)

    def update_meta(self, query, key):
        body = self.read_body()
        self.send_json(self.app.update_meta(key, body.get("set", {}), body.get("remove", [])))

    def date_options(self, query, key):
        self.send_json(self.app.date_options(key, query.get("date")))

    def change_date(self, query, key):
        body = self.read_body()
        self.send_json(self.app.change_date(key, body.get("date_taken")))

    def delete_items(self, query):
        keys = self.read_body().get("keys", [])
        self.send_json(self.app.delete(keys))

    def create_panorama(self, query):
        body = self.read_body()
        self.send_json(self.app.create_panorama(body.get("keys", []), body.get("collection")), 201)

    def undo_state(self, query):
        self.send_json({"undo": self.app.undo_state()})

    def undo_delete(self, query):
        self.send_json(self.app.undo_last())

    def list_collections(self, query):
        self.send_json({"collections": self.app.collections()})

    def missing_members(self, query):
        self.send_json(self.app.missing_members())

    def prune_missing_members(self, query):
        self.send_json(self.app.prune_missing_members(self.read_body().get("revision")))

    def create_collection(self, query):
        body = self.read_body()
        self.send_json(self.app.create_collection(body.get("name"), body.get("keys", []),
                                                  body.get("description", "")), 201)

    def add_to_collection(self, query, cid):
        self.send_json(self.app.add_to_collection(cid, self.read_body().get("keys", [])))

    def remove_from_collection(self, query, cid):
        self.send_json(self.app.remove_from_collection(cid, self.read_body().get("keys", [])))

    def export_collection(self, query, cid):
        self.send_json(self.app.export_collection(cid, self.read_body().get("folder")))

    def rename_collection(self, query, cid):
        body = self.read_body()
        self.send_json(self.app.rename_collection(cid, body.get("name"), body.get("description")))

    def delete_collection(self, query, cid):
        group = query.get("group", "")
        self.send_json(self.app.delete_collection(cid, query.get("photos") == "1",
                                                  group if GROUP.fullmatch(group) else None))

    def collection_thumb(self, query, cid):
        if self.app.index.progress["state"] != "ready":
            return self.send_json({"error": "still scanning"}, 503)
        try:
            path = self.app.collection_thumb(cid)
        except media.NoPreview as e:
            return self.send_json({"error": str(e)}, 404)
        self.send_file(path, "image/jpeg", max_age=0)  # remade when the collection changes, so always asked again

    def rotate_item(self, query, key):
        self.send_json(self.app.rotate(key))

    def trim_item(self, query, key):
        body = self.read_body()
        self.send_json(self.app.trim(key, body.get("start"), body.get("end")))


def route(verb, pattern, func):
    Handler.routes.append((verb, re.compile(pattern), func))


KEY = r"([0-9a-f]{16})"
CID = r"([A-Za-z0-9_.-]{1,80})"
route("GET", r"/api/status", Handler.status)
route("POST", r"/api/setup/validate", Handler.validate_setup)
route("POST", r"/api/setup", Handler.complete_setup)
route("POST", r"/api/setup/retry", Handler.retry_setup)
route("GET", r"/api/index", Handler.listing)
route("GET", r"/api/import", Handler.import_status)
route("POST", r"/api/import", Handler.create_import)
route("GET", r"/api/import/([0-9a-f]{32})", Handler.import_job)
route("POST", r"/api/import/([0-9a-f]{32})/continue", Handler.continue_import)
route("POST", r"/api/import/([0-9a-f]{32})/cancel", Handler.cancel_import)
route("POST", r"/api/import/([0-9a-f]{32})/resume", Handler.resume_import)
route("POST", r"/api/rescan", Handler.rescan)
route("GET", r"/api/item/" + KEY, Handler.detail)
route("PUT", r"/api/item/" + KEY + "/meta", Handler.update_meta)
route("GET", r"/api/item/" + KEY + "/date", Handler.date_options)
route("PUT", r"/api/item/" + KEY + "/date", Handler.change_date)
route("POST", r"/api/item/" + KEY + "/rotate", Handler.rotate_item)
route("POST", r"/api/item/" + KEY + "/trim", Handler.trim_item)
route("GET", r"/api/fields", Handler.fields)
route("GET", r"/api/prepare/" + KEY, Handler.prepare)
route("GET", r"/thumb/" + KEY, Handler.thumb)
route("GET", r"/media/" + KEY, Handler.media_file)
route("POST", r"/api/delete", Handler.delete_items)
route("POST", r"/api/panorama", Handler.create_panorama)
route("GET", r"/api/undo", Handler.undo_state)
route("POST", r"/api/undo", Handler.undo_delete)
route("GET", r"/api/collections", Handler.list_collections)
route("GET", r"/api/collections/missing", Handler.missing_members)
route("POST", r"/api/collections/prune-missing", Handler.prune_missing_members)
route("POST", r"/api/collections", Handler.create_collection)
route("POST", r"/api/collections/" + CID + "/add", Handler.add_to_collection)
route("POST", r"/api/collections/" + CID + "/remove", Handler.remove_from_collection)
route("POST", r"/api/collections/" + CID + "/export", Handler.export_collection)
route("POST", r"/api/collections/" + CID + "/rename", Handler.rename_collection)
route("GET", r"/api/collections/" + CID + "/thumb", Handler.collection_thumb)
route("DELETE", r"/api/collections/" + CID, Handler.delete_collection)


class ViewerHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = sys.platform != "win32"
    allow_reuse_port = False

    def startup_status(self):
        return {**(self.setup_error or {"state": "setup"}), "config_path": self.setup_path,
                "setup_token": self.setup_token}

    def activate(self, cfg, scan=True):
        config.require_available(cfg)
        app = App(cfg)
        try:
            if scan:
                app.start_scan()
        except Exception:
            app.media.close()
            raise
        self.app = self.RequestHandlerClass.app = app

    def server_bind(self):
        if sys.platform == "win32":
            # SO_REUSEADDR lets a second Windows server steal requests from the first.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # HTTPServer resolves the host via reverse DNS, which can block loopback startup on macOS.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def server_close(self):
        super().server_close()
        app = getattr(self, "app", None)
        if app:
            app.close()


def make_server(cfg, port=None, scan=True):
    handler = type("BoundHandler", (Handler,), {})
    if port is None:
        port = cfg.port if cfg is not None else config.DEFAULT_PORT
    server = ViewerHTTPServer(("127.0.0.1", port), handler)
    server.app = None
    try:
        if cfg is not None:
            server.activate(cfg, scan)
    except Exception:
        server.server_close()
        raise
    return server


def make_setup_server(path, port=None, error=None):
    server = make_server(None, port, scan=False)
    server.setup_path = os.path.abspath(path)
    server.setup_error = error
    server.setup_token = secrets.token_urlsafe(32)
    server.setup_lock = threading.Lock()
    return server


def same_folder_viewer(port, folder):
    """Whether this port serves a MediaView --folder instance on the same normalized path. A different application
    need not speak HTTP; limit the wait and response size, and never follow redirects or use a proxy."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        connection.request("GET", "/api/status", headers={"Connection": "close"})
        response = connection.getresponse()
        if response.status != 200:
            return False
        data = json.loads(response.read(65536))
        if not (isinstance(data, dict) and data.get("viewer") == "MediaView" and isinstance(data.get("folder"), str)):
            return False
        return os.path.normcase(os.path.realpath(os.path.abspath(data["folder"]))) == \
            os.path.normcase(os.path.realpath(os.path.abspath(folder)))
    except (OSError, http.client.HTTPException, ValueError) as e:
        print("Could not identify a matching viewer on port %d: %s" % (port, e), file=sys.stderr)
        return False
    finally:
        connection.close()


def standard_configuration(path, default_directory=None):
    """Load existing Standard settings or return the appropriate setup/recovery state."""
    try:
        cfg = config.load(path, default_directory)
        config.require_available(cfg)
        return cfg, None
    except config.ConfigMissing:
        return None, None
    except config.LibraryUnavailable as error:
        if default_directory:
            raise
        return None, {"state": "library_unavailable", "error": str(error)}
    except (OSError, ValueError) as error:
        if default_directory:
            raise
        return None, {"state": "configuration_error", "error": str(error)}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local photo and video viewer")
    parser.add_argument("--config", help="config.json (default: %s)" % os.path.join(config.APP_DIR, "config.json"))
    parser.add_argument("--default-directory", help="empty library folder or existing Media/Collections layout "
                        "for a missing config; ignored if the config already exists")
    parser.add_argument("--folder", help="view only this folder and its subfolders, ignoring the config file")
    parser.add_argument("--clean-cache", action="store_true",
                        help="with --folder: delete what viewing that folder cached (not its collections), then exit")
    parser.add_argument("--port", type=int, help="port to use (with --folder: first port to try)")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    if args.port is not None and not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if args.folder and args.config:
        parser.error("--folder and --config cannot be used together")
    if args.folder and args.default_directory:
        parser.error("--folder and --default-directory cannot be used together")
    if args.clean_cache:
        if not args.folder:
            parser.error("--clean-cache needs --folder; the libraries' caches are not cleaned this way")
        try:
            freed, kept = config.clean_folder_cache(args.folder)
        except OSError as e:
            parser.exit(1, "could not delete the cache (is a viewer on this folder still running?): %s\n" % e)
        print("Removed %.1f MB of cache for %s" % (freed / 1e6, os.path.abspath(args.folder)))
        if kept:
            print("Its collections were kept:", kept)
        return
    path = args.config or os.path.join(config.APP_DIR, "config.json")
    cfg, startup_error = None, None
    try:
        if args.folder:
            cfg = config.for_folder(args.folder)
        else:
            cfg, startup_error = standard_configuration(path, args.default_directory)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    port = (cfg.port if cfg is not None else config.DEFAULT_PORT) if args.port is None else args.port
    while True:
        try:
            server = make_server(cfg, port) if cfg is not None else make_setup_server(path, port, startup_error)
            break
        except OSError as e:
            # Windows reports access denied when the other listener bound the port exclusively.
            if not args.folder or port == 0 or not (e.errno == errno.EADDRINUSE
                                                    or getattr(e, "winerror", None) in (10048, 10013)):
                raise
            if same_folder_viewer(port, cfg.folder):
                url = "http://127.0.0.1:%d/" % port
                print("Media viewer already running for", cfg.folder, "on", url)
                if not args.no_browser:
                    webbrowser.open(url)
                return
            if port == 65535:
                parser.exit(1, "no available port from %d through 65535\n" % (cfg.port if args.port is None else args.port))
            print("Port %d is unavailable; trying %d." % (port, port + 1))
            port += 1
    url = "http://127.0.0.1:%d/" % server.server_address[1]
    if cfg is None:
        print("Library setup on", url, "| configuration:", path)
    else:
        print("Media viewer on", url, "| collections:", cfg.collections_dir, "| caches:", cfg.app_dir)
        if not (server.app.media.ffmpeg and server.app.media.ffprobe):
            print("ffmpeg/ffprobe not found: videos will not open or have thumbnails. Install FFmpeg and restart "
                  "the viewer (see README.md).")
        try:
            panorama.tools()
        except panorama.PanoramaError as e:
            print("Panoramas unavailable:", e)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
