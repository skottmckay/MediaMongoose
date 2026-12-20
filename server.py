"""Local web server for the media viewer.
python server.py [[--config PATH] [--default-directory PATH] | --folder PATH [--clean-cache]] [--port N] [--no-browser]

--default-directory is required when the config file does not exist yet (see config.load).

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
import socket
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import collection_store
import config
import media
import panorama
from application import App, NotFound

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CHUNK = 1 << 18
GROUP = re.compile(r"[A-Za-z0-9_-]{1,40}")


# ---- HTTP ----------------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    app = None
    routes = []

    def log_message(self, fmt, *args):
        if args and str(args[1]).startswith(("4", "5")):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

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
                    chunk = f.read(min(CHUNK, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionError, OSError):
            self.close_connection = True  # the browser cancelled (e.g. scrolled past a thumbnail)

    def dispatch(self, method):
        url = urlsplit(self.path)
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in ("127.0.0.1", "localhost"):
            return self.send_json({"error": "forbidden host"}, 403)
        if method != "GET" and self.headers.get("X-Viewer") != "1":
            return self.send_json({"error": "missing X-Viewer header"}, 403)
        query = {k: v[-1] for k, v in parse_qs(url.query).items()}
        try:
            for verb, pattern, func in self.routes:
                m = pattern.fullmatch(url.path)
                if verb == method and m:
                    return func(self, query, *m.groups())
            if method == "GET":
                return self.static(url.path)
            self.send_json({"error": "not found"}, 404)
        except NotFound as e:
            self.send_json({"error": str(e)}, 404)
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
        idx = self.app.index
        self.send_json({**idx.progress, "viewer": "MediaView", "folder": self.app.cfg.folder,
                        "roots": [r.name for r in self.app.cfg.roots],
                        "missing_roots": idx.missing_roots, "count": len(idx.items),
                        "ffmpeg": bool(self.app.media.ffmpeg)})

    def listing(self, query):
        if self.app.index.progress["state"] != "ready":
            return self.send_json({"error": "still scanning"}, 503)
        self.send_json(self.app.listing(query.get("collection")))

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
        if item.kind == "image":
            path, ctype = self.app.media.display_image(item)
        else:
            state, path = self.app.media.video_source(item, hevc=query.get("hevc") == "1")
            if state != "ready":
                return self.send_json({"state": state}, 409)
            ctype = "video/mp4"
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
route("GET", r"/api/index", Handler.listing)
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

    def server_bind(self):
        if sys.platform == "win32":
            # SO_REUSEADDR lets a second Windows server steal requests from the first.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def server_close(self):
        super().server_close()
        app = getattr(self, "app", None)
        if app:
            app.media.close()


def make_server(cfg, port=None, scan=True):
    app = App(cfg)
    handler = type("BoundHandler", (Handler,), {"app": app})
    server = ViewerHTTPServer(("127.0.0.1", cfg.port if port is None else port), handler)
    server.app = app
    if scan:
        app.start_scan()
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


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local photo and video viewer")
    parser.add_argument("--config", help="config.json (default: %s)" % os.path.join(config.APP_DIR, "config.json"))
    parser.add_argument("--default-directory", help="existing media folder to index when creating a missing config; "
                        "collections are stored beside the config; ignored if the config already exists")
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
    try:
        cfg = config.for_folder(args.folder) if args.folder else config.load(args.config, args.default_directory)
    except ValueError as e:
        parser.error(str(e))
    port = cfg.port if args.port is None else args.port
    while True:
        try:
            server = make_server(cfg, port)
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
