# Install MediaMongoose

[User guide](README.md) | [Developer guide](DEVELOPER.md)

## Standalone app

The app package includes Python and its libraries. You do not need Git, pip or Node.js.
FFmpeg and Hugin are separate programs; see [Dependencies](#dependencies).
Use the launcher's **Info → User guide** or **Info → Installation** to open bundled, readable HTML
guides in your browser, including when offline. The Developer guide is linked from those pages.
External links require internet access. Source launches open the documentation on GitHub instead.

Supported package targets are **Windows x64** and **macOS Apple Silicon (arm64)**. There is no Intel
Mac package. Windows native/frozen checks have passed; the macOS packaging workflow still needs
native validation. Minimum supported OS versions require release qualification.

There is no public release yet. When published, ZIP previews will appear under
[GitHub Releases](https://github.com/skottmckay/MediaMongoose/releases). Choose `windows-x64` for
Windows or `macos-arm64` for Apple Silicon; do not download GitHub's automatic source-code ZIP
as an app. Each release app ZIP has an adjacent `.zip.sha256` checksum and dependency inventory.
On Windows, compare `Get-FileHash -Algorithm SHA256 <ZIP>` with that checksum; on macOS, run
`shasum -a 256 -c <ZIP>.sha256` from the directory containing both files.
Smoke reports are CI diagnostics, not app-download contents or release assets.

Current packages are **unsigned development previews**. Do not bypass
SmartScreen, Gatekeeper or other untrusted-software warnings. Public releases require code signing
and, on macOS, notarization.

### Windows

1. Extract the entire ZIP into a permanent local directory, then open its `MediaMongoose` folder.
2. Keep `MediaMongoose.exe` and its `_internal` directory together inside that folder.
3. Double-click `MediaMongoose.exe`.
4. Select **Start library** for Standard, or **Choose folder...** for Preview.

Do not copy just the executable elsewhere; this is a directory bundle, not a single-file app.
Ordinary use does not require administrator rights.

The Windows **Actions artifact** download extracts directly to the `MediaMongoose` app folder,
with a dependency inventory and a `.files.sha256` manifest alongside it. There is no inner app ZIP.
The manifest lists hashes of the extracted app files and inventory; it is not a checksum of GitHub's
outer artifact ZIP. The `.zip.sha256` supplied separately with a **Release** download instead verifies
that release's app ZIP.

### macOS Apple Silicon

Extract the native arm64 app ZIP using Finder's Archive Utility. Keep the complete
`MediaMongoose.app` bundle and open it in Finder. Do not launch a Windows executable or assume an
old Intel bundle provides Apple Silicon support.

The developer build workflow produces an unsigned ZIP; this is not yet a signed/notarized public
Mac distribution. See [native release gates](DEVELOPER.md#building-standalone-packages).
The macOS Actions artifact retains the native app ZIP inside GitHub's download wrapper, because
uploading the app directory directly would lose executable permissions and bundle symlinks.

## Dependencies

### FFmpeg: video support

Install **both `ffmpeg` and `ffprobe`**. Photos still work without them, but video probing, thumbnails,
conversion and playback need these tools. Installing Python requirements does not install FFmpeg.

Windows, using WinGet:

```powershell
winget install --id Gyan.FFmpeg -e
```

Or use a suitable [FFmpeg build](https://ffmpeg.org/download.html) and add its `bin` directory to PATH.

macOS, with [Homebrew](https://brew.sh/):

```sh
brew install ffmpeg
```

Verify in a new terminal:

```text
ffmpeg -version
ffprobe -version
```

Use a build with display-rotation support and H.264 (`libx264`), HEVC (`libx265`) and AAC encoders.
After installing, **restart MediaMongoose**. The launcher reports tool availability. Discovery checks
PATH plus WinGet/standard FFmpeg directories on Windows and Homebrew locations on macOS, since desktop
launches may not inherit a shell's PATH.

### Hugin: optional panorama creation

Browsing, deletion, editing and Import work without Hugin. Only panorama creation needs it.
Use [the Hugin project](https://hugin.sourceforge.io/) or the community route below; do not assume an
unrelated download site provides an official native Mac build.

Windows:

```powershell
winget install --id Hugin.Hugin -e
```

MediaMongoose checks PATH and the standard `Hugin\bin` directories under Program Files.

#### macOS Apple Silicon

With Homebrew and Xcode Command Line Tools installed, a short **third-party source-build** route is
the [danwald/hugin tap](https://github.com/danwald/homebrew-hugin):

```sh
brew tap danwald/hugin
brew install danwald/hugin/hugin-src-2025
```

Then restart MediaMongoose and check the launcher reports **Panoramas available**.
MediaMongoose finds the command-line tools inside the tap's Hugin app bundles; `hugin-link` is
optional if you also want the Hugin GUI available in Spotlight.

This is a community recipe, not an official Hugin arm64 installer or a guaranteed one-command
install for every macOS/Homebrew version. If the build fails, use the tap's current troubleshooting
rather than copying old local build patches. You can keep using MediaMongoose without panoramas.
The [official download page](https://hugin.sourceforge.io/download/) and tap documentation are the
sources for current availability; a fresh Mac installation has not been validated by this Windows build.

All eight command-line tools are required: `pto_gen`, `cpfind`, `cpclean`, `checkpto`,
`autooptimiser`, `pano_modify`, `nona` and `enblend`.

## Run from source

Use Python **3.10 or newer with Tcl/Tk** and a current browser. Packaging has separate pinned
requirements and needs CPython 3.13/3.14; see [Building packages](DEVELOPER.md#building-standalone-packages).
Keep the full checkout: runtime helpers are imported from `iphoto` and the repository root.

Use a virtual environment on a local, non-synced path. No frontend install/build is needed;
Node.js is only required for frontend tests. The regular source requirements are unpinned; reproducible
app packaging uses the separate build requirements.

### Windows source checkout

From PowerShell:

```powershell
git clone https://github.com/skottmckay/MediaMongoose.git
Set-Location .\MediaMongoose
python -m venv .venv
& ".\.venv\Scripts\python.exe" -m pip install -r requirements.txt
& ".\.venv\Scripts\python.exe" launcher.py
```

Use the same venv interpreter for later commands, including pip. Activation is optional.

### macOS source checkout

```sh
git clone https://github.com/skottmckay/MediaMongoose.git
cd MediaMongoose
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/python launcher.py
```

The macOS dependency marker includes Cocoa Foundation bindings for cloud-locality and native Trash
handling. Apple Photos export is a separate developer utility, not an app prerequisite.

### Terminal entry

The following examples use the Windows venv; on macOS substitute `./.venv/bin/python` and native paths.

```powershell
# Standard mode; first run opens browser setup.
& ".\.venv\Scripts\python.exe" server.py

# Preview an arbitrary existing folder.
& ".\.venv\Scripts\python.exe" server.py --folder "C:\Photos\Test copy"

# Optional noninteractive initialization of an existing empty root.
& ".\.venv\Scripts\python.exe" server.py --default-directory "C:\Photos\Library"
```

Terminal servers stay running until Ctrl+C. `--port 0` selects a free port; `--no-browser` suppresses
browser opening. Normal default port is 8765; terminal Preview starts at 8766 and can reuse a matching
folder viewer or try later ports. The desktop launcher owns its servers and uses a free Preview port.

## First-run library setup

1. Select **Start library** in the launcher.
2. Type or paste the full path to an empty folder or an existing MediaMongoose library, or select
   **Browse...** to use the native folder picker. Use Finder or File Explorer to create a folder first.
3. Select **OK**. MediaMongoose validates the folder before saving settings and opening
   the library in your browser.

If running the server from a terminal without the launcher, enter the full path to an existing
folder in browser setup and select **Use this library**. Validation is automatic.

An empty root receives `Media` and `Collections` children. Existing libraries must already have the
managed year/month organization, timestamp-and-ID filenames and matching metadata. Unstructured
folders belong in Preview, or should be copied in with Import after initializing an empty library.

Cancel leaves settings/media unchanged. Confirmation revalidates the folder; initialization may
finish even if the browser closes after confirmation. A config created by another launch is not
overwritten. Existing malformed settings or missing library folders open recovery, not first-run reset.
Validation never downloads original photos/videos. Online-only photo/video metadata is checked by
its managed filename and folder instead of being downloaded on macOS; Windows may read small online-only
metadata files, as the viewer does. Collection files are always read.

## Settings and data locations

| Data | Location |
| --- | --- |
| Windows configuration | `%LOCALAPPDATA%\MediaMongoose\config.json` |
| macOS configuration | `~/Library/Application Support/MediaMongoose/config.json` |
| Media and curated collections | `<root>\Media` and `<root>\Collections` |
| Index, thumbnails and playback cache | Beside the config |
| Import jobs/recovery data | `<config directory>\imports` |
| Launcher diagnostics | `<config directory>\logs` |

`--config PATH` selects another configuration/cache location, not the library root. Keep it outside
the library in writable, non-synced storage. The desktop single-instance rule still applies with this
option; close the existing launcher before testing a different configuration.

Interactive setup is recommended. For manual settings, use [the Windows example](config.example.json)
or [macOS example](config.example.macos.json) as a template, never overwrite an existing config.
The root's `Media`/`Collections` folders must already exist; writing JSON alone does not initialize them.

```json
{
  "root": "C:\\Photos\\Library",
  "temp_dir": "C:\\MediaMongoose\\Temp",
  "conversion_cache_max_mb": 1024,
  "port": 8765
}
```

- `root`: one absolute library directory, not an array of media folders. `Media` and `Collections`
  use those exact names on case-sensitive volumes. `roots` and `collections_dir` are obsolete settings.
- `temp_dir`: optional absolute panorama scratch directory; defaults to the OS temp folder. Keep it
  writable, non-synced and outside the library, with enough space. Invalid locations produce errors.
- `conversion_cache_max_mb`: positive integer in MiB, default 1024. Limits full-size display/playback
  copies, not originals, metadata, thumbnails, collections or import recovery data.
- `port`: Standard's port, default 8765. An occupied port is reported; unrelated processes are not stopped.

JSON paths are literal and native: use escaped Windows backslashes or macOS paths. `~`, `$HOME` and
`%USERPROFILE%` are not expanded in JSON. Restart after config edits; Rescan does not reload settings.

## Upgrade or remove the app

Stop both viewers and quit the launcher before replacing the entire extracted directory/app bundle.
Keep `_internal` with the matching Windows executable; do not mix versions.

Media, metadata, collections, configuration and unfinished import recovery data are outside the app
bundle and must be preserved/backed up. Removing the application is not permission to delete those
directories. Caches are separate from user data; see [developer storage details](DEVELOPER.md#storage-and-caches).
