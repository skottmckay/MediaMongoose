"""Apple Photos libraries: detection, and export through the external osxphotos tool for managed Import.

A Photos library package holds UUID-named originals, generated derivatives and a database that alone knows
capture-date adjustments, titles, keywords and people. Browsing its files directly gives misleading results,
so Preview refuses it and Import exports it with osxphotos into a staging folder first.
"""
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading

import programs

LIBRARY_SUFFIXES = (".photoslibrary", ".photolibrary")
TEMPLATE = Path(__file__).with_name("photos_sidecar.mako")
INSTALL_HINT = ("Install osxphotos with \"uv tool install --python 3.13 osxphotos\" (see INSTALL.md), "
                "then restart MediaMongoose.")
PERMISSION_HINT = ("Allow MediaMongoose in System Settings > Privacy & Security > Full Disk Access, "
                   "and allow it to control Photos under Automation, then restart MediaMongoose.")
_PROGRESS = re.compile(r"\((\d+)/(\d+)\)\s*$")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class ExportError(RuntimeError):
    pass


class Cancelled(Exception):
    pass


def is_library_name(name):
    return name.casefold().endswith(LIBRARY_SUFFIXES)


def library_of(path):
    """The Photos library package containing path (or path itself), else None."""
    current = Path(os.path.abspath(path))
    for candidate in (current, *current.parents):
        if is_library_name(candidate.name):
            return str(candidate)
    return None


def default_library():
    if sys.platform != "darwin":
        return None
    path = Path.home() / "Pictures" / "Photos Library.photoslibrary"
    return str(path) if path.is_dir() else None


def find_osxphotos():
    configured = os.environ.get("OSXPHOTOS")
    if configured:
        return configured if os.path.isfile(configured) and os.access(configured, os.X_OK) else None
    return programs.find("osxphotos")


def status():
    """What the Import panel needs to offer Apple Photos; None where Photos is unavailable."""
    if sys.platform != "darwin":
        return None
    return {"library": default_library(), "osxphotos": bool(find_osxphotos()), "install": INSTALL_HINT}


def export_command(osxphotos, library, destination, exportdb):
    return [osxphotos, "export", str(destination), "--library", str(library), "--exportdb", str(exportdb),
            "--directory", "{created.year}/{created.mm}",
            "--skip-live", "--skip-bursts", "--skip-original-if-edited",
            "--download-missing", "--retry", "3", "--update", "--verbose", "--no-progress",
            "--sidecar-template", str(TEMPLATE), "{filepath}.json", "none"]


def _environment():
    # A frozen app must not pass its own bundled Python/loader settings to osxphotos' interpreter.
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith(("PYTHON", "_PYI", "_MEIPASS", "DYLD_"))}
    environment.update(NO_COLOR="1", TERM="dumb", COLUMNS="10000")
    return environment


def run_export(library, destination, exportdb, log_path, *, cancelled, progress, extra_args=()):
    """Exports library into destination, resuming from exportdb, until done or cancelled (an Event).
    Calls progress(done, total) as photos are processed; writes the complete tool output to log_path."""
    osxphotos = find_osxphotos()
    if not osxphotos:
        raise ExportError("osxphotos was not found. " + INSTALL_HINT)
    if not TEMPLATE.is_file():
        raise ExportError("The Apple Photos metadata template is missing from this installation.")
    Path(destination).mkdir(parents=True, exist_ok=True)
    command = export_command(osxphotos, library, destination, exportdb) + list(extra_args)
    lines = queue.Queue()
    tail = []
    with open(log_path, "a", encoding="utf-8") as log:
        log.write("$ " + subprocess.list2cmdline(command) + "\n")
        log.flush()
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                   env=_environment(), **programs.subprocess_options())

        def read():
            for line in process.stdout:
                lines.put(line)
            lines.put(None)

        reader = threading.Thread(target=read, name="osxphotos-output", daemon=True)
        reader.start()
        try:
            while True:
                if cancelled.is_set():
                    raise Cancelled()
                try:
                    line = lines.get(timeout=0.25)
                except queue.Empty:
                    continue
                if line is None:
                    break
                line = _ANSI.sub("", line).rstrip()
                log.write(line + "\n")
                log.flush()
                tail = (tail + [line])[-20:]
                found = _PROGRESS.search(line) if line.startswith("Exporting ") else None
                if found:
                    progress(int(found.group(1)), int(found.group(2)))
            code = process.wait()
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            reader.join(timeout=5)
            process.stdout.close()
    output = "\n".join(tail)
    if code != 0:
        if "Operation not permitted" in output or "authorization" in output.casefold():
            raise ExportError("osxphotos could not read the Photos library. " + PERMISSION_HINT)
        raise ExportError("osxphotos export failed (exit %d): %s" % (code, tail[-1] if tail else "no output"))
    summary = next((line for line in reversed(tail) if line.startswith("Processed:")), "")
    return summary
