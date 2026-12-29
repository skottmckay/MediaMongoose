"""Managed copy/import jobs with durable per-item commits and explicit restart recovery."""
import base64
from contextlib import contextmanager
import copy
import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
import threading
import uuid

from PIL import Image

import apple_photos
import capture_dates
import config
import import_metadata as metadata
import library
import macos
import media_metadata
import places
from repo_modules import photo_id, video_convert

TERMINAL = {"completed", "cancelled", "failed"}
RUNNING = {"exporting", "scanning", "planning", "importing"}
PHOTOS_STAGING = "photos-export"
LOCK_DIRECTORY = Path(config.APP_DIR, "import-locks")


class ImportBusy(ValueError):
    pass


class RecoveryRequired(RuntimeError):
    pass


class Cancelled(Exception):
    pass


class NeedsReview(ValueError):
    pass


def _encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + "-", suffix=".tmp",
                                         delete=False) as output:
            temporary = Path(output.name)
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _read(path):
    with open(path, encoding="utf-8-sig") as source:
        return json.load(source)


def _hash(content):
    return hashlib.sha256(content).hexdigest()


def _signature(path):
    found = os.stat(path)
    return [found.st_size, found.st_mtime_ns, found.st_dev, found.st_ino]


def _linked(path):
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda p: False)(path)


def _overlap(first, second):
    a, b = Path(first).resolve(), Path(second).resolve()
    return a.is_relative_to(b) or b.is_relative_to(a)


def _load_job(path):
    value = _read(path)
    directory = Path(path).parent
    value["rows"] = [_read(directory / "rows" / ("%d.json" % number))
                     for number in range(value.pop("row_count", 0))]
    value["targets"] = {p.stem: _read(p) for p in (directory / "targets").glob("*.json")}
    return value


class DestinationLock:
    """OS-backed lock plus the durable location of any unfinished destination transaction."""
    def __init__(self, root):
        name = _hash(os.path.normcase(os.path.realpath(root)).encode())
        self.path = LOCK_DIRECTORY / (name + ".lock")
        self.file = None

    def acquire(self, job_path):
        if self.file is not None:
            return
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
                raise ImportBusy("Another import owns this library. Finish or stop it before importing.") from error
            handle.seek(1)
            previous = handle.read().decode("utf-8").strip()
            if previous and os.path.abspath(previous) != os.path.abspath(job_path):
                if not os.path.isfile(previous):
                    raise RecoveryRequired("An unfinished import record is missing: %s. Restore it before importing."
                                           % previous)
                state = _read(previous)
                if state["state"] not in TERMINAL:
                    raise RecoveryRequired("Recover the unfinished import using its original configuration: %s"
                                           % previous)
            handle.seek(1)
            handle.truncate()
            handle.write(os.path.abspath(job_path).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
            self.file = handle
        except Exception:
            handle.close()
            raise

    def release(self):
        if self.file is not None:
            self.file.close()
            self.file = None


class ImportJobs:
    def __init__(self, app):
        self.app, self.cfg = app, app.cfg
        self.directory = Path(self.cfg.app_dir, "imports")
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.RLock()
        self.writer = DestinationLock(self.cfg.root) if self.cfg.root else None
        self.thread, self.job = None, None
        self.cancelled, self.closing = threading.Event(), False
        self.cache, self.proofs = {}, []
        if self.directory.is_dir():
            for path in sorted(self.directory.glob("*/job.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True):
                value = _read(path)
                if value.get("root") == self.cfg.root:
                    self.job = _load_job(path)
                    break
            if self.job and self.job["state"] not in TERMINAL:
                self.job["resume_state"] = self.job["state"]
                self.job["state"] = "interrupted"
            for name, attribute in (("digests.json", "cache"), ("conversions.json", "proofs")):
                path = self.directory / name
                if path.exists():
                    setattr(self, attribute, _read(path))

    def _path(self, name="job.json"):
        return self.directory / self.job["id"] / name

    def _save(self):
        manifest = {key: value for key, value in self.job.items() if key not in ("rows", "targets")}
        manifest["row_count"] = len(self.job["rows"])
        _write(self._path(), _encoded(manifest))

    def _save_row(self, number):
        _write(self._path("rows/%d.json" % number), _encoded(self.job["rows"][number]))

    def _save_target(self, key):
        _write(self._path("targets/%s.json" % key), _encoded(self.job["targets"][key]))

    def status(self, identity=None):
        with self.lock:
            if identity is not None and (not self.job or identity != self.job["id"]):
                raise ValueError("Import job not found.")
            if self.job is None:
                return None
            job = self.job
            counts = dict(imported=0, merged=0, already_imported=0, skipped=0, needs_review=0, failed=0)
            for row in job["rows"]:
                if row.get("result") in counts:
                    counts[row["result"]] += 1
            counts["skipped"] += job["preflight"].get("unsupported", 0)
            return {key: copy.deepcopy(job.get(key)) for key in
                    ("id", "state", "source", "origin", "destination", "phase", "done", "total", "preflight",
                     "duplicate_count", "first_duplicate", "date_changes")} | {
                        "counts": counts, "committed": counts["imported"] + counts["merged"],
                        "issues": copy.deepcopy(job["issues"][-100:]), "issues_total": len(job["issues"])}

    def _checkpoint(self, phase=None, done=None, total=None):
        if self.cancelled.is_set() or self.closing:
            raise Cancelled()
        with self.lock:
            if phase is not None:
                self.job["phase"] = phase
            if done is not None:
                self.job["done"] = done
            if total is not None:
                self.job["total"] = total

    def _issue(self, file, kind, error):
        file = str(file)
        if file and self.job.get("origin"):
            # The staging export is deleted when the job ends; name the item as it was found in Photos.
            relative = os.path.relpath(file, self.job["source"])
            if not relative.startswith(os.pardir) and not os.path.isabs(relative):
                file = "Apple Photos: " + relative
        self.job["issues"].append({"file": file, "kind": kind, "error": str(error)})

    def _launch(self, function):
        if self.thread is not None and self.thread.is_alive():
            self.thread.join(timeout=1)
            if self.thread.is_alive():
                raise ImportBusy("The import is still working. Wait for the current phase to finish.")
        self.cancelled.clear()

        def run():
            try:
                function()
            except Cancelled:
                self.job["state"] = "interrupted" if self.closing else "cancelled"
                self.job["phase"] = "Stopped at a safe commit point"
            except RecoveryRequired as error:
                self.job["state"] = "recovery_required"
                self._issue("", "recovery_required", error)
            except Exception as error:
                self.job["state"] = "failed"
                self._issue("", "failed", "%s: %s" % (type(error).__name__, error))
                print("Import failed: %s: %s" % (type(error).__name__, error), file=sys.stderr, flush=True)
            finally:
                try:
                    if self._path("pending.json").exists():
                        self.job["state"] = "recovery_required"
                        self._issue("", "recovery_required", "A pending media/metadata transaction needs recovery before continuing.")
                    self._save()
                    if self.job["state"] in TERMINAL:
                        self._cleanup_payloads()
                except OSError as error:
                    self.job["state"] = "recovery_required"
                    self._issue("", "recovery_required", "Could not persist import state: %s" % error)
                    print("Import recovery record could not be saved: %s" % error, file=sys.stderr, flush=True)
                if self.job["state"] in TERMINAL or self.closing:
                    self.writer.release()

        self.thread = threading.Thread(target=run, name="managed-import", daemon=True)
        self.thread.start()

    def start(self, source):
        with self.lock:
            if self.closing:
                raise ImportBusy("The viewer is stopping.")
            if not self.cfg.root or self.cfg.folder is not None:
                raise ValueError("Import requires a Standard managed library.")
            config.require_available(self.cfg)
            if self.job and self.job["state"] not in TERMINAL and self.writer.file is None:
                latest = _load_job(self._path())
                if latest["state"] in TERMINAL:
                    self.job = latest
            if self.job and self.job["state"] not in TERMINAL:
                raise ImportBusy("Finish, cancel or recover the current import before starting another.")
            if self.thread and self.thread.is_alive():
                self.thread.join(timeout=1)
                if self.thread.is_alive():
                    raise ImportBusy("The previous import is still stopping; try again shortly.")
            if not isinstance(source, str) or not os.path.isabs(source) or not os.path.isdir(source):
                raise ValueError("Choose an existing source directory using its full path.")
            source = os.path.abspath(source)
            if _overlap(source, self.cfg.root) or _overlap(source, self.cfg.app_dir):
                raise ValueError("Choose a source outside the library and application settings/cache directories.")
            photos = apple_photos.library_of(source)
            if photos is not None:
                if os.path.normcase(source) != os.path.normcase(photos):
                    raise ValueError("This folder is inside an Apple Photos library. Choose the library itself "
                                     "to export it through Photos: %s" % photos)
                if sys.platform != "darwin":
                    raise ValueError("Apple Photos libraries can be imported only on macOS.")
                if not apple_photos.find_osxphotos():
                    raise ValueError("Importing from Apple Photos requires osxphotos. " + apple_photos.INSTALL_HINT)
            identity = uuid.uuid4().hex
            path = self.directory / identity / "job.json"
            origin, state, phase = None, "scanning", "Scanning source"
            if photos is not None:
                # osxphotos exports into this job-owned folder; Import then copies from it as an ordinary source.
                origin = {"kind": "apple_photos", "library": photos}
                source = str(path.parent / PHOTOS_STAGING / "media")
                state, phase = "exporting", "Exporting from Apple Photos"
            self.writer.acquire(str(path))
            self.job = {"version": 1, "id": identity, "root": self.cfg.root, "source": source, "origin": origin,
                        "destination": self.cfg.roots[0].path, "state": state, "phase": phase,
                        "event_time": dt.datetime.now(dt.timezone.utc).isoformat(),
                        "done": 0, "total": 0, "preflight": {}, "rows": [], "issues": [], "targets": {},
                        "duplicate_count": 0, "date_changes": 0, "first_duplicate": None, "policy": None}
            try:
                self._save()
                self._launch(self._export if origin else self._scan)
            except Exception:
                self.writer.release()
                raise
            return self.status()

    def proceed(self, identity, *, allow_download=False, prefer=None, update_dates=False):
        with self.lock:
            self.status(identity)
            if type(allow_download) is not bool or type(update_dates) is not bool:
                raise ValueError("Download approval and date-update choice must be true or false.")
            if self.job["state"] == "preflight":
                self.job["confirmed"] = True
                self.job["allow_download"] = allow_download
                self.job["state"] = "planning"
                self._save()
                self._launch(self._plan)
            elif self.job["state"] == "awaiting_preference":
                policy = metadata.MergePolicy(prefer, update_dates)
                self.job["policy"] = {"prefer": policy.prefer, "update_dates": policy.update_dates}
                self.job["state"] = "importing"
                self._save()
                self._launch(self._execute)
            else:
                raise ValueError("This import is not waiting for confirmation.")
            return self.status()

    def cancel(self, identity):
        with self.lock:
            self.status(identity)
            if self.job["state"] in ("interrupted", "recovery_required"):
                raise ValueError("Recover the pending transaction before cancelling this job.")
            if self.job["state"] in TERMINAL:
                return self.status()
            self.cancelled.set()
            if self.job["state"] not in RUNNING:
                self.job["state"] = "cancelled"
                self.job["phase"] = "Cancelled; completed files were kept"
                self._save()
                self._cleanup_payloads()
                self.writer.release()
            return self.status()

    def resume(self, identity):
        with self.lock:
            self.status(identity)
            if self.job["state"] not in ("interrupted", "recovery_required"):
                raise ValueError("This import does not require recovery.")
            config.require_available(self.cfg)
            self.writer.acquire(str(self._path()))
            latest = _load_job(self._path())
            if latest["state"] in TERMINAL:
                self.job = latest
                self.writer.release()
                return self.status()
            self.job = latest
            self.job["state"] = "planning"
            self._launch(self._recover_and_resume)
            return self.status()

    def close(self):
        self.closing = True
        self.cancelled.set()
        thread = self.thread
        if thread:
            thread.join()
        if self.job and self.job["state"] not in TERMINAL and self.writer and self.writer.file is not None:
            self.job["resume_state"] = self.job["state"]
            self.job["state"] = "interrupted"
            self._save()
        if self.writer:
            self.writer.release()

    def _export(self):
        with self.lock:
            self.job["state"] = "exporting"
            self.job["phase"] = "Exporting from Apple Photos"
            self._save()
        staging = self._path().parent / PHOTOS_STAGING

        def progress(done, total):
            self._checkpoint("Exporting from Apple Photos; iCloud originals download as needed", done, total)

        try:
            summary = apple_photos.run_export(
                self.job["origin"]["library"], self.job["source"], staging / "export.db",
                self._path("photos-export.log"), cancelled=self.cancelled, progress=progress)
        except apple_photos.Cancelled:
            raise Cancelled() from None
        except apple_photos.ExportError as error:
            raise ValueError(str(error)) from None
        self._checkpoint()
        # Photos still writes sidecars for originals it could not export; the summary warning covers them.
        for folder, _, names in os.walk(self.job["source"]):
            present = set(names)
            for name in names:
                stem, extension = os.path.splitext(name)
                if extension.lower() == ".json" and library.kind_of(stem) and stem not in present:
                    os.unlink(os.path.join(folder, name))
        with self.lock:
            self.job["export_summary"] = summary
            unexported = sum(int(n) for n in re.findall(r"(?:missing|error): (\d+)", summary))
            if unexported:
                self._issue(self.job["origin"]["library"], "warning",
                            "%d items could not be exported from Photos and remain only there; import again later "
                            "to retry them. Details: %s" % (unexported, self._path("photos-export.log")))
            self.job["exported"] = True
            self.job["state"] = "scanning"
            self.job["phase"] = "Scanning source"
            self._save()
        self._scan()

    def _scan(self):
        rows, unsupported, cloud, size, videos = [], 0, 0, 0, 0

        def fail(error):
            raise error

        for folder, directories, names in os.walk(self.job["source"], onerror=fail):
            self._checkpoint()
            directories.sort()
            for name in list(directories):
                if apple_photos.is_library_name(name):
                    directories.remove(name)
                    self._issue(os.path.join(folder, name), "skipped",
                                "Apple Photos library skipped; import the library on its own to export it through Photos.")
                elif _linked(os.path.join(folder, name)):
                    directories.remove(name)
                    self._issue(os.path.join(folder, name), "skipped", "Linked directories are not imported.")
            media_names = [name for name in names if library.kind_of(name) and not name.startswith("._")]
            metadata_names = {candidate.casefold() for name in media_names
                              for candidate in (name + ".json", os.path.splitext(name)[0] + ".json")}
            for name in sorted(names):
                if name.startswith("._") or name in (".DS_Store", "desktop.ini") or name.casefold() in metadata_names:
                    continue
                path = os.path.join(folder, name)
                if name not in media_names:
                    unsupported += 1
                    self._issue(path, "skipped", "Unsupported file type.")
                    continue
                if _linked(path):
                    unsupported += 1
                    self._issue(path, "skipped", "Linked files are not imported.")
                    continue
                stem = os.path.splitext(path)[0] + ".json"
                expected = {(name + ".json").casefold(), (os.path.splitext(name)[0] + ".json").casefold()}
                candidates = [os.path.join(folder, n) for n in names if n.casefold() in expected]
                if len(candidates) > 1:
                    self._issue(path, "needs_review", "More than one metadata file could describe this item.")
                    rows.append({"source": path, "result": "needs_review"})
                    continue
                sidecar = candidates[0] if candidates else None
                if sidecar and sidecar.casefold() == stem.casefold() and sum(
                        os.path.splitext(n)[0].casefold() == os.path.splitext(name)[0].casefold()
                        for n in media_names) > 1:
                    self._issue(path, "needs_review", "Shared metadata filename needs unambiguous ownership.")
                    rows.append({"source": path, "result": "needs_review"})
                    continue
                signature = _signature(path)
                online = not library.is_local(path) or bool(sidecar and not library.is_local(sidecar))
                if sidecar and _linked(sidecar):
                    raise ValueError("Linked source metadata is not supported: %s" % sidecar)
                rows.append({"source": path, "signature": signature, "sidecar": sidecar,
                             "metadata_digest": None, "cloud": online})
                cloud += online
                size += signature[0]
                videos += library.kind_of(name) == "video"
            self._checkpoint("Scanning source", len(rows), len(rows))
        with self.lock:
            self.job["rows"] = rows
            for number in range(len(rows)):
                self._save_row(number)
            self.job["preflight"] = {"supported": len(rows), "unsupported": unsupported,
                                     "cloud_only": cloud, "bytes": size,
                                     "videos": videos,
                                     "available_bytes": shutil.disk_usage(self.cfg.root).free}
            if videos and not (self.app.media.ffprobe and self.app.media.ffmpeg):
                self._issue("", "warning", "Video imports require FFmpeg/ffprobe; install them and restart before importing videos.")
            self.job["state"] = "preflight"
            self.job["phase"] = ("Confirm copying the Photos export into the global library; the Photos library "
                                 "remains unchanged and the temporary export is removed when the import ends"
                                 if self.job.get("origin") else
                                 "Confirm copying into the global library; sources remain unchanged")
            self._save()

    def _digest(self, path, *, download=False):
        if not download and not library.is_local(path):
            raise NeedsReview("This destination is online-only; open/download it before verifying duplicates.")
        before = _signature(path)
        key = os.path.normcase(os.path.realpath(path))
        hit = self.cache.get(key)
        if hit and hit["signature"] == before:
            return hit["digest"]
        digest = photo_id.file_digest(path)
        if _signature(path) != before:
            raise NeedsReview("The file changed while it was being hashed.")
        self.cache[key] = {"signature": before, "digest": digest}
        return digest

    def _source_data(self, row):
        if _signature(row["source"]) != row["signature"] and not row["cloud"]:
            raise NeedsReview("Source changed since preflight; start a new import.")
        if row["cloud"] and not self.job.get("allow_download"):
            raise NeedsReview("Cloud-only source skipped: downloading was not approved.")
        data = {}
        if row["sidecar"]:
            self._check_source_sidecar(row["sidecar"])
            raw = Path(row["sidecar"]).read_bytes()
            row["metadata_digest"] = _hash(raw)
            data = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(data, dict):
                raise NeedsReview("Source metadata must be an object.")
            if data.get("file") not in (None, os.path.basename(row["source"])):
                raise NeedsReview("Source metadata names a different file.")
            data = metadata.source_metadata(data)
        row["original_digest"] = self._digest(row["source"], download=self.job.get("allow_download", False))
        row["signature"] = _signature(row["source"])
        return data

    def _prepare(self, row, number):
        source = row["source"]
        data = self._source_data(row)
        kind = library.kind_of(source)
        original_digest = row["original_digest"]
        payload, digest, extension = source, original_digest, os.path.splitext(source)[1]
        if kind == "image":
            with media_metadata.image_warnings(source, "verifying import image"), Image.open(source) as image:
                image.verify()
            found = library.probe_image(source)
            embedded, container = found["taken"], None
        else:
            if not self.app.media.ffprobe:
                raise ValueError("Video import requires ffprobe. Install FFmpeg and restart the viewer.")
            found = video_convert.probe(source, self.app.media.ffprobe)
            tags = found["tags"]
            embedded = tags.get("com.apple.quicktime.creationdate")
            container = tags.get("creation_time", "").split(";")[0]
        suggestions = [library.date_from_name(os.path.basename(source)),
                       (library.date_from_folders(os.path.relpath(source, self.job["source"])), "folder"),
                       (dt.datetime.fromtimestamp(row["signature"][1] / 1e9, dt.timezone.utc), "mtime")]
        decision = capture_dates.choose_date(data, kind, embedded=embedded, container=container,
                                             fresh=not bool(data.get("date_taken")),
                                             suggestions=[s for s in suggestions if s])
        if decision["status"] not in ("candidate", "protected_manual"):
            raise NeedsReview(decision["reason"])
        if "description" not in data and found.get("description"):
            data["description"] = found["description"]
        if "location" not in data and found.get("location") is not None:
            data["location"] = found["location"]
        data = places.normalize_metadata(data)
        if data.get("extra_tracks_archive"):
            raise NeedsReview("This source references a separate track archive; importing its archive needs review.")
        if kind == "video" and not video_convert.playable(extension, found["vcodec"], found["acodec"]):
            if not self.app.media.ffmpeg:
                raise ValueError("Video conversion requires ffmpeg. Install FFmpeg and restart the viewer.")
            streams = found.get("streams", [])
            hdr = any(s.get("color_transfer") in ("smpte2084", "arib-std-b67") or
                      any("dovi" in str(d.get("side_data_type", "")).lower() for d in s.get("side_data_list", []))
                      for s in streams)
            if hdr or sum(s.get("codec_type") == "video" for s in streams) != 1 \
                    or any(s.get("codec_type") not in ("video", "audio") for s in streams) \
                    or sum(s.get("codec_type") == "audio" for s in streams) > 1:
                raise NeedsReview("Conversion could change HDR or discard extra tracks; this video needs a reviewed conversion.")
            payload = str(self._path("payload-%d.mp4" % number))
            if os.path.exists(payload):
                os.remove(payload)  # only this job's disposable, uncommitted conversion output
            self._checkpoint("Converting video", number, len(self.job["rows"]))
            video_convert.convert(source, payload, self.app.media.ffmpeg, self.app.media.ffprobe, found)
            digest = photo_id.file_digest(payload)
            extension = ".mp4"
            if data.get("converted_from") or data.get("trimmed_from"):
                raise NeedsReview("Re-converting an already transformed source requires review of its lineage.")
            data["converted_from"] = {"file": os.path.basename(source), "sha256": original_digest}
            row["converted"] = True
            proof = {"original_sha256": original_digest, "output_sha256": digest}
            if proof not in self.proofs:
                self.proofs.append(proof)
                _write(self.directory / "conversions.json", _encoded(self.proofs))
        record = metadata.import_record(source, original_digest, self.job["event_time"])
        prepared = metadata.prepare_metadata(data, root=self.cfg.root, extension=extension, digest=digest,
                                              decision=decision, record=record)
        row.update(payload=payload, digest=digest, data=prepared["metadata"], decision=decision,
                   path=prepared["media_path"], metadata_path=prepared["metadata_path"])
        self._check_source(row)

    def _inventory(self):
        catalog = []

        def fail(error):
            raise error

        for folder, dirs, names in os.walk(self.cfg.roots[0].path, onerror=fail):
            self._checkpoint("Checking existing library")
            if any(_linked(os.path.join(folder, name)) for name in dirs + names):
                raise NeedsReview("A linked entry was found inside the managed Media directory.")
            for name in names:
                if not library.kind_of(name):
                    continue
                path = os.path.join(folder, name)
                sidecar = os.path.splitext(path)[0] + ".json"
                data = raw = None
                identity = Path(path).stem.rsplit(".", 1)[-1]
                converted = None
                problem = "Destination metadata is missing or online-only."
                if os.path.isfile(sidecar) and library.is_local(sidecar):
                    try:
                        raw = Path(sidecar).read_bytes()
                        saved = json.loads(raw.decode("utf-8-sig"))
                        if isinstance(saved, dict):
                            if metadata.MEDIA_ID.fullmatch(str(saved.get("id"))):
                                identity = str(saved["id"])
                            conversion = saved.get("converted_from")
                            if isinstance(conversion, dict) and conversion.get("sha256"):
                                converted = metadata.full_digest(conversion["sha256"])
                        normalized = metadata.source_metadata(saved)
                        metadata.media_id(normalized.get("id"))
                        if (normalized.get("file") != name or normalized.get("type") != library.kind_of(name)
                                or capture_dates.parse_date(normalized.get("date_taken")) is None):
                            raise ValueError("Metadata does not match the existing media or lacks a capture date.")
                        data, problem = normalized, None
                    except (OSError, ValueError) as error:
                        problem = "Destination metadata needs review: %s" % error
                        self._issue(sidecar, "warning", problem)
                catalog.append({"path": path, "metadata_path": sidecar, "data": data,
                                "signature": _signature(path), "problem": problem, "identity": identity,
                                "converted": converted, "metadata_digest": _hash(raw) if data is not None else None})
        return catalog

    @staticmethod
    def _catalog_add(catalog, target):
        catalog["sizes"].setdefault(target["signature"][0], []).append(target)
        catalog["ids"].setdefault(target["identity"], []).append(target)
        if target.get("converted"):
            catalog["originals"].setdefault(target["converted"], []).append(target)

    def _find_target(self, row, catalog):
        matches, unverified = [], []
        candidates = [*catalog["sizes"].get(row["signature"][0], []),
                      *catalog["sizes"].get(os.path.getsize(row["payload"]), []),
                      *catalog["ids"].get(row["data"]["id"], []),
                      *catalog["originals"].get(row["original_digest"], [])]
        seen = set()
        for target in candidates:
            if id(target) in seen:
                continue
            seen.add(id(target))
            data = target["data"]
            same_id = data is not None and str(data.get("id")) == row["data"]["id"]
            conversion = (data or {}).get("converted_from")
            lineage = isinstance(conversion, dict) and conversion.get("sha256") == row["original_digest"]
            if data is not None and data.get("type") != row["data"]["type"] and not (same_id or lineage):
                continue
            if data is None or not target.get("planned") and not library.is_local(target["path"]):
                unverified.append((target["path"], target.get("problem") or "Destination media is online-only."))
                continue
            try:
                old_digest = target.get("digest") or self._digest(target["path"])
            except NeedsReview as error:
                unverified.append((target["path"], str(error)))
                continue
            target["digest"] = old_digest
            proof = next((p for p in self.proofs if p["original_sha256"] == row["original_digest"]
                          and p["output_sha256"] == old_digest), None)
            result = metadata.duplicate_match(data, row["data"], existing_digest=old_digest,
                                               incoming_digest=row["original_digest"], verified_conversion=proof)
            if result["status"] in ("exact", "converted"):
                matches.append(target)
            elif old_digest == row["digest"]:
                matches.append(target)
            elif result["status"] in ("conflict", "unverified"):
                raise NeedsReview(result["reason"] + ": " + target["path"])
        if len(matches) > 1:
            raise NeedsReview("More than one canonical item matches; review existing duplicates first.")
        if matches:
            return matches[0]
        if unverified:
            raise NeedsReview("Possible duplicate cannot be verified: %s %s" % (unverified[0][1], unverified[0][0]))
        return None

    def _date_change_problem(self, target, incoming):
        existing = target["data"]
        if (existing.get("metadata_version") != metadata.METADATA_VERSION or incoming.get("date_source") != "manual") \
                and capture_dates.legacy_date_conflict(existing["date_taken"], incoming["date_taken"]):
            return "Existing capture date differs by more than 48 hours; retained it for review."
        path, _ = metadata.managed_paths(self.cfg.root, incoming["date_taken"], existing["id"],
                                         os.path.splitext(target["path"])[1])
        if metadata.archive_relocation_blocked(existing, target["path"], path):
            return "Existing media references a track archive; retained its capture date to keep the pair together."
        return None

    def _plan(self):
        config.require_available(self.cfg)
        catalog = {"sizes": {}, "ids": {}, "originals": {}}
        for target in self._inventory():
            self._catalog_add(catalog, target)
        self.job["targets"] = {}
        self.job["duplicate_count"], self.job["date_changes"], self.job["first_duplicate"] = 0, 0, None
        for number, row in enumerate(self.job["rows"]):
            self._checkpoint("Reading capture dates and verifying identity", number, len(self.job["rows"]))
            if row.get("result"):
                continue
            try:
                self._prepare(row, number)
                target = self._find_target(row, catalog)
                if target is None:
                    conversion = row["data"].get("converted_from")
                    original = (metadata.full_digest(conversion["sha256"])
                                if isinstance(conversion, dict) and conversion.get("sha256") else None)
                    target = {"path": row["path"], "metadata_path": row["metadata_path"], "data": row["data"],
                              "signature": _signature(row["payload"]), "digest": row["digest"],
                              "metadata_digest": None, "planned": True, "key": "new-%d" % number,
                              "source": row["source"], "identity": row["data"]["id"], "converted": original}
                    self._catalog_add(catalog, target)
                    row["duplicate"] = False
                else:
                    target.setdefault("key", "existing-%s" % _hash(target["path"].encode()))
                    row["duplicate"] = True
                    self.job["duplicate_count"] += 1
                    if target["data"].get("date_source") != "manual" \
                            and target["data"]["date_taken"] != row["data"]["date_taken"] \
                            and not self._date_change_problem(target, row["data"]):
                        self.job["date_changes"] += 1
                    if self.job["first_duplicate"] is None:
                        self.job["first_duplicate"] = {
                            "existing": {**{k: target["data"].get(k) for k in ("title", "date_taken", "description")},
                                         "file": target.get("source", target["path"]), "in_batch": bool(target.get("planned"))},
                            "incoming": {**{k: row["data"].get(k) for k in ("title", "date_taken", "description")},
                                         "file": row["source"]}}
                row["target"] = target["key"]
                self.job["targets"].setdefault(target["key"], copy.deepcopy(target))
                self._save_target(target["key"])
            except NeedsReview as error:
                row["result"] = "skipped" if row.get("cloud") and not self.job.get("allow_download") else "needs_review"
                self._issue(row["source"], row["result"], error)
            except (OSError, ValueError, video_convert.ConversionError) as error:
                row["result"] = "failed"
                self._issue(row["source"], "failed", error)
            self._save_row(number)
            self._save()
        _write(self.directory / "digests.json", _encoded(self.cache))
        self.job["planned"] = True
        if self.job["duplicate_count"] and self.job["policy"] is None:
            self.job["state"], self.job["phase"] = "awaiting_preference", "Choose one metadata preference for this import"
        else:
            self.job["state"] = "importing"
            self._save()
            self._execute()

    def _check_source_sidecar(self, path):
        if _linked(path) or not Path(path).resolve().is_relative_to(Path(self.job["source"]).resolve()):
            raise NeedsReview("Source metadata path changed or now leaves the selected directory.")
        if not library.is_local(path) and not self.job.get("allow_download"):
            raise NeedsReview("Source metadata became online-only; downloading was not approved.")

    def _check_source(self, row):
        path = row["source"]
        if _linked(path) or not Path(path).resolve().is_relative_to(Path(self.job["source"]).resolve()):
            raise NeedsReview("Source path changed or now leaves the selected directory.")
        if not library.is_local(path) and not self.job.get("allow_download"):
            raise NeedsReview("Source became online-only; downloading was not approved.")
        if _signature(path) != row["signature"] or photo_id.file_digest(path) != row["original_digest"]:
            raise NeedsReview("Source media changed since planning.")
        if row["sidecar"]:
            self._check_source_sidecar(row["sidecar"])
            if _hash(Path(row["sidecar"]).read_bytes()) != row["metadata_digest"]:
                raise NeedsReview("Source metadata changed since planning.")

    def _destination(self, path):
        root = Path(self.cfg.roots[0].path)
        candidate = Path(path)
        if not candidate.resolve().is_relative_to(root.resolve()) or candidate == root:
            raise ValueError("Import destination leaves the managed Media directory.")
        current = candidate.parent
        while current != root.parent:
            if _linked(current):
                raise ValueError("Import destination contains a linked directory.")
            if current == root:
                break
            current = current.parent
        return candidate

    def _check_collision(self, path, sidecar, old_path=None, old_sidecar=None):
        path, sidecar = self._destination(path), self._destination(sidecar)
        allowed = {os.path.normcase(os.path.abspath(p)) for p in (old_path, old_sidecar) if p}
        if path.parent.is_dir():
            for existing in path.parent.iterdir():
                if os.path.normcase(os.path.abspath(existing)) in allowed:
                    continue
                if existing.name.casefold() in (path.name.casefold(), sidecar.name.casefold()) \
                        or existing.stem.casefold() == path.stem.casefold():
                    raise NeedsReview("A destination or shared media/metadata stem already exists: %s" % existing)

    def _check_target(self, target):
        path, sidecar = target["path"], target["metadata_path"]
        self._destination(path)
        self._destination(sidecar)
        if _linked(path) or _linked(sidecar):
            raise NeedsReview("A duplicate's media or metadata was replaced by a link.")
        if target.get("planned"):
            raise NeedsReview("The earlier item representing this duplicate did not import successfully.")
        if not library.is_local(path) or not library.is_local(sidecar):
            raise NeedsReview("The duplicate became online-only; download it before merging metadata.")
        if (_signature(path) != target["signature"] or photo_id.file_digest(path) != target["digest"]
                or _hash(Path(sidecar).read_bytes()) != target["metadata_digest"]):
            raise NeedsReview("An existing item changed after duplicate planning; start a new import.")

    def _execute(self):
        for number, row in enumerate(self.job["rows"]):
            self._checkpoint("Copying and merging", number, len(self.job["rows"]))
            config.require_available(self.cfg)
            if row.get("result"):
                continue
            try:
                target = self.job["targets"][row["target"]]
                self._check_source(row)
                if row["duplicate"]:
                    self._check_target(target)
                    policy = metadata.MergePolicy(**self.job["policy"])
                    if policy.update_dates and target["data"].get("date_source") != "manual":
                        problem = self._date_change_problem(target, row["data"])
                        if problem:
                            self._issue(row["source"], "warning", problem)
                            policy = metadata.MergePolicy(policy.prefer)
                    data = metadata.merge_metadata(target["data"], row["data"], policy,
                                                    decision=row["decision"], imported_at=self.job["event_time"])["metadata"]
                    path, sidecar = metadata.managed_paths(self.cfg.root, data["date_taken"], data["id"],
                                                           os.path.splitext(target["path"])[1])
                    outcome = "already_imported" if data == target["data"] else "merged"
                else:
                    data, path, sidecar = row["data"], row["path"], row["metadata_path"]
                    outcome = "imported"
                if outcome == "already_imported":
                    row["result"] = outcome
                    self._save_row(number)
                    self._save()
                    continue
                self._check_collision(path, sidecar, target["path"] if row["duplicate"] else None,
                                      target["metadata_path"] if row["duplicate"] else None)
                with self.app.index.mutation(), self.app.rotate_lock:
                    self._check_source(row)
                    if row["duplicate"]:
                        self._check_target(target)
                    self._commit(number, row, target, data, path, sidecar, outcome)
            except RecoveryRequired:
                raise
            except (OSError, ValueError, video_convert.ConversionError) as error:
                row["result"] = "needs_review" if isinstance(error, (NeedsReview, metadata.MetadataConflict)) else "failed"
                self._issue(row["source"], row["result"], error)
                self._save_row(number)
                self._save()
        self._refresh_index()
        self.job["done"] = len(self.job["rows"])
        self.job["state"], self.job["phase"] = "completed", "Import finished; review any skipped or failed items"

    def _refresh_index(self):
        self.app.index.scan()
        self.app.store.refresh()

    @contextmanager
    def _stage_output(self, operation, destination):
        temporary = Path(destination).with_name(".import-%s.tmp" % uuid.uuid4().hex)
        staged = {"path": str(temporary), "identity": None}
        operation["staged"][destination] = staged
        self._save_operation(operation)
        with temporary.open("xb") as output:
            info = os.fstat(output.fileno())
            staged["identity"] = [info.st_dev, info.st_ino]
            self._save_operation(operation)
            yield temporary, output
            output.flush()
            os.fsync(output.fileno())

    def _publish_staged(self, operation, temporary, destination):
        # Record the fully written file's identity before it can appear at the final path.
        operation["created"][destination] = operation["staged"][destination]["identity"]
        self._save_operation(operation)
        try:
            if sys.platform == "win32":
                os.rename(temporary, destination)
            elif sys.platform == "darwin":
                macos.rename_exclusive(temporary, destination)
            else:
                os.link(temporary, destination)
                temporary.unlink()
        except FileExistsError:
            del operation["created"][destination]
            self._save_operation(operation)
            raise

    def _commit(self, number, row, target, data, path, sidecar, outcome):
        old_path = target["path"] if row["duplicate"] else None
        old_sidecar = target["metadata_path"] if row["duplicate"] else None
        before = Path(old_sidecar).read_bytes() if old_sidecar else None
        if before is not None and _hash(before) != target["metadata_digest"]:
            raise NeedsReview("Destination metadata changed just before commit.")
        self._check_collision(path, sidecar, old_path, old_sidecar)
        operation = {"row": number, "target": row["target"], "old_path": old_path, "old_sidecar": old_sidecar,
                     "path": path, "sidecar": sidecar, "digest": target["digest"] if old_path else row["digest"],
                     "before": base64.b64encode(before).decode() if before is not None else None,
                     "after": data, "staged": {}, "created": {}, "outcome": outcome, "state": "intent"}
        self._save_operation(operation)
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            if path != old_path:
                with self._stage_output(operation, path) as (temporary, output):
                    with open(old_path or row["payload"], "rb") as source:
                        shutil.copyfileobj(source, output, length=1 << 20)
                if photo_id.file_digest(temporary) != operation["digest"]:
                    raise OSError("Copied media failed full digest verification.")
                shutil.copystat(old_path or row["source"], temporary)
                self._publish_staged(operation, temporary, path)
            self._check_source(row)
            encoded = _encoded(data)
            if sidecar != old_sidecar:
                with self._stage_output(operation, sidecar) as (temporary, output):
                    output.write(encoded)
                self._publish_staged(operation, temporary, sidecar)
            else:
                if Path(sidecar).read_bytes() != before:
                    raise NeedsReview("Destination metadata changed just before commit.")
                _write(sidecar, encoded)
            if Path(sidecar).read_bytes() != encoded:
                raise OSError("Metadata publication verification failed.")
            if old_path and path != old_path:
                self._check_target(target)
                Path(old_path).unlink()
                Path(old_sidecar).unlink()
            operation["state"] = "committed"
            operation["target_after"] = {"path": path, "metadata_path": sidecar, "data": data,
                                          "digest": operation["digest"], "signature": _signature(path),
                                          "metadata_digest": _hash(encoded), "key": row["target"], "planned": False}
            self._save_operation(operation)
        except Exception as error:
            try:
                self._rollback(operation, allow_unowned=isinstance(error, FileExistsError))
            except (OSError, ValueError, RecoveryRequired) as recovery:
                raise RecoveryRequired("Import failed: %s; rollback needs attention: %s" % (error, recovery)) from error
            raise
        self._acknowledge(operation)
        try:
            self._update_index(operation)
        except (OSError, ValueError, RuntimeError) as error:
            self._issue(path, "failed", "Files were saved, but index refresh failed; a final rescan will retry: %s" % error)

    def _save_operation(self, operation):
        _write(self._path("pending.json"), _encoded(operation))
        if operation["state"] == "committed":
            _write(self._path("commits/%d.json" % operation["row"]), _encoded(operation))

    def _acknowledge(self, operation):
        row = self.job["rows"][operation["row"]]
        row["result"] = operation["outcome"]
        self.job["targets"][operation["target"]] = operation["target_after"]
        self._save_target(operation["target"])
        self._save_row(operation["row"])
        self._save()
        self._path("pending.json").unlink()

    def _update_index(self, operation):
        target = operation["target_after"]
        path, sidecar, data = target["path"], target["metadata_path"], target["data"]
        st = os.stat(path)
        root = self.cfg.roots[0]
        rel = os.path.relpath(path, root.path)
        item = library.Item(library.item_key(root.name, rel), root.name, 0, rel, path, data["type"], st.st_size, True,
                            "local", capture_dates.parse_date(data["date_taken"]), data["date_source"], sidecar,
                            sidecar, str(data["id"]), data.get("title", ""), tuple(sorted(data)), st.st_mtime_ns,
                            library.rotation_of(data))
        old = next((i for i in self.app.index.items if i.path == operation["old_path"]), None)
        if old is not None:
            self.app.index.replace(old, item, data)
        elif self.app.index.add([item]) != [item]:
            raise RuntimeError("Files were committed but could not be added to the viewer index. Rescan the library.")

    def _rollback(self, operation, *, allow_unowned=False):
        path, sidecar = Path(operation["path"]), Path(operation["sidecar"])
        for name in ("path", "sidecar", "old_path", "old_sidecar"):
            if operation.get(name):
                self._destination(operation[name])
        old = Path(operation["old_path"]) if operation["old_path"] else None
        old_sidecar = Path(operation["old_sidecar"]) if operation["old_sidecar"] else None
        after = _encoded(operation["after"])
        remove = []
        for candidate, expected in ((sidecar, _hash(after)), (path, operation["digest"])):
            if candidate in (old, old_sidecar) or not os.path.lexists(candidate):
                continue
            owned = operation["created"].get(str(candidate))
            if owned is None and allow_unowned:
                continue
            if owned is None or _linked(candidate) or owned != _signature(candidate)[2:]:
                raise RecoveryRequired("A destination collision is not owned by this transaction: %s" % candidate)
            if photo_id.file_digest(candidate) != expected:
                raise RecoveryRequired("A published output was externally changed: %s" % candidate)
            remove.append(candidate)
        for staged in operation.get("staged", {}).values():
            candidate = self._destination(staged["path"])
            if os.path.lexists(candidate):
                if staged["identity"] is None or _linked(candidate) or staged["identity"] != _signature(candidate)[2:]:
                    raise RecoveryRequired("A staging file is not owned by this transaction: %s" % candidate)
                remove.append(candidate)
        missing_old = old is not None and not old.exists()
        if missing_old:
            if not path.exists() or photo_id.file_digest(path) != operation["digest"]:
                raise RecoveryRequired("Neither verified original nor published media is available for rollback.")
        elif old is not None and photo_id.file_digest(old) != operation["digest"]:
            raise RecoveryRequired("Original media was externally changed; rollback will preserve both versions.")
        before = base64.b64decode(operation["before"]) if operation["before"] is not None else None
        if old_sidecar is not None:
            current = old_sidecar.read_bytes() if old_sidecar.exists() else None
            if current not in (None, before, after):
                raise RecoveryRequired("Metadata was externally edited; rollback will not overwrite it.")
        if missing_old:
            with old.open("xb") as output, path.open("rb") as source:
                shutil.copyfileobj(source, output)
            shutil.copystat(path, old)
        if old_sidecar is not None and current != before:
            _write(old_sidecar, before)
        for candidate in remove:
            candidate.unlink()
        operation["state"] = "rolled_back"
        self._save_operation(operation)
        if old is not None:
            target = self.job["targets"][operation["target"]]
            target["signature"] = _signature(old)
            self._save_target(operation["target"])
        self._path("pending.json").unlink()

    def _recover_and_resume(self):
        pending = self._path("pending.json")
        if pending.exists():
            operation = _read(pending)
            with self.app.index.mutation(), self.app.rotate_lock:
                if operation["state"] == "committed":
                    target = operation["target_after"]
                    self._destination(target["path"])
                    self._destination(target["metadata_path"])
                    if (photo_id.file_digest(target["path"]) != target["digest"]
                            or _hash(Path(target["metadata_path"]).read_bytes()) != target["metadata_digest"]):
                        raise RecoveryRequired("A committed import output changed; inspect the retained recovery journal.")
                    self._acknowledge(operation)
                else:
                    self._rollback(operation)
        self._refresh_index()
        if self.job.get("origin") and not self.job.get("exported"):
            self._export()
        elif not self.job.get("confirmed"):
            self._scan()
        elif not self.job.get("planned"):
            self._plan()
        elif self.job["duplicate_count"] and self.job.get("policy") is None:
            self.job["state"] = "awaiting_preference"
        else:
            self.job["state"] = "importing"
            self._execute()

    def _cleanup_payloads(self):
        for path in self._path().parent.glob("payload-*"):
            if path.is_file() and path.parent == self._path().parent:
                path.unlink()
        staging = self._path().parent / PHOTOS_STAGING
        if self.job.get("origin") and staging.is_dir() and not _linked(staging):
            # Finished Photos jobs keep their log and records, not the exported copies.
            shutil.rmtree(staging)
