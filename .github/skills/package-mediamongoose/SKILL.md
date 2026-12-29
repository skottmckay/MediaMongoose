---
name: package-mediamongoose
description: Build or rebuild MediaMongoose standalone Windows x64 or macOS Apple Silicon app packages on a new machine, using pinned dependencies, isolated smoke checks, logo assets and native release gates.
---

# Package MediaMongoose

Use this procedure for requests such as "recreate the binaries", "build the Windows app",
"package the Mac app" or "create a standalone release". Run commands from the repository root.

## Read first

- [Agent instructions](../../../AGENTS.md): scratch/data safety and platform restrictions.
- [Installation](../../../INSTALL.md): app/dependency requirements and data locations.
- [Source installation](../../../DEVELOPER.md#run-from-source): checkout and Python environment setup.
- [Build documentation](../../../DEVELOPER.md#building-standalone-packages): developer commands and outputs.
- [Builder](../../../build_app.py), [build requirements](../../../requirements-build.txt) and
  [constraints](../../../constraints-build.txt): authoritative build logic and dependency versions.
- [Packaging workflow](../../workflows/package.yml): native CI jobs and frozen smoke checks.
- [Launcher](../../../launcher.py): version, startup splash, logo resource and smoke-report contract.

Do not recreate the PyInstaller command/spec by hand. The builder includes native resources and
third-party notices that a basic `pyinstaller launcher.py` invocation will miss.

## Preconditions and scope

1. Inspect the worktree and establish whether the user wants the current checkout or an identified
   revision. Preserve uncommitted changes. Do not silently build an older commit or commit/push changes.
2. Build each target **natively**:
   - Windows x64: 64-bit AMD64 Windows and a matching native Python.
   - macOS: Apple Silicon arm64 Python running natively, not an Intel/Rosetta interpreter.
   - No Mac Intel release, Windows ARM release or cross-compilation is supported.
3. Use standard CPython **3.13 or 3.14 with Tcl/Tk**, not free-threaded Python. Prefer the interpreter
   used by the packaging workflow. Check the current builder before assuming supported versions.
   If missing, report the prerequisite; obtain approval before installing system software.
4. Choose a writable, non-synced scratch parent, such as `D:\temp` on Windows;
   on a new machine agree on a suitable local path instead of assuming that drive exists.
   Use fresh paths for the venv, work and smoke report. Never build inside a real library.
5. Install only the committed build requirements into a new isolated venv. Do not use the global
   environment, automatically upgrade dependencies, remove constraints or install a frontend toolchain.
   If a pinned native wheel is unavailable, report the exact failure rather than guessing new pins.
6. FFmpeg/ffprobe and Hugin remain **external**. Do not bundle, download or install them for packaging.
   The frozen smoke test does not require either program.
7. The builder defaults to `build/<target>` for intermediates and `package/<target>` for final
   deliverables (`windows-x64` or `macos-arm64`). Git ignores both. These defaults are builder-owned:
   a build clears `build/<target>` and, after PyInstaller succeeds, replaces all of `package/<target>`,
   so only the latest package remains. Quit any app running from `package/<target>` first.
   Use `--work-dir` and `--dist-dir` only to preserve a previous build or when the checkout is synced;
   custom paths are never cleared, so the work directory must be new or empty.

## Windows example

Replace the example scratch parent with the agreed non-synced location. Python 3.14 may replace
3.13 when supported by the current builder; do not silently select some other installed Python.

```powershell
$ErrorActionPreference = 'Stop'
$scratch = 'C:\Builds'
$run = Join-Path $scratch ('mediamongoose-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $run | Out-Null
$env:TEMP = $run
$env:TMP = $run
$venv = Join-Path $run 'venv'
$dist = Join-Path $PWD 'package\windows-x64'
$work = Join-Path $PWD 'build\windows-x64'
py -3.13 -m venv $venv
if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed' }
$python = Join-Path $venv 'Scripts\python.exe'
& $python -c "import build_app, tkinter; assert build_app.native_target() == 'windows-x64'; print(tkinter.Tcl().eval('info patchlevel'))"
if ($LASTEXITCODE -ne 0) { throw 'Native Python/Tcl prerequisites failed' }
& $python -m pip install --only-binary=:all: -r requirements-build.txt
if ($LASTEXITCODE -ne 0) { throw 'Pinned dependency installation failed' }
& $python -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Dependency compatibility check failed' }
& $python .\build_app.py
if ($LASTEXITCODE -ne 0) { throw 'Packaging failed' }
```

Test the **frozen executable**, not the source launcher:

```powershell
$report = Join-Path $work 'smoke-report.json'
$exe = Join-Path $dist 'MediaMongoose\MediaMongoose.exe'
$process = Start-Process -FilePath $exe -ArgumentList @('--smoke-test', "`"$report`"") -PassThru
if (-not $process.WaitForExit(120000)) {
    Stop-Process -Id $process.Id
    throw 'Owned frozen smoke check timed out'
}
if (-not (Test-Path -LiteralPath $report)) { throw 'Frozen smoke report is missing' }
$result = Get-Content -LiteralPath $report -Raw | ConvertFrom-Json
if ($process.ExitCode -ne 0 -or $result.success -ne $true -or $result.frozen -ne $true) {
    throw "Frozen smoke check failed: $(Get-Content -LiteralPath $report -Raw)"
}
```

The windowed executable must be waited on explicitly. If a failed build hangs on a startup-error
dialog, stop only the smoke process that this check started, capture its available diagnostics,
and fix the build; do not treat a missing report as success.

## macOS Apple Silicon example

These are native macOS shell commands, not commands to run from a Windows checkout. Replace the
scratch parent with the agreed writable, non-synced path. No `sudo` is needed for an ordinary build.

```sh
set -e
scratch=/private/tmp
run=$(mktemp -d "$scratch/mediamongoose-build.XXXXXX")
export TMPDIR="$run"
python3.13 -m venv "$run/venv"
python="$run/venv/bin/python"
dist="$PWD/package/macos-arm64"
work="$PWD/build/macos-arm64"
"$python" -c 'import build_app, tkinter; assert build_app.native_target() == "macos-arm64"; print(tkinter.Tcl().eval("info patchlevel"))'
"$python" -m pip install --only-binary=:all: -r requirements-build.txt
"$python" -m pip check
"$python" build_app.py
report="$work/smoke-report.json"
"$dist/MediaMongoose.app/Contents/MacOS/MediaMongoose" --smoke-test "$report"
"$python" -c 'import json, sys; data = json.load(open(sys.argv[1], encoding="utf-8")); assert data.get("success") is True and data.get("frozen") is True, data' "$report"
```

Preserve the complete `.app` bundle, its symlinks, executable permissions and signatures. The builder
uses native `ditto` for the release ZIP; do not substitute a generic recursive ZIP/copy operation.

## Verify the deliverable

- For CI-equivalent verification, add `--verify` to `build_app.py`. It checks the checksum, extracts
  the ZIP with native bundle preservation, compares source assets and inventory, and smoke-tests the
  extracted app with a 120-second timeout. It writes the ordinary work smoke report plus an
  archive-bound `.smoke-report.json` in the work directory, not the distribution directory.
  Windows' `zip-check` tree also contains the inventory and a `.files.sha256` manifest for direct
  artifact upload; do not upload its canonical ZIP inside the Windows preview. macOS must retain
  its native ZIP to preserve permissions/symlinks. Upload smoke reports as separate diagnostics,
  never consumer app downloads or release assets. Do not reuse that existing smoke-report path
  for another run; choose a fresh report if doing an additional manual check.
- Read the actual smoke report and require both `success: true` and `frozen: true`. It checks
  native Tcl/Tk splash and setup dialog startup, isolated Standard/Preview startup and complete shutdown, the setup
  endpoint, single-instance activation, browser assets, logo rendering, HEIF thumbnails and offline
  reverse geocoding. It creates generated fixtures, never opens the default config/library, and
  cleans its fixture directories.
- Verify the ZIP digest against its adjacent `.zip.sha256` file. The checksum record contains the
  archive basename, so run a checksum-file utility from the distribution directory.
- Confirm the packaged `logo.png` matches the current [logo](../../../logo.png) and packaged static
  assets match the intended checkout. This prevents handing back a stale ZIP after UI changes.
- The pinned build-only Markdown dependency renders README, INSTALL and DEVELOPER to bundled HTML.
  Keep the builder's `docs` resource collection and extracted-ZIP byte checks. Info opens local HTML
  in frozen apps; guide-to-guide links work offline and repository links target the app-version tag.
- Confirm the ZIP includes the complete executable directory or `.app`, notices and dependency data,
  with no personal config, import jobs, media library, FFmpeg or Hugin executables.
- GUI verification is separate: with required approval, open the rebuilt app, inspect splash/artwork
  and controls, and quit without starting the user's library. Use an isolated `--config` if exercising
  servers. Stop only owned processes; never test real Trash/cloud-provider operations without approval.

## Known packaging pitfalls

- Windows CPython 3.14/Tk 9 can expose Tcl scripts through `//zipfs:` instead of ordinary directories.
  `build_app.py` extracts the native Tcl/Tk script archives into `_tcl_data` and `_tk_data`.
  A successful PyInstaller build alone does not establish a runnable native window.
- Offline reverse geocoding needs both its packaged CSV/gzip data and dynamically imported SciPy
  compatibility modules. Preserve the builder's collection logic and use the actual frozen geocoding
  smoke check; a successful source import is not enough.
- Runtime imports include bare `photo_id` and `video_convert` modules through `repo_modules.py`.
  The builder includes the `iphoto` search path so those shared helpers are collected.
- The splash and launcher use the root `logo.png`, not a downloaded image. The builder derives the
  `.icns`/`.ico` app icon from it; do not commit or hand-edit a separate icon file.
- Do not "fix" a frozen failure by patching installed site-packages or manually changing only the
  extracted release directory. Fix the committed build/runtime logic, test and rebuild a fresh artifact.

## CI and release limits

With approval to run GitHub Actions, **Package unsigned previews** can validate both targets on their
native runners. A manual branch run defaults to artifacts only. Matching `v<VERSION>` tag pushes,
or a manual run on that tag with `create_draft` enabled, create a draft prerelease only after source
tests and both extracted-ZIP checks pass. No draft is automatically published. See the developer
guide for the release procedure and required Actions permissions. Use the user's approved ref; local changes
must be committed/pushed before CI can build them. Do not push merely to make packaging possible.
Inspect both jobs' results and smoke reports before claiming both packages succeeded.
`python release.py patch|minor|major` tags/pushes the current version from a clean, up-to-date `main`,
then commits/pushes the chosen next development version. `main` aliases `major`. Creating the script
does not authorize running it: a release run pushes tags and triggers draft-release creation.

Current outputs are **unsigned development previews**, not signed public releases. macOS native
dependency pins and Finder behavior still need native validation; Developer ID signing/notarization,
Windows public signing and minimum OS release qualification are separate gates. Never bypass
SmartScreen/Gatekeeper warnings or claim macOS parity from a Windows-only run.

## Finish

Report the source revision/worktree scope, version, native target, executable/app and ZIP locations,
checksum, smoke result and any unverified gates. Keep the requested deliverable, checksum and dependency
inventory together, with smoke reports retained separately as build diagnostics; optionally register
the ZIP as an artifact.

Clean only the explicitly known venv/work directories and scratch logs created for this build after
all checks finish. Do not recursively delete the enclosing run directory if it contains the release.
Do not remove packages outside the default `package/<target>` tree or any application/config/library/recovery data.
