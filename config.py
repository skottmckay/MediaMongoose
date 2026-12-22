"""Viewer settings: which folders are libraries, where collections live and where caches go.

Settings are read from <app dir>\\config.json. If that file does not exist, it is created from the media folder
given with --default-directory. The app dir is under %LOCALAPPDATA% on Windows and Application Support on macOS,
outside the repository, because it holds personal data and caches.
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass, field


def _default_app_base(platform, home, local_app_data):
    if platform == "darwin":
        return os.path.join(home, "Library", "Application Support")
    return local_app_data or home


APP_BASE = _default_app_base(sys.platform, os.path.expanduser("~"), os.environ.get("LOCALAPPDATA"))
APP_DIR = os.path.join(APP_BASE, "MediaViewer")
FOLDER_PORT = 8766  # next to the default 8765, so a viewer on a folder can run beside the one on the libraries
FOLDER_CACHE = "folder_cache"  # <app dir>\folder_cache\<tag>: everything cached for one --folder; nothing else in it

DEFAULT_PORT = 8765
DEFAULT_CONVERSION_CACHE_MAX_MB = 1024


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
    missing = [k for k in ("roots", "collections_dir") if k not in data]
    if missing:
        raise ValueError("config is missing: %s" % ", ".join(missing))
    roots = [Root(r["name"], r["path"]) for r in data["roots"]]
    names = [r.name.lower() for r in roots]
    if len(set(names)) != len(names):
        raise ValueError("root names must be unique: %s" % [r.name for r in roots])
    temp_dir = data["temp_dir"] if "temp_dir" in data else tempfile.gettempdir()
    if not isinstance(temp_dir, str) or not temp_dir.strip() or not os.path.isabs(temp_dir):
        raise ValueError("temp_dir must be an absolute folder path")
    cache_max = data.get("conversion_cache_max_mb", DEFAULT_CONVERSION_CACHE_MAX_MB)
    if type(cache_max) is not int or cache_max <= 0:
        raise ValueError("conversion_cache_max_mb must be a positive integer (MiB)")
    return Config(roots, data["collections_dir"], int(data.get("port", DEFAULT_PORT)), app_dir,
                  temp_dir=os.path.normpath(temp_dir), conversion_cache_max_mb=cache_max)


def directory_settings(directory, app_dir=APP_DIR):
    """Config data for one existing media directory, with collections beside the config."""
    root = _directory_root(directory)
    return {"roots": [{"name": root.name, "path": root.path}],
            "collections_dir": os.path.join(app_dir, "collections"), "port": DEFAULT_PORT,
            "temp_dir": tempfile.gettempdir(), "conversion_cache_max_mb": DEFAULT_CONVERSION_CACHE_MAX_MB}


def load(path=None, default_directory=None):
    """Read the config, creating it from `default_directory` only when missing. Existing settings are unchanged."""
    path = path or os.path.join(APP_DIR, "config.json")
    app_dir = os.path.dirname(os.path.abspath(path))
    if not os.path.exists(path):
        if not default_directory:
            raise ValueError("config not found: %s. Create it by starting the viewer with --default-directory PATH, "
                             "the existing media folder to index." % path)
        data = directory_settings(default_directory, app_dir)
        os.makedirs(app_dir, exist_ok=True)
        with open(path, "x", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    return from_dict(data, app_dir)
