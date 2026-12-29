# Install MediaMongoose

[User guide](README.md) | [Developer setup](DEVELOPER.md#run-from-source)

## Install the app

MediaMongoose runs on **Windows x64** and **macOS Apple Silicon (arm64)**.
FFmpeg and Hugin are separate programs; see [Dependencies](#dependencies).

Download the app ZIP for your platform from
[GitHub Releases](https://github.com/skottmckay/MediaMongoose/releases). Choose `windows-x64` for
Windows or `macos-arm64` for Apple Silicon. Use the app ZIP, not the source-code archive.
Each release app ZIP has an adjacent `.zip.sha256` checksum and dependency inventory.
On Windows, compare `Get-FileHash -Algorithm SHA256 <ZIP>` with that checksum; on macOS, run
`shasum -a 256 -c <ZIP>.sha256` from the directory containing both files.

Use **Info → User guide** or **Info → Installation** in the launcher to open bundled HTML guides
in your browser, including when offline. Links to external websites require internet access.

### Windows

1. Extract the entire ZIP into a permanent local directory, then open its `MediaMongoose` folder.
2. Keep `MediaMongoose.exe` and its `_internal` directory together inside that folder.
3. Double-click `MediaMongoose.exe`.
4. Select **Start library** for Standard, or **Choose folder...** for Preview.

Do not copy just the executable elsewhere. Ordinary use does not require administrator rights.

Windows Actions artifact downloads also contain the app folder directly, alongside a dependency
inventory and `.files.sha256` manifest. That manifest checks extracted files; the `.zip.sha256`
beside a Release download checks the release ZIP.

### macOS Apple Silicon

1. Extract the app ZIP using Finder's Archive Utility.
2. Keep the complete `MediaMongoose.app` bundle and open it in Finder.
3. Select **Start library** for Standard, or **Choose folder...** for Preview.

A macOS Actions artifact download contains the app ZIP inside another ZIP. Extract both layers
using Archive Utility to preserve the app bundle's permissions and symlinks.

## Dependencies

### FFmpeg: video support

Install **both `ffmpeg` and `ffprobe`**. Photos work without them; video probing, thumbnails,
conversion and playback require them.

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
After installing, **restart MediaMongoose** and check the tool status under **Info**.
Discovery checks PATH plus WinGet/standard FFmpeg directories on Windows and Homebrew locations
on macOS.

### Hugin: optional panorama creation

Only panorama creation requires Hugin. Browsing, deletion, editing and Import work without it.
See [the Hugin project](https://hugin.sourceforge.io/).

Windows:

```powershell
winget install --id Hugin.Hugin -e
```

MediaMongoose checks PATH and the standard `Hugin\bin` directories under Program Files.

#### macOS Apple Silicon

With Homebrew and Xcode Command Line Tools installed, use the community
[danwald/hugin tap](https://github.com/danwald/homebrew-hugin) to build from source:

```sh
brew tap danwald/hugin
brew install danwald/hugin/hugin-src-2025
```

Restart MediaMongoose and check **Info** for **Panoramas available**.
MediaMongoose finds the command-line tools inside the tap's Hugin app bundles.
If the build fails, consult the tap's troubleshooting instructions.

All eight command-line tools are required: `pto_gen`, `cpfind`, `cpclean`, `checkpto`,
`autooptimiser`, `pano_modify`, `nona` and `enblend`.

### osxphotos: optional Apple Photos import

On macOS, [osxphotos](https://github.com/RhetTbull/osxphotos) (MIT licensed) lets **Import** export
an Apple Photos library with its metadata. It is a separate program, not part of the app. Install it
with [uv](https://docs.astral.sh/uv/):

```sh
brew install uv
uv tool install --python 3.13 osxphotos
```

MediaMongoose finds `osxphotos` on PATH, in `~/.local/bin` (uv's default) and in Homebrew folders;
set `OSXPHOTOS` to its full path otherwise. Restart MediaMongoose and check **Info** for
**Apple Photos import available**.

The first export asks macOS for access. Allow MediaMongoose under System Settings > Privacy & Security >
**Full Disk Access** (to read the library) and **Automation** > Photos (to download iCloud originals),
then restart it. Unsigned development builds may ask again after each rebuild.

## First-run library setup

1. Select **Start library** in the launcher.
2. Type or paste the full path to an empty folder or an existing MediaMongoose library, or select
   **Browse...** to use the native folder picker. Use Finder or File Explorer to create a folder first.
3. Select **OK**. MediaMongoose validates the folder before saving settings and opening
   the library in your browser.

An empty root receives `Media` and `Collections` children. Existing libraries must have the
managed year/month organization, timestamp-and-ID filenames and matching metadata. Unstructured
folders belong in Preview, or can be copied with Import after initializing an empty library.

Cancel leaves settings and media unchanged. Existing malformed settings or missing library folders
open recovery rather than resetting setup. Validation does not download original photos/videos.
On macOS, online-only media metadata is checked by its managed filename and folder; Windows may
read small online-only metadata files. Collection files are read on both platforms.

## Settings and data locations

| Data | Location |
| --- | --- |
| Windows configuration | `%LOCALAPPDATA%\MediaMongoose\config.json` |
| macOS configuration | `~/Library/Application Support/MediaMongoose/config.json` |
| Media and curated collections | `<root>\Media` and `<root>\Collections` |
| Index, thumbnails and playback cache | Beside the config |
| Import jobs/recovery data | `<config directory>\imports` |
| Launcher diagnostics | `<config directory>\logs` |

The launcher's **Info** shows configuration and diagnostics paths.
Use the launcher for library setup. See [Configuration](DEVELOPER.md#configuration) for manual
settings and command-line overrides. Restart after configuration edits; Rescan does not reload settings.

## Upgrade or remove the app

Stop both viewers and quit the launcher before replacing the entire extracted directory/app bundle.
Keep `_internal` with the matching Windows executable; do not mix versions.

Media, metadata, collections, configuration and unfinished import recovery data are outside the app
bundle. Preserve and back up those directories when replacing or removing the app.
