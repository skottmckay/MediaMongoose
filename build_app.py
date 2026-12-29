"""Build unsigned native preview packages; never install dependencies or download tools.

Use a dedicated Python 3.13 or 3.14 environment with requirements-build.txt installed.
Windows x64 and macOS arm64 must each be built on their native platform.
Dependency pins are reproducible inputs, not a claim of byte-identical binaries.
"""
import argparse
import ast
import hashlib
import html
import importlib.metadata
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import zipfile
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent
NAME = "MediaMongoose"
STATIC_EXTENSIONS = {".html", ".css", ".js", ".svg", ".png", ".jpg", ".ico", ".woff", ".woff2"}
DOCUMENTATION = {"README.md": "User guide", "INSTALL.md": "Installation", "DEVELOPER.md": "Developer guide"}


def native_target():
    machine = platform.machine().lower()
    if struct.calcsize("P") != 8:
        raise ValueError("A native 64-bit Python interpreter is required.")
    if sys.platform == "win32" and machine in {"amd64", "x86_64"}:
        # An emulated AMD64 interpreter on Windows ARM is not a native x64 build.
        native_machine = os.environ.get("PROCESSOR_ARCHITEW6432", machine).lower()
        if native_machine in {"amd64", "x86_64"}:
            return "windows-x64"
    if sys.platform == "darwin" and machine == "arm64":
        return "macos-arm64"
    raise ValueError("Build on native Windows AMD64 or macOS arm64; cross-building is unsupported.")


def launcher_version(tag=None):
    tree = ast.parse((ROOT / "launcher.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if (isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == "VERSION"
                        for target in node.targets)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            version = node.value.value
            if re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?", version):
                if tag is not None and tag != "v" + version:
                    raise ValueError(f"Release tag {tag!r} must match launcher version v{version}.")
                return version
    raise ValueError("launcher.py must expose a literal VERSION such as '0.1.0'.")


def check_dependencies():
    """Verify the committed dependency pins before freezing."""
    from packaging.requirements import Requirement

    requirements = [ROOT / "requirements-build.txt", ROOT / "constraints-build.txt"]
    for path in requirements:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith(("#", "-")):
                continue
            requirement = Requirement(line)
            if requirement.marker and not requirement.marker.evaluate():
                continue
            installed = importlib.metadata.version(requirement.name)
            if not requirement.specifier.contains(installed):
                raise ValueError(f"{requirement.name}=={installed} does not match {requirement}. "
                                 "Use a dedicated environment with requirements-build.txt.")
    # Importing Tk verifies the build interpreter supplies its Tcl/Tk extension without opening a GUI.
    import tkinter  # noqa: F401


def dependency_notices(destination, version, target):
    """Record selected public metadata, never pip URLs, environment variables or machine paths."""
    destination.mkdir(parents=True)
    packages = []
    distributions = sorted(importlib.metadata.distributions(),
                           key=lambda distribution: distribution.metadata["Name"].lower())
    for distribution in distributions:
        metadata = distribution.metadata
        name = metadata["Name"]
        slug = re.sub(r"[^A-Za-z0-9._-]", "-", name)
        licenses = []
        for file in sorted(distribution.files or (), key=str):
            if not re.match(r"^(licen[cs]e|copying|notice)(?:[._-]|$)", file.name, re.IGNORECASE):
                continue
            source = Path(distribution.locate_file(file))
            if not source.is_file():
                continue
            relative = Path("licenses") / slug / f"{len(licenses):03d}-{file.name}"
            output = destination / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, output)
            licenses.append(relative.as_posix())
        packages.append({
            "name": name,
            "version": distribution.version,
            "license_expression": metadata.get("License-Expression", ""),
            "license": metadata.get("License", ""),
            "license_files": licenses,
        })
    python_license = next((base / name
                           for base in (Path(sys.base_prefix), Path(sysconfig.get_path("stdlib")))
                           for name in ("LICENSE.txt", "LICENSE")
                           if (base / name).is_file()), None)
    if python_license is None:
        raise ValueError("The build Python's LICENSE file was not found.")
    shutil.copyfile(python_license, destination / "PYTHON-LICENSE.txt")
    inventory = {
        "application": NAME,
        "version": version,
        "target": target,
        "python": platform.python_version(),
        "scope": "Installed build environment; not every listed package is bundled. "
                 "Native-library notices supplied by wheels are retained with their packages.",
        "signing": "Unsigned preview; macOS uses only PyInstaller's required ad-hoc signature. "
                   "No developer signing or notarization.",
        "external_programs": ["FFmpeg (ffmpeg and ffprobe)", "Hugin"],
        "packages": packages,
    }
    inventory_path = destination / "dependencies.json"
    inventory_path.write_text(json.dumps(inventory, indent=2, ensure_ascii=False) + "\n",
                              encoding="utf-8")
    return inventory_path


def tkinter_resources(work):
    """New Windows Python builds distribute Tcl/Tk scripts as ZIPs rather than directories."""
    import tkinter
    library = tkinter.Tcl().eval("info library")
    if sys.platform != "win32" or not library.startswith("//zipfs:"):
        return []
    resources = []
    for package, marker, destination in (("tcl", "init.tcl", "_tcl_data"), ("tk", "tk.tcl", "_tk_data")):
        candidates = sorted(Path(sys.base_prefix, "tcl").glob("lib%s*.zip" % package))
        if len(candidates) != 1:
            raise ValueError("Expected one native %s script archive; found %d" % (package, len(candidates)))
        output = work / destination
        prefix = package + "_library/"
        with zipfile.ZipFile(candidates[0]) as archive:
            if prefix + marker not in archive.namelist():
                raise ValueError("Native %s archive is missing %s" % (package, marker))
            for entry in archive.infolist():
                if entry.is_dir() or not entry.filename.startswith(prefix):
                    continue
                relative = Path(entry.filename[len(prefix):])
                if relative.is_absolute() or ".." in relative.parts:
                    raise ValueError("Invalid native Tcl/Tk archive path.")
                target = output / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(entry))
        resources.append((str(output), destination))
    return resources


def render_documentation(destination, version):
    import markdown
    from markdown.treeprocessors import Treeprocessor

    class DocumentationLinks(Treeprocessor):
        def run(self, root):
            for link in root.iter("a"):
                href = link.get("href", "")
                parts = urlsplit(href)
                if parts.scheme or parts.netloc or not parts.path:
                    continue
                if parts.path.removeprefix("./") in DOCUMENTATION:
                    link.set("href", urlunsplit(("", "", Path(parts.path).stem + ".html",
                                                parts.query, parts.fragment)))
                else:
                    link.set("href", urljoin(f"https://github.com/skottmckay/MediaMongoose/blob/v{version}/", href))

    destination.mkdir(parents=True)
    for filename, title in DOCUMENTATION.items():
        renderer = markdown.Markdown(extensions=["tables", "fenced_code", "toc"])
        renderer.treeprocessors.register(DocumentationLinks(renderer), "documentation_links", 15)
        body = renderer.convert((ROOT / filename).read_text(encoding="utf-8"))
        page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MediaMongoose {html.escape(version)} - {title}</title>
<style>
body {{ font: 16px/1.6 system-ui, sans-serif; max-width: 960px; margin: 32px auto; padding: 0 20px; color: #172b36; }}
a {{ color: #075563; }} nav a {{ margin-right: 16px; }}
table {{ border-collapse: collapse; display: block; overflow-x: auto; }}
th, td {{ border: 1px solid #cbd5da; padding: 6px 10px; text-align: left; }}
pre {{ background: #f1f5f6; padding: 12px; overflow-x: auto; }}
code {{ font-family: ui-monospace, monospace; }} h1, h2, h3 {{ line-height: 1.25; }}
</style>
</head>
<body>
<nav aria-label="Documentation"><a href="README.html">User guide</a><a href="INSTALL.html">Installation</a><a href="DEVELOPER.html">Developer guide</a></nav>
<p>MediaMongoose {html.escape(version)}. Bundled guides work offline; external links require internet access.</p>
<main>{body}</main>
</body>
</html>
"""
        (destination / (Path(filename).stem + ".html")).write_text(page, encoding="utf-8")


ICON_CROP = (415, 95, 795, 475)  # Mongoose head in logo.png; the full logo is illegible small.
ICON_BACKGROUND = (237, 247, 246, 255)


def write_app_icon(work, target):
    from PIL import Image, ImageDraw

    # Apple's icon grid: an 824px rounded square centred on a transparent 1024px canvas.
    size, body = 1024, 824
    with Image.open(ROOT / "logo.png") as logo:
        art = logo.convert("RGBA").crop(ICON_CROP).resize((body, body), Image.Resampling.LANCZOS)
    plate = Image.new("RGBA", (body, body), ICON_BACKGROUND)
    plate.alpha_composite(art)
    mask = Image.new("L", (body, body), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, body - 1, body - 1), radius=185, fill=255)
    plate.putalpha(mask)
    icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    icon.alpha_composite(plate, ((size - body) // 2,) * 2)
    if target == "macos-arm64":
        path = Path(work) / f"{NAME}.icns"
        icon.save(path, format="ICNS")
    else:
        path = Path(work) / f"{NAME}.ico"
        icon.save(path, format="ICO", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    return path


def spec_text(notices, version, target, tk_resources=(), icon=None):
    # Only imported Python modules are frozen. iphoto is an import search path, not a data tree.
    return f'''# Generated by build_app.py; edit the builder, not this file.
from importlib.metadata import distribution
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

root = Path({str(ROOT)!r})
datas = [(str(root / "LICENSE"), "."),
         (str(root / "logo.png"), "."),
         (str(root / "photos_sidecar.mako"), "."),
         ({str(Path(notices).parent / "docs")!r}, "docs"),
         ({str(notices)!r}, "third_party")]
datas += {list(tk_resources)!r}
static = root / "static"
extensions = {sorted(STATIC_EXTENSIONS)!r}
for file in sorted(static.rglob("*")):
    if file.is_file() and file.suffix.lower() in extensions:
        if file.is_symlink() or not file.resolve().is_relative_to(static.resolve()):
            raise ValueError("Static assets must be local files: " + str(file))
        datas.append((str(file), str(Path("static") / file.parent.relative_to(static))))

binaries = []
hiddenimports = ["photo_id", "video_convert", "_pillow_heif",
                 "tkinter", "tkinter.filedialog", "tkinter.messagebox",
                 "reverse_geocode", "scipy.spatial._ckdtree"]
def not_tests(name):
    return not any(part in {{"tests", "test"}} or part.startswith("test_")
                   for part in name.split("."))

for package in ("PIL", "pillow_heif", "send2trash"):
    hiddenimports += collect_submodules(package, filter=not_tests)
    datas += collect_data_files(package, include_py_files=False,
                                excludes=["**/tests/**", "**/test_*"])
datas += collect_data_files("reverse_geocode", includes=["*.csv", "*.gz"])
hiddenimports += collect_submodules("scipy._external.array_api_compat.numpy", filter=not_tests)

# Wheels may put HEIF DLLs beside _pillow_heif at site-packages root, not in its package.
# Preserve wheel-relative library locations, including .libs directories on macOS.
for package in ("Pillow", "pillow-heif"):
    installed = distribution(package)
    for file in installed.files or ():
        relative = Path(str(file))
        if relative.is_absolute() or ".." in relative.parts:
            continue
        if relative.suffix.lower() in {{".dll", ".dylib", ".so"}} or ".so." in relative.name:
            binaries.append((str(installed.locate_file(file)), str(relative.parent)))

if {target!r} == "macos-arm64":
    for package in ("objc", "Foundation", "AppKit"):
        hiddenimports += collect_submodules(package, filter=not_tests)
        datas += collect_data_files(package, include_py_files=False)

a = Analysis([str(root / "launcher.py")],
             pathex=[str(root), str(root / "iphoto")],
             binaries=binaries, datas=datas, hiddenimports=hiddenimports,
             hookspath=[], hooksconfig={{}}, runtime_hooks=[],
             excludes=["pytest", "IPython", "matplotlib", "pandas"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name={NAME!r},
          debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
          console=False, disable_windowed_traceback=False,
          target_arch={"'arm64'" if target == "macos-arm64" else "None"},
          codesign_identity=None, entitlements_file=None,
          icon={str(icon) if icon and target != "macos-arm64" else None!r})
collection = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name={NAME!r})
if {target!r} == "macos-arm64":
    app = BUNDLE(collection, name={NAME + ".app"!r}, icon={str(icon) if icon else None!r},
                 bundle_identifier="org.mediamongoose.MediaMongoose",
                 info_plist={{"CFBundleShortVersionString": {version!r},
                             "CFBundleVersion": {version!r},
                             "NSHighResolutionCapable": True}})
'''


def archive_app(application, archive, target):
    if target == "macos-arm64":
        # zipfile/shutil follow symlinks and do not preserve a signed .app's resource structure.
        subprocess.run(["/usr/bin/ditto", "-c", "-k", "--sequesterRsrc", "--keepParent",
                        str(application), str(archive)], check=True)
    else:
        with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as output:
            for file in sorted(application.rglob("*")):
                if file.is_file():
                    output.write(file, file.relative_to(application.parent).as_posix())
    with archive.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    checksum = archive.with_suffix(archive.suffix + ".sha256")
    checksum.write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    return checksum


def verify_package(archive, inventory, work, target, version):
    """Check and smoke-test the actual ZIP without accessing the default library/config."""
    with archive.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    expected = f"{digest}  {archive.name}\n"
    if archive.with_suffix(".zip.sha256").read_text(encoding="ascii") != expected:
        raise ValueError("ZIP checksum does not match the archive.")
    unpacked = work / "zip-check"
    unpacked.mkdir()
    if target == "macos-arm64":
        subprocess.run(["/usr/bin/ditto", "-x", "-k", str(archive), str(unpacked)], check=True)
        app = unpacked / (NAME + ".app")
        resources = app / "Contents" / "Resources"
        executable = app / "Contents" / "MacOS" / NAME
    else:
        with zipfile.ZipFile(archive) as source:
            source.extractall(unpacked)
        app = unpacked / NAME
        resources = app / "_internal"
        executable = app / (NAME + ".exe")
    if not executable.is_file():
        raise ValueError(f"Extracted ZIP is missing its executable: {executable}")
    files = [(ROOT / name, resources / name) for name in ("LICENSE", "logo.png", "photos_sidecar.mako")]
    files += [(path, resources / path.relative_to(ROOT))
              for path in sorted((ROOT / "static").rglob("*"))
              if path.is_file() and path.suffix.lower() in STATIC_EXTENSIONS]
    files.append((inventory, resources / "third_party" / "dependencies.json"))
    files += [(work / "docs" / (Path(name).stem + ".html"),
               resources / "docs" / (Path(name).stem + ".html")) for name in DOCUMENTATION]
    for source, packaged in files:
        if source.read_bytes() != packaged.read_bytes():
            raise ValueError(f"Extracted ZIP contains a stale or incorrect asset: {packaged}")
    report = work / "smoke-report.json"
    subprocess.run([str(executable), "--smoke-test", str(report)], check=True, timeout=120)
    data = json.loads(report.read_text(encoding="utf-8"))
    platform_name = "darwin" if target == "macos-arm64" else "win32"
    if (data.get("success") is not True or data.get("frozen") is not True
            or data.get("version") != version or data.get("platform") != platform_name):
        raise ValueError(f"Extracted ZIP smoke report failed: {data}")
    data.update(archive=archive.name, sha256=digest, target=target)
    verified = work / (archive.stem + ".smoke-report.json")
    with verified.open("x", encoding="utf-8") as output:
        json.dump(data, output, indent=2)
        output.write("\n")
    if target == "windows-x64":
        shutil.copyfile(inventory, unpacked / inventory.name)
        payload = sorted(path for path in unpacked.rglob("*") if path.is_file())
        manifest = unpacked / (archive.stem + ".files.sha256")
        with manifest.open("x", encoding="utf-8", newline="\n") as output:
            for path in payload:
                with path.open("rb") as source:
                    file_digest = hashlib.file_digest(source, "sha256").hexdigest()
                output.write(f"{file_digest}  {path.relative_to(unpacked).as_posix()}\n")
    return verified


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true",
                        help="Verify the ZIP checksum and current assets, then smoke-test the extracted app.")
    parser.add_argument("--dist-dir", type=Path,
                        help="Output path for the app, ZIP, checksum and dependency inventory "
                             "(default: package/<native-target> in the checkout, replaced by "
                             "each successful build).")
    parser.add_argument("--work-dir", type=Path,
                        help="Empty work path (default: build/<native-target> in the checkout, "
                             "cleared at the start of each build).")
    args = parser.parse_args(argv)
    try:
        target = native_target()
        if sys.version_info[:2] not in {(3, 13), (3, 14)}:
            raise ValueError("Packaging requires Python 3.13 or 3.14; "
                             "source execution supports other versions.")
        version = launcher_version()
        check_dependencies()
        # Only the default checkout-local trees are builder-owned and replaced on each build.
        replace_dist = args.dist_dir is None
        replace_work = args.work_dir is None
        dist = (args.dist_dir if args.dist_dir is not None else ROOT / "package" / target).resolve()
        work = (args.work_dir if args.work_dir is not None else ROOT / "build" / target).resolve()
        if any(path == ROOT or ROOT.is_relative_to(path) for path in (dist, work)):
            raise ValueError("Build paths cannot be the checkout root or its ancestors.")
        if dist.is_relative_to(work) or work.is_relative_to(dist):
            raise ValueError("--dist-dir and --work-dir must be separate, non-nested directories.")
        for path, replace in ((work, replace_work), (dist, replace_dist)):
            if replace and (path.is_symlink() or path.exists() and not path.is_dir()):
                raise ValueError(f"Default build path is not a directory: {path}")
        if replace_work and work.exists():
            shutil.rmtree(work)
        if work.exists() and (not work.is_dir() or any(work.iterdir())):
            raise ValueError("--work-dir must be empty; choose a fresh directory.")
        stem = f"{NAME}-{version}-{target}-unsigned"
        application = dist / (NAME + ".app" if target == "macos-arm64" else NAME)
        archive = dist / (stem + ".zip")
        inventory = dist / (stem + ".dependencies.json")
        outputs = (application, archive, archive.with_suffix(".zip.sha256"), inventory)
        if not replace_dist and any(path.exists() for path in outputs):
            raise ValueError("An output already exists; choose a fresh --dist-dir.")
        work.mkdir(parents=True, exist_ok=True)
        dist.mkdir(parents=True, exist_ok=True)
        notices = work / "third_party"
        source_inventory = dependency_notices(notices, version, target)
        render_documentation(work / "docs", version)
        spec = work / f"{NAME}.spec"
        spec.write_text(spec_text(notices, version, target, tkinter_resources(work),
                                  write_app_icon(work, target)), encoding="utf-8")
        staging = work / "staging"
        subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm",
                        "--distpath", str(staging), "--workpath", str(work / "pyinstaller"),
                        str(spec)], cwd=ROOT, check=True)
        staged_app = staging / application.name
        executable = (staged_app / "Contents" / "MacOS" / NAME if target == "macos-arm64"
                      else staged_app / f"{NAME}.exe")
        if not executable.is_file():
            raise ValueError(f"PyInstaller did not produce the expected executable: {executable}")
        if replace_dist:
            # Replace the previous package only after PyInstaller has succeeded.
            shutil.rmtree(dist)
            dist.mkdir(parents=True)
        shutil.move(staged_app, application)
        shutil.copyfile(source_inventory, inventory)
        checksum = archive_app(application, archive, target)
        if args.verify:
            verified = verify_package(archive, inventory, work, target, version)
    except (OSError, ValueError, ImportError, importlib.metadata.PackageNotFoundError,
            subprocess.CalledProcessError, subprocess.TimeoutExpired, zipfile.BadZipFile) as error:
        parser.exit(1, f"Packaging failed: {error}\n")
    print(f"Unsigned preview: {archive}\nSHA256: {checksum}\nDependencies: {inventory}")
    if args.verify:
        print(f"Verified extracted ZIP: {verified}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
