"""Automatic Hugin stitching. Only the caller publishes the finished JPEG; all other files stay in scratch."""
import os
import platform
import re
import shutil
import subprocess
import sys

from PIL import Image, ImageOps

import library
import programs
from repo_modules import media_metadata, photo_id

MAX_GAP = 60
TOOLS = ("pto_gen", "cpfind", "cpclean", "checkpto", "autooptimiser", "pano_modify", "nona", "enblend")


class PanoramaError(ValueError):
    pass


def selection(items):
    items = sorted(items, key=lambda i: i.sort_key)
    if len(items) < 2 or len({i.key for i in items}) != len(items):
        raise PanoramaError("Select at least two distinct photos for a panorama.")
    if any(i.kind != "image" for i in items):
        raise PanoramaError("A panorama can contain only photos, not videos.")
    if any((b.date.replace(tzinfo=None) - a.date.replace(tzinfo=None)).total_seconds() > MAX_GAP
           for a, b in zip(items, items[1:])):
        raise PanoramaError("Selected photos must be no more than %s seconds apart, between consecutive photos." % MAX_GAP)
    return items


def tools():
    folders = [os.path.join(os.environ.get(name, default), "Hugin", "bin") for name, default in
               (("ProgramFiles", r"C:\Program Files"), ("ProgramFiles(x86)", r"C:\Program Files (x86)"))]
    found = {}
    for name in TOOLS:
        path = programs.find(name, ("Hugin.app", "Hugin"))
        if not path and os.name == "nt":
            path = next((p for folder in folders if os.path.isfile(p := os.path.join(folder, name + ".exe"))), None)
        if not path:
            if sys.platform == "darwin" and platform.machine() == "arm64":
                install = ("The official Hugin DMG is Intel-only. The third-party Apple Silicon source tap is:\n"
                           "  https://github.com/danwald/homebrew-hugin\n"
                           "Its formula may need Homebrew-version or VIGRA compatibility updates; see the "
                           "macOS Hugin notes in INSTALL.md before installing. After installation, restart "
                           "MediaMongoose. All eight Hugin command-line tools are required.")
            elif sys.platform == "darwin":
                install = ("Install an Intel macOS Hugin build, or place Hugin.app in /Applications or "
                           "~/Applications, then restart MediaMongoose. All Hugin command-line tools are required.")
            else:
                install = "Install it with 'winget install --id Hugin.Hugin -e', then restart MediaMongoose."
            raise PanoramaError("Panoramas need Hugin (%s not found). %s" % (name, install))
        found[name] = path
    return found


def run(executable, args, work):
    env = {**os.environ, "TEMP": work, "TMP": work, "TMPDIR": work, "OMP_NUM_THREADS": "4", "LC_ALL": "C",
           "PATH": os.path.dirname(executable) + os.pathsep + os.environ.get("PATH", "")}
    try:
        result = subprocess.run([executable, *args], cwd=work, env=env, capture_output=True, timeout=600,
                                text=True, encoding="utf-8", errors="replace", **programs.subprocess_options())
    except subprocess.TimeoutExpired as e:
        raise PanoramaError("%s timed out after 10 minutes; no panorama was saved." % os.path.basename(executable)) from e
    if result.returncode:
        detail = (result.stdout + "\n" + result.stderr).strip()[-3000:]
        if os.path.basename(executable).lower().startswith("checkpto"):
            raise PanoramaError("Hugin could not connect all selected photos. They need enough overlapping detail.\n"
                                + detail)
        raise PanoramaError("%s failed (exit %s): %s" % (os.path.basename(executable), result.returncode, detail))
    return result.stdout


def prepare(item, path):
    with media_metadata.image_warnings(item.path, "preparing panorama input"), Image.open(item.path) as original:
        if original.format != "MPO" and getattr(original, "n_frames", 1) != 1:
            raise PanoramaError("Animated images cannot be stitched: %s" % os.path.basename(item.path))
        image = ImageOps.exif_transpose(original)
        if item.rotation:
            image = image.rotate(-item.rotation, expand=True)
        exif = image.getexif()
        exif[0x0112] = 1
        options = {"icc_profile": original.info["icc_profile"]} if original.info.get("icc_profile") else {}
        # Pillow's libtiff compression path cannot write nested EXIF IFDs; the raw writer keeps lens metadata.
        image.convert("RGB").save(path, "TIFF", compression="raw", exif=exif, **options)


def stitch(items, work):
    """Returns a finished JPEG in work. Inputs are in capture order; neither they nor their sidecars are edited."""
    executables = tools()
    paths = []
    for n, item in enumerate(items):
        path = os.path.join(work, "input%04d.tif" % n)
        prepare(item, path)
        paths.append(path)
    project = "panorama.pto"

    def call(name, *args):
        return run(executables[name], list(args), work)

    call("pto_gen", "-o", project, *paths)
    call("cpfind", "--multirow", "--ncores=4", "-o", project, project)
    call("cpclean", "-o", project, project)
    call("checkpto", project)
    call("autooptimiser", "-a", "-l", "-s", "-m", "-o", project, project)
    call("checkpto", project)
    call("pano_modify", "--center", "--straighten", "--canvas=AUTO", "--crop=AUTO",
         "--ldr-file=TIF", "--ldr-compression=LZW", "-o", project, project)
    info = call("checkpto", "--print-output-info", project).partition("Output contains\n")[2]
    groups = re.findall(r"\[([\d, ]+)\]", info)
    included = {int(n) for group in groups for n in group.split(",")}
    if included != set(range(len(items))):
        raise PanoramaError("Hugin's crop does not include every selected photo; no panorama was saved.")
    call("nona", "-m", "TIFF_m", "-o", "remap", project)
    remapped = [os.path.join(work, "remap%04d.tif" % n) for n in range(len(items))]
    if not all(os.path.isfile(path) and os.path.getsize(path) for path in remapped):
        raise PanoramaError("Hugin did not render every selected photo; no panorama was saved.")
    blended = os.path.join(work, "blended.tif")
    call("enblend", "--compression=LZW", "-o", blended, *remapped)
    output = os.path.join(work, "panorama.jpg")
    with media_metadata.image_warnings(blended, "rendering panorama"), Image.open(blended) as image:
        image.load()
        exif = Image.Exif()
        taken = items[0].date.strftime("%Y:%m:%d %H:%M:%S")
        exif[0x0132] = taken
        exif[0x8769] = {0x9003: taken}
        if items[0].date.utcoffset() is not None:
            offset = items[0].date.strftime("%z")
            offset = offset[:3] + ":" + offset[3:]
            exif[0x8769].update({0x9010: offset, 0x9011: offset})
        options = {"icc_profile": image.info["icc_profile"]} if image.info.get("icc_profile") else {}
        image.convert("RGB").save(output, "JPEG", quality=95, subsampling=0, exif=exif, **options)
    return output


def metadata(items, originals, digest, name):
    data = {}
    text_values = {"title": [], "description": []}
    excluded = {*library.READONLY_FIELDS, "rotation", "source", "previous_names", "original_date_taken",
                "date_history", "date_timezone_source", "iphoto", "iphoto_assets", "iphoto_asset_uuids", "icloud"}
    for original in originals:
        for field, value in original.items():
            if field in excluded or value in (None, "", []):
                continue
            if field in ("tags", "people"):
                values = value if isinstance(value, list) else [v.strip() for v in str(value).split(",") if v.strip()]
                data[field] = list(dict.fromkeys([*data.get(field, []), *values]))
            elif field in text_values and isinstance(value, str):
                if value not in text_values[field]:
                    text_values[field].append(value)
            elif field not in data:
                data[field] = value
    data.update({field: "\n\n".join(values) for field, values in text_values.items() if values})
    data.update(id=photo_id.photo_id(digest), file=name, type="image", source="panorama",
                metadata_version=1, import_info=[],
                date_taken=items[0].date.isoformat(timespec="seconds"), date_source=items[0].date_source,
                panorama_from=[{"root": item.root, "file": item.rel, "metadata": original}
                               for item, original in zip(items, originals)])
    if items[0].date.utcoffset() is not None:
        data["date_timezone_source"] = originals[0].get("date_timezone_source") or items[0].date_source
    data.setdefault("title", "Panorama")
    return data


def verify_capture(path, data):
    expected = media_metadata.parse_capture_datetime(data.get("date_taken"))
    with media_metadata.image_warnings(path, "verifying panorama capture metadata"), Image.open(path) as image:
        exif = image.getexif()
        actual = media_metadata.exif_capture(exif)
        if (expected is None or actual is None
                or actual.isoformat(timespec="seconds") != expected.isoformat(timespec="seconds")
                or exif.get(0x0132) != expected.strftime("%Y:%m:%d %H:%M:%S")):
            raise PanoramaError("The panorama's JPEG capture date or timezone does not match its metadata; "
                                "no panorama was saved.")


def publish(source, destination, created):
    """Exclusive creation never overwrites an existing photo or sidecar, including on another filesystem."""
    try:
        with open(source, "rb") as src, open(destination, "xb") as dst:
            created.append(destination)
            shutil.copyfileobj(src, dst)
    except FileExistsError as e:
        raise PanoramaError("%s already exists; it was not overwritten." % os.path.basename(destination)) from e
