"""Viewer settings: one library root, with Media and Collections children, and local caches.

Settings are read from <app dir>\\config.json. First-run UI or --default-directory initializes a missing config
from an empty or conforming library. The app dir is under %LOCALAPPDATA% on Windows and Application Support on macOS,
outside the repository, because it holds personal data and caches.
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass, field

import apple_photos


def _default_app_base(platform, home, local_app_data):
    if platform == "darwin":
        return os.path.join(home, "Library", "Application Support")
    return local_app_data or home


APP_BASE = _default_app_base(sys.platform, os.path.expanduser("~"), os.environ.get("LOCALAPPDATA"))
APP_DIR = os.path.join(APP_BASE, "MediaMongoose")
MEDIA_DIRECTORY = "Media"
COLLECTIONS_DIRECTORY = "Collections"
FOLDER_PORT = 8766  # next to the default 8765, so a viewer on a folder can run beside the one on the libraries
FOLDER_CACHE = "folder_cache"  # <app dir>\folder_cache\<tag>: everything cached for one --folder; nothing else in it

DEFAULT_PORT = 8765
DEFAULT_CONVERSION_CACHE_MAX_MB = 1024


class ConfigMissing(ValueError):
    pass


class LibraryUnavailable(ValueError):
    pass


@dataclass
class Root:
    name: str
    path: str


@dataclass
class Config:
    roots: list = field(default_factory=list)
    collections_dir: str = ""
    port: int = DEFAULT_PORT
    app_dir: str = APP_DIR  # where this configuration keeps its caches (the index, thumbnails, converted videos)
    index_name: str = "index_cache.json"
    folder: str | None = None  # set only for --folder, so another launch can identify and reuse this viewer
    temp_dir: str = field(default_factory=tempfile.gettempdir)
    root: str = ""
    conversion_cache_max_mb: int = DEFAULT_CONVERSION_CACHE_MAX_MB

    def cache_path(self, *parts):
        return os.path.join(self.app_dir, *parts)


def _folder_dirs(folder, app_dir):
    """(cache dir, collections dir, tag) for a --folder. The tag is a hash of the folder's path."""
    tag = hashlib.sha1(os.path.normcase(os.path.abspath(folder)).encode("utf-8")).hexdigest()[:10]
    return os.path.join(app_dir, FOLDER_CACHE, tag), os.path.join(app_dir, "folders", tag, "collections"), tag


def _directory_root(folder):
    folder = os.path.abspath(folder)
    if not os.path.isdir(folder):
        raise ValueError("not a folder: %s" % folder)
    photos = apple_photos.library_of(folder)
    if photos is not None:
        raise ValueError("%s is an Apple Photos library. Its files are internal copies whose dates and details "
                         "live in Photos' database, so it cannot be previewed. Use Import in a Standard library "
                         "to export it through Photos." % photos)
    name = os.path.basename(folder.rstrip("\\/")) or folder.rstrip("\\/") or folder
    return Root(name, folder)


def for_folder(folder, app_dir=APP_DIR):
    """Settings for looking at one arbitrary folder (and everything below it), ignoring config.json. Nothing is
    shared with the configured libraries: the index, thumbnails and converted videos go to <app dir>\\folder_cache\\<tag>,
    which can be deleted at any time (see clean_folder_cache), and its collections, which are the user's data and not a
    cache, to <app dir>\\folders\\<tag>\\collections."""
    root = _directory_root(folder)
    cache_dir, collections_dir, _ = _folder_dirs(root.path, app_dir)
    return Config([root], collections_dir, FOLDER_PORT, cache_dir, folder=root.path)


def clean_folder_cache(folder, app_dir=APP_DIR):
    """Deletes everything that viewing this folder with --folder cached, and returns (bytes freed, the folder's
    collections directory if it holds any, else None). Only that folder's own cache directory is touched, never the
    libraries' caches, so it does not matter whether the folder is also a library in config.json. Its collections are
    kept. The folder itself need not exist any more."""
    cache_dir, collections_dir, tag = _folder_dirs(folder, app_dir)
    # before folder_cache existed, a folder's index sat in the app dir next to the libraries'
    doomed = [cache_dir, os.path.join(app_dir, "index_folder_%s.json" % tag)]
    freed = 0
    for path in doomed:
        if os.path.isdir(path):
            freed += sum(os.path.getsize(os.path.join(d, f)) for d, _, files in os.walk(path) for f in files)
            shutil.rmtree(path)
        elif os.path.isfile(path):
            freed += os.path.getsize(path)
            os.remove(path)
    kept = collections_dir if os.path.isdir(collections_dir) and os.listdir(collections_dir) else None
    return freed, kept


def from_dict(data, app_dir=APP_DIR):
    if not isinstance(data, dict):
        raise ValueError("config must contain a JSON object")
    obsolete = [key for key in ("roots", "collections_dir") if key in data]
    if obsolete:
        raise ValueError("obsolete config setting(s): %s; use one root with Media and Collections subfolders"
                         % ", ".join(obsolete))
    root = data.get("root")
    if not isinstance(root, str) or not root.strip() or not os.path.isabs(root):
        raise ValueError("root must be an absolute library folder path")
    root = os.path.normpath(root)
    name = os.path.basename(root) or root
    roots = [Root(name, os.path.join(root, MEDIA_DIRECTORY))]
    temp_dir = data["temp_dir"] if "temp_dir" in data else tempfile.gettempdir()
    if not isinstance(temp_dir, str) or not temp_dir.strip() or not os.path.isabs(temp_dir):
        raise ValueError("temp_dir must be an absolute folder path")
    cache_max = data.get("conversion_cache_max_mb", DEFAULT_CONVERSION_CACHE_MAX_MB)
    if type(cache_max) is not int or cache_max <= 0:
        raise ValueError("conversion_cache_max_mb must be a positive integer (MiB)")
    try:
        port = int(data.get("port", DEFAULT_PORT))
    except (TypeError, ValueError) as error:
        raise ValueError("port must be an integer between 0 and 65535") from error
    if not 0 <= port <= 65535:
        raise ValueError("port must be an integer between 0 and 65535")
    return Config(roots, os.path.join(root, COLLECTIONS_DIRECTORY), port, app_dir,
                  temp_dir=os.path.normpath(temp_dir), root=root, conversion_cache_max_mb=cache_max)


def _library_settings(root):
    return {"root": root, "port": DEFAULT_PORT, "temp_dir": tempfile.gettempdir(),
            "conversion_cache_max_mb": DEFAULT_CONVERSION_CACHE_MAX_MB}


def inspect_directory(directory, app_dir=APP_DIR, *, create=False):
    import library_layout
    return library_layout.inspect(directory, app_dir, tempfile.gettempdir(), create)


def require_available(cfg):
    if cfg.root and any(not os.path.isdir(path) for path in (cfg.root, cfg.roots[0].path, cfg.collections_dir)):
        raise LibraryUnavailable("The configured library is unavailable or its Media/Collections folders are "
                                 "missing: %s. Reconnect the drive or restore the folders, then retry. "
                                 "The configuration has not been changed." % cfg.root)


def initialize(path, directory, *, create=False, revision=None):
    """Validate and exclusively publish a new config; never overwrite a concurrent configuration."""
    path = os.path.abspath(path)
    if os.path.lexists(path):
        return load(path)
    app_dir = os.path.dirname(path)
    plan = inspect_directory(directory, app_dir, create=create)
    if revision is not None and revision != plan["revision"]:
        raise ValueError("The selected library changed. Check the folder again before continuing.")
    data = _library_settings(plan["root"])
    cfg = from_dict(data, app_dir)
    made, temporary = [], None
    try:
        for directory in (cfg.root, cfg.roots[0].path, cfg.collections_dir):
            if not os.path.exists(directory):
                os.mkdir(directory)
                made.append(directory)
        os.makedirs(app_dir, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=app_dir, prefix="config-", suffix=".tmp",
                                         encoding="utf-8", newline="\n", delete=False) as output:
            temporary = output.name
            json.dump(data, output, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        try:
            if sys.platform == "win32":
                os.rename(temporary, path)  # refuses to overwrite on Windows
            else:
                os.link(temporary, path)  # POSIX rename would overwrite
        except FileExistsError:
            existing = load(path)
            if existing.root != cfg.root:
                while made:
                    os.rmdir(made[-1])
                    made.pop()
            return existing
        return cfg
    except (OSError, ValueError):
        while made:
            directory = made[-1]
            try:
                os.rmdir(directory)
                made.pop()
            except OSError as error:
                raise OSError("Setup failed; could not remove the newly created empty folder %s: %s"
                              % (directory, error)) from error
        raise
    finally:
        if temporary and os.path.exists(temporary):
            os.remove(temporary)


def load(path=None, default_directory=None):
    """Read the config, creating it from `default_directory` only when missing. Existing settings are unchanged."""
    path = path or os.path.join(APP_DIR, "config.json")
    app_dir = os.path.dirname(os.path.abspath(path))
    if not os.path.exists(path):
        if not default_directory:
            raise ConfigMissing("config not found: %s. Start the viewer to set up a library, or use "
                                "--default-directory PATH for noninteractive setup." % path)
        return initialize(path, default_directory)
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    return from_dict(data, app_dir)
