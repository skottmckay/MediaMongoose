"""Executable discovery and windowless subprocess options for desktop launches."""
import os
import shutil
import subprocess
import sys


def subprocess_options():
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def find(name, app_bundles=()):
    found = shutil.which(name)
    if found:
        return found
    if sys.platform == "win32":
        if name not in ("ffmpeg", "ffprobe"):
            return None
        local = os.environ.get("LOCALAPPDATA")
        folders = [os.path.join(local, "Microsoft", "WinGet", "Links"),
                   os.path.join(local, "Programs", "FFmpeg", "bin")] if local else []
        if os.environ.get("ProgramFiles"):
            folders.append(os.path.join(os.environ["ProgramFiles"], "FFmpeg", "bin"))
        for folder in folders:
            path = os.path.join(folder, name + ".exe")
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
        return None
    if sys.platform != "darwin":
        return None
    home = os.path.expanduser("~")
    # Finder launches get a minimal PATH; uv/pipx tools such as osxphotos install into ~/.local/bin.
    folders = ["/opt/homebrew/bin", "/usr/local/bin", os.path.join(home, ".local", "bin")]
    for application in app_bundles:
        for base in ("/Applications", os.path.join(home, "Applications")):
            folders.extend((os.path.join(base, application, "Contents", "MacOS"),
                            os.path.join(base, application, "Contents", "Resources"),
                            os.path.join(base, application, "Contents", "Resources", "bin")))
        for prefix in ("/opt/homebrew/opt/hugin-src-2025/Applications",
                       "/usr/local/opt/hugin-src-2025/Applications"):
            folders.extend((os.path.join(prefix, application, "Contents", "MacOS"),
                            os.path.join(prefix, application, "Contents", "Resources"),
                            os.path.join(prefix, application, "Contents", "Resources", "bin")))
    for folder in folders:
        path = os.path.join(folder, name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None
