"""Metadata, file publication, and Trash operations on macOS."""
import ctypes
import os
import subprocess
import sys

_Foundation = None


def _foundation():
    global _Foundation
    if sys.platform != "darwin":
        raise RuntimeError("macOS adapters are only available on macOS")
    if _Foundation is None:
        try:
            import Foundation
        except ImportError as e:
            raise RuntimeError("macOS support needs pyobjc-framework-Cocoa; install requirements.txt") from e
        _Foundation = Foundation
    return _Foundation


def _provider_attributes(path):
    """Names of provider-related extended attributes, without reading file content or attribute values."""
    libc = ctypes.CDLL(None, use_errno=True)
    listxattr = libc.listxattr
    listxattr.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    listxattr.restype = ctypes.c_ssize_t
    raw = os.fsencode(path)
    size = listxattr(raw, None, 0, 0)
    if size < 0:
        return None
    buffer = ctypes.create_string_buffer(size)
    if size and listxattr(raw, buffer, size, 0) < 0:
        return None
    names = buffer.raw.split(b"\0")
    return tuple(name.decode("utf-8", "replace").lower() for name in names if name)


def availability(path):
    """'local', 'online-only', or 'unknown' without opening the file."""
    Foundation = _foundation()
    url = Foundation.NSURL.fileURLWithPath_(os.path.abspath(path))
    okay, ubiquitous, error = url.getResourceValue_forKey_error_(
        None, Foundation.NSURLIsUbiquitousItemKey, None)
    if not okay or error:
        return "unknown"
    okay, status, error = url.getResourceValue_forKey_error_(
        None, Foundation.NSURLUbiquitousItemDownloadingStatusKey, None)
    if not okay or error:
        return "unknown"
    if status is not None or ubiquitous:
        if status is None:
            return "unknown"
        local_statuses = tuple(getattr(Foundation, name, None) for name in (
            "NSURLUbiquitousItemDownloadingStatusDownloaded",
            "NSURLUbiquitousItemDownloadingStatusCurrent"))
        return "local" if status in local_statuses else "online-only"
    names = _provider_attributes(path)
    if names is None:
        return "unknown"
    if any("fileprovider" in name or "onedrive" in name or name.startswith("com.microsoft") for name in names):
        return "unknown"
    return "local"


def rename_exclusive(source, destination):
    """Atomically rename without overwriting on a macOS volume."""
    libc = ctypes.CDLL(None, use_errno=True)
    rename = libc.renamex_np
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    rename_excl = 0x00000004  # Darwin RENAME_EXCL
    if rename(os.fsencode(source), os.fsencode(destination), rename_excl) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), os.fspath(source), None, os.fspath(destination))


def trash(path):
    """Move `path` to the native Trash and return the exact resulting Trash URL path."""
    Foundation = _foundation()
    manager = Foundation.NSFileManager.defaultManager()
    # OneDrive's ~/OneDrive path is a symlink into CloudStorage. Passing the alias to File Provider's Trash
    # operation can be rejected as a permission error even though the resolved file and parent are writable.
    resolved = os.path.realpath(os.path.abspath(path))
    url = Foundation.NSURL.fileURLWithPath_(resolved)
    okay, result, error = manager.trashItemAtURL_resultingItemURL_error_(url, None, None)
    if okay and result is not None:
        return str(result.path())
    detail = str(error.localizedDescription()) if error else "the native Trash operation failed"
    try:
        return _finder_trash(path)
    except OSError as finder_error:
        raise OSError("%s; Finder also could not move it: %s" % (detail, finder_error)) from finder_error


def _finder_trash(path):
    """Ask Finder to perform a File Provider-aware move and return its exact Trash path."""
    script = (
        "on run argv\n"
        'tell application "Finder"\n'
        "set f to (POSIX file (item 1 of argv)) as alias\n"
        "set d to delete f\n"
        "return POSIX path of (d as alias)\n"
        "end tell\n"
        "end run"
    )
    try:
        result = subprocess.run(["/usr/bin/osascript", "-e", script, os.path.abspath(path)],
                                capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired as e:
        raise OSError("Finder did not finish within 30 seconds") from e
    stored = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    if result.returncode == 0 and stored and not os.path.lexists(path) and os.path.lexists(stored):
        return stored
    detail = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "unknown Finder error"
    raise OSError(detail)
