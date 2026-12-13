"""Executable discovery that also covers standard macOS package locations."""
import os
import shutil
import sys


def find(name, app_bundles=()):
    found = shutil.which(name)
    if found:
        return found
    if sys.platform != "darwin":
        return None
    folders = ["/opt/homebrew/bin", "/usr/local/bin"]
    home = os.path.expanduser("~")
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
