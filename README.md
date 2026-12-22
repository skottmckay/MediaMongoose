# MediaMongoose

A local browser-based viewer for photo and video folders. It hides the folder layout:
everything is one list sorted by date taken (then root name), and the full path is shown in the status bar.
Windows is the primary platform; macOS supports local files, native Trash/Undo and FFmpeg workflows, with the
provider and platform-specific limits in [macOS status](#macos-status-and-work-needed).
OneDrive, an Apple Photos account, normalized filenames and pre-existing sidecars are **not** required to browse.

## Setup

### First run on Windows

You need Git, Python 3.10 or newer, and a current browser. Keep the **whole repository**:
the viewer runs from the root and imports helpers from `iphoto` and `media_metadata.py`.
There is no npm install or frontend build step; Node.js is only needed to run frontend tests.

From PowerShell, clone the repository (or use an existing checkout):

```powershell
git clone https://github.com/skottmckay/MediaMongoose.git
Set-Location .\MediaMongoose
python --version
python -m pip install -r requirements.txt
python server.py --folder "C:\Photos\Test copy"
```

Replace the last path with an **existing folder**, preferably a small copy of some photos for the first run.
This opens a browser, normally at http://127.0.0.1:8766/. Keep the terminal running; Ctrl+C stops the viewer.
The first scan can take time. If the browser does not open, use the URL printed in the terminal.
All commands below assume the repository root as the working directory.

A virtual environment is recommended if you share Python with other projects. Create one with
`python -m venv <venv path>` and use its `Scripts\python.exe` instead of `python` in every command
(including pip); activation is optional. Python dependencies are currently unpinned, so this is a source
checkout setup, not a locked/reproducible application release.

**Folder mode is not read-only:** browsing does not reorganize originals, but editing metadata, rotating,
trimming, creating panoramas or deleting operates on the selected folder's real files.
Back up media, sidecars and collections before trying editing features. See [Configuration](#configuration)
for a persistent library with your own paths.

### First run on macOS

Use Python 3.10 or newer and keep the full repository checkout. From the repository root:

```sh
python3 -m venv /tmp/mediaview-venv
/tmp/mediaview-venv/bin/python -m pip install -r requirements.txt
/tmp/mediaview-venv/bin/python server.py --folder "/Users/you/Pictures/ViewerTest"
```

The example virtual environment is disposable; choose another local, non-synced location for long-term use.
The macOS dependency marker installs Cocoa Foundation bindings used for iCloud locality and native Trash recovery.
Folder paths may contain spaces or Unicode. The `~` character is not expanded in JSON configuration values.

### Optional external programs

The viewer needs the Python packages in [requirements.txt](requirements.txt) and, for videos, FFmpeg (`ffmpeg` and `ffprobe`).
FFmpeg is a separate program, not a Python package, so `pip` does not install it:

    winget install --id Gyan.FFmpeg -e

winget puts `ffmpeg.exe` and `ffprobe.exe` on your PATH (through `%LOCALAPPDATA%\Microsoft\WinGet\Links`), but only
terminals and VS Code windows opened afterwards see it. Open a new one and check both
`ffmpeg -version` and `ffprobe -version`. Without winget,
download a release build from https://www.gyan.dev/ffmpeg/builds/ and add its `bin` folder to PATH.

Without FFmpeg the viewer still starts, printing `ffmpeg/ffprobe not found`, and photos work, but videos cannot be opened and
downloaded videos have no thumbnails. A video without a sidecar is also dated from its name, folder or modified time
rather than its metadata, and keeps that date in the index cache until the file changes. Restart the viewer after
installing FFmpeg.

Panorama creation also needs [Hugin](https://hugin.sourceforge.io/), a separate, free/open-source program:

    winget install --id Hugin.Hugin -e

The viewer finds Hugin's command-line tools on PATH or in `C:\Program Files\Hugin\bin` (also the x86 location).
For another installation location, add its `bin` folder to PATH before starting the viewer. No photos are uploaded.
Photos and the rest of the viewer still work without Hugin; trying to create a panorama explains what is missing.
Panorama scratch uses the optional `temp_dir` setting below, defaulting to the operating system's temp folder.
Choose a writable, non-synced location with enough free space for the stitching inputs and output.

On macOS, install FFmpeg with `brew install ffmpeg`. The viewer checks the launching process's PATH first, then
`/opt/homebrew/bin` and `/usr/local/bin`, so an application launcher need not inherit the Homebrew shell PATH.
The FFmpeg build must provide `display_rotation`, `libx264`, `libx265` and AAC encoders.

On Apple Silicon, the official Hugin DMG is Intel-only. The
[danwald/hugin](https://github.com/danwald/homebrew-hugin) third-party tap is the closest starting point for an
ARM64 source build, and supplies all eight command-line tools plus a `hugin-link` helper:

```sh
brew tap danwald/hugin
brew trust --formula danwald/hugin/hugin-src-2025
brew install hugin-src-2025
hugin-link
```

**Current compatibility note:** Homebrew 7 rejected the tap's `depends_on :macos => :catalina` declaration, and
its subsequent 2025.0.1 build did not pass VIGRA paths to CMake. A local 2026.0.0 source build was validated after
removing the obsolete dependency declaration, passing VIGRA's include/library paths to both enblend and Hugin,
embedding `libvigraimpex` into the app bundles, and re-signing them. Do not assume the unmodified tap command above
works with a future Homebrew release; check the formula's current issues and build output first. Re-run `hugin-link`
after an upgrade. The build requires macOS 10.15 or newer and took about two minutes here.

Restart MediaView after installation. It discovers tools from PATH, linked/system Hugin app bundles and the
formula's Homebrew prefix, so `hugin-link` is optional for command-line panorama creation but useful for Spotlight
access to the Hugin GUI.

To create a persistent configuration for any existing media folder:

    python server.py --default-directory "C:\Photos\Library"   # first run only: creates the config
    python server.py                                           # opens http://127.0.0.1:8765/

FFmpeg also converts videos a browser cannot play (AVI, and HEVC where the browser lacks it) to a cached MP4. Online-only OneDrive
thumbnails use the Windows shell through `ctypes`, so no extra packages.

## Configuration

The settings (the roots, collections folder, scratch folder and port) are in
`%LOCALAPPDATA%\MediaViewer\config.json` on Windows, or
`~/Library/Application Support/MediaViewer/config.json` on macOS.
Pass `--config PATH` to use another one; the caches (`index_cache.json`, thumbnails, converted videos) live next to it,
outside the photo folders.

### Use your own folders (no OneDrive required)

Save a copy of [config.example.json](config.example.json) as
`%LOCALAPPDATA%\MediaViewer\config.json`, or another location such as `C:\MediaViewer\config.json`.
On macOS use [config.example.macos.json](config.example.macos.json) as a native-path example.
Create its parent directory if necessary. **Do not replace an existing config**; back it up and edit it instead.
Edit the paths before starting:

```json
{
  "roots": [
    {
      "name": "Photos",
      "path": "C:\\Photos\\Library"
    }
  ],
  "collections_dir": "C:\\Photos\\Collections",
  "temp_dir": "C:\\MediaViewer\\Temp",
  "conversion_cache_max_mb": 1024,
  "port": 8765
}
```

```powershell
python server.py --config "C:\MediaViewer\config.json"
```

- Each root is an existing photo/video directory, recursively indexed. Add more entries to `roots` for more
  folders. Names must be unique ignoring case; keep them stable and avoid duplicate or overlapping root paths.
  Ordinary names/layouts work; the global collection naming convention below is an import policy, not a
  startup requirement.
- Use absolute paths native to the machine. Windows JSON accepts `"C:\\Photos\\Library"` or
  `"C:/Photos/Library"`; macOS uses paths such as `"/Users/you/Pictures/Library"`. Python's `os.path`
  handles native separators; no global backslash-to-slash replacement is needed. A Windows drive path
  does not become a Mac path by changing separators: update all configured locations when moving machines.
  Paths are literal, so `~`, `%USERPROFILE%` and `$HOME` are not expanded.
  Relative media paths would depend on the process working directory.
- Keep `collections_dir` outside the media roots. It is created when a collection is first saved.
  It holds curated user data, not a disposable cache.
- The directory containing the config must be writable and also receives the caches; choose a local,
  non-synced app directory outside the media roots. Media folders must be writable for editing/sidecars.
  `app_dir` is not a JSON setting: it is derived from the config file's location.
- `temp_dir` is an optional absolute path for panorama scratch, created when stitching first needs it.
  Omit it to use the OS temp folder. Keep it outside media roots and synced storage; an unusable location
  is reported as an error rather than silently falling back elsewhere. New `--default-directory` configs include
  the OS temp path explicitly. Caches still live beside the config, and temporary files needed for atomic
  media/sidecar replacement stay beside their destinations; this setting does not relocate those files.
- Restart after changing the config. Rescan refreshes files and collections but does not reload root settings.
  Keep the config, media, sidecars and collections in backups; thumbnails and converted-video caches can be
  regenerated. Do not delete the whole app directory as cache cleanup.
- `conversion_cache_max_mb` is a positive integer in MiB, defaulting to `1024` (1 GiB), even in existing configs
  that omit it. It limits the combined full-size display JPEGs (`cache\heic`, including sidecar-rotated images)
  and playback MP4s (`cache\video`). Startup and new conversions evict the least recently used copies first;
  cache hits update their last-use times, which persist across restarts. Thumbnails, indexes, config, sidecars,
  originals and collections are unaffected. Folder mode uses the same default for each isolated folder cache.
  Active conversions/responses may temporarily exceed the budget. An oversized display image is removed after
  its response; an oversized video is retained for playback/range requests until another conversion needs space,
  shutdown or the next startup. Evicted copies regenerate when opened. Cleanup failures are reported in the terminal.

### First-run bootstrap (optional)

Instead of writing the JSON yourself, pass `--default-directory PATH` when the config file does not exist.
PATH is the **media root itself**, not a parent in which the viewer searches for a particular subfolder.
Any existing directory works, including local, external-drive and synced folders; OneDrive is not required.
It is indexed recursively, with its folder name used as the root's display label.
Collections default to `<config directory>\collections`, caches stay beside the config, and the port is 8765.
No media folders, filenames or sidecars are changed by creating the config. A missing path or file instead of
a directory is rejected without writing a config.

On macOS, for example:

    python3 server.py --default-directory "/Users/you/Pictures/Library"

`--config PATH` can select where the new config and its collections/caches will live. Keep that directory outside
the media root. Collections are created when first saved; they are user data, so back up them and the config.
Once the config exists, `--default-directory` is ignored; edit the config to change its roots or collections.
Existing installations keep their root names, paths, collections and scratch settings unchanged.
The old OneDrive-specific CLI option has been removed; update any launch commands to use the media directory
directly. The other scripts that read the config (`warm_thumbnails.py`, `import_saved.py`)
need it to exist already.

### Viewing an arbitrary folder

    python server.py --folder "D:\some\folder"

Ignores the config and shows only that folder and its subfolders (as a single root). It cannot be combined with
`--config` or `--default-directory`, uses the OS temp folder for panorama scratch, and starts at port 8766
(or `--port N`) so it can run
next to the normal viewer. If that port serves a
viewer started with the same `--folder`, it prints the existing viewer's URL, opens it in the browser and exits
without starting another process or resetting Undo. If another folder viewer or application occupies the port, it
tries successive ports until it finds a matching viewer or a free port. `--no-browser` suppresses opening a browser
in either case; `--port 0` explicitly requests an OS-assigned free port. Viewers started before this feature need
one restart before they can be recognised. Normal config-based viewers still fail if their port is occupied.

Nothing is shared with the libraries' caches: its index, thumbnails and converted videos go to
`%LOCALAPPDATA%\MediaViewer\folder_cache\<tag>`, which holds
nothing else, so `folder_cache` can be deleted whole at any time. Its own collections (your data, not a cache) are in
`%LOCALAPPDATA%\MediaViewer\folders\<tag>\collections`, never in the folder itself or in the main collections.
Pictures in a folder that is also inside a library get their own thumbnails the first time.

To delete the cache of one folder (it need not exist any more; its collections are kept):

    python server.py --folder "D:\some\folder" --clean-cache

This removes only that folder's `folder_cache\<tag>` (and the `index_folder_<tag>.json` that older versions left in
the app dir), prints how much it freed and exits without starting a viewer. It cannot touch the libraries' caches,
even if the folder is one of the configured roots. Thumbnails made by `--folder` runs before this change are in the
libraries' cache and are not attributable; they are regenerated on demand if deleted.

### First-run checks and troubleshooting

- Wait for scanning to finish, check the expected item count/dates, then open a photo and a representative
  video with sound. The UI's Rescan action picks up later filesystem changes.
- An empty/incomplete grid can mean a missing root, an unmounted drive or unsupported extensions.
  Indexed images are JPEG, PNG, GIF and HEIC; videos are MOV, MP4, M4V and AVI. RAW, WebP and arbitrary
  video formats are not indexed. Check root paths and scan status before attempting any cleanup.
- A missing-config error means you need to save a real config, use `--default-directory` with your media folder,
  or use `--folder`; the example file is not loaded automatically.
- For import errors, install requirements with the same Python interpreter used to start the viewer.
  For video/panorama errors, check the external tools in the same terminal, then restart.
- Image warnings printed in the terminal include the media's full path and operation (for example,
  generating a thumbnail), alongside Pillow's warning details. A metadata warning does not necessarily mean
  the image cannot be displayed. Unreadable image metadata is also reported with its path and error;
  scanning continues using the normal date fallbacks. Restart after updating to get these diagnostics.
- Browser connection resets, aborted connections and broken pipes are normal when requests are cancelled
  or tabs close. These disconnects are suppressed, including between keep-alive requests; other errors remain visible.
- A normal config-based viewer fails if its port is busy. Use `--port N` or stop only your own earlier
  process; never terminate an unknown listener. `--port 0 --no-browser` is useful for isolated checks.
- The server is a local application on loopback, not a hosted, multi-user photo service. Do not expose it
  through port forwarding as a way to share the library.

## Using it

| | |
|---|---|
| Grid / Photo / Collections | Enter opens the photo, Esc / Backspace / G goes back; **K** shows the Collections view |
| Navigation | arrows, Home/End, PageUp/PageDown; **J** opens the year → month → day picker |
| Select (grid) | click, Ctrl+click, Shift+click, click a day header, Ctrl+A, Space; Esc clears |
| Zoom (grid) | `+` / `-` or Ctrl/Command+wheel (S, M, L, XL) |
| Delete | **Delete** sends the selection (grid) or the current photo (Photo view) to Trash, with its `.json` |
| Undo | **Ctrl/Command+Z**, the **Undo** button (top right) or the toast's Undo action brings the latest deletion (or trim) back out of Trash; repeat for earlier ones (up to 50) |
| Rotate (Photo view) | **R** or the rotate button turns the photo or video 90° right and saves; four clicks is a full turn |
| Trim (Photo view) | **T** or the scissors button on a video asks for a start and end and keeps only that part (see below) |
| Panorama (grid) | Select two or more photos taken no more than 60 seconds apart between consecutive photos, then **Panorama** |
| Collections | **C** adds to a collection, "New collection" from the selection; pick one in the top-left list |
| Side panel | **I** toggles it; "All metadata" edits the sidecar `.json`. Place is always shown as a free-text field; it is only saved with a non-blank value, and clearing a saved place removes it. To add another field, pick a common name (or "Custom…") from the list under the fields and press Add; the name box can still be changed. Tags/people are comma-separated; adding or editing location uses validated `lat, lon`. Toggling keeps the grid where it was |

Panoramic photos (at least twice as wide as tall, or twice as tall as wide) show in full inside their grid tiles,
with space around them rather than an enlarged, cropped centre. Normal photos and video thumbnails still fill the tile.

`date_taken` and the identity fields (`id`, `file`, `type`, `date_source`, `converted_from`, `trimmed_from`, `panorama_from`) are read-only.
Use **Change date and time** beside Taken (or in the metadata editor) to correct the full capture date/time.
**Use original time** presets the saved `original_date_taken`, falling back to embedded capture metadata when
the original is local. Values are capture-local wall-clock times, never converted to the browser's timezone.
The optional UTC offset is preserved when known; leave it blank when unknown. The preset also retains an embedded
offset or one established by matching the original local clock with its Apple Photos UTC timestamp.
The dialog previews the destination. A path ending in `YYYY\MM` within its indexed root is treated as organized:
the media and sidecar move together to the corrected year/month, retaining any preceding folders.
Other folders are never relocated. An existing leading date/time prefix is updated; no prefix is added to an
unprefixed filename. IDs, collections, embedded metadata and media modified times are preserved.
Corrections set `date_source` to `manual` and append the previous date/source/path to read-only `date_history`;
renames also retain the old basename in `previous_names`. Undo restores the date and paths without discarding
later edits to other metadata. Destination collisions are rejected, never overwritten. Open cloud-only originals
before correcting them; the correction itself does not download media. Restarting loses in-memory Undo history.

### Capture dates and timezone cleanup

`date_taken` retains a known capture offset, for example `2017-01-15T09:28:36+09:00`. Without an offset it
is a local clock with an unknown timezone, not an assumed UTC instant. Display, date grouping, ordering and
organized paths use the capture-local clock. The viewer preserves EXIF `OffsetTimeOriginal` and Apple video
capture offsets; a UTC-only iOS filename remains explicitly UTC instead of being shifted to the server's timezone.
The approximate file-modified-time fallback is also explicitly UTC, not a guessed local capture time.
The UI labels known offsets and unknown timezones. Legacy video containers can incorrectly mark local clocks
as UTC: that fallback remains flagged, not silently migrated.

Use the cleanup script to generate a reviewable plan before changing existing sidecars:

```powershell
python normalize_dates.py --config "C:\MediaViewer\config.json" --plan "D:\temp\dates.json"
# Or use --root "C:\Photos\Test copy" instead of --config.
# Review the plan, back up the library, and close all viewers before applying:
python normalize_dates.py --config "C:\MediaViewer\config.json" --plan "D:\temp\dates.json" --apply --backup-dir "D:\temp\date-backup"
```

Use a writable non-synced location on other machines. Plan and backup paths must be outside media roots and
OneDrive; use new paths, not existing plans/backups. No configuration, collections or media bytes are rewritten.
Only known-local media and sidecars are read; cloud-only files are reported without downloading.

The script prefers embedded capture offsets, then consistent local/UTC pairs or trustworthy source offsets.
Differences **under five minutes** use that order of preference instead of remaining unresolved, including
quarter-hour offset matching for local/UTC pairs. Exactly five minutes or larger remains a conflict.
For videos, when offset-bearing QuickTime capture metadata agrees with Apple Photos capture metadata,
a conflicting container creation date is ignored and recorded in the plan as `ignored_container_date`.
Container creation can reflect later export/conversion, not capture. Without agreeing capture sources,
the disagreement remains unresolved; geographic timezone inference does not replace recorded capture offsets.
It never guesses a timezone from the current machine. Cases marked
`capture-local time unknown; GPS alone requires confirmation` are `leave_as_is`: their existing dates and files
are retained, and refresh/apply skip them. Larger conflicts and missing sidecars remain unresolved.
Explicit `manual` dates always win, even for small corrections.
A legacy sidecar differing from the original clock by **more than 48 hours** is preserved and flagged for review;
that heuristic is not proof of a user correction.

To reconsider only unresolved entries after updating cleanup rules, add `--refresh` to the dry-run command.
The existing plan is updated in place, with its previous contents saved as `<plan>.before-refresh` (must not
already exist). Other decisions remain unchanged, and the script reports how many entries left unresolved.
Refreshing does not apply media changes; apply still revalidates every proposed source and destination.

Changes use the date editor's paired move/rename rules and preserve IDs, collection membership and media modified
times. Apply preflights all planned sources, hashes and destinations, then rechecks immediately before each change.
Sidecar byte backups and a progress journal are persisted outside the library. A failed batch attempts to restore
completed changes; any recovery failure is explicit and retains the journal/backups. Re-run planning after changes
or a partial recovery rather than reusing a stale plan. Correction history retains previous dates and timezone sources.
Transient permission failures are reported and retried at most twice, only after verifying the original media,
metadata and destinations are intact following rollback.

Details prefers the saved `place`, falling back to an offline city/state/country lookup of the coordinates, then
coordinates if no name is available. The name links to the map when coordinates exist; coordinates remain in the
link's tooltip and the metadata editor. Saving coordinates fills a missing place without overwriting an existing
name. Legacy invalid `location` data moves to `place`; if place is already filled, it is kept and location is dropped.

To clean up and backfill existing library sidecars (no photos or videos are opened):

    python normalize_locations.py                         # dry run, configured roots
    python normalize_locations.py --apply --backup-dir "D:\temp\location-backup"

`--config PATH` selects another configuration. Use a new backup directory outside OneDrive and the media roots.
Only changed sidecars are written; their original bytes are backed up under `<root number>\<relative path>`.
Existing non-empty place names are preserved. Avoid editing metadata during the cleanup; restart the viewer or
Rescan afterwards to refresh its field index, and reload the browser to discard cached details.

### Collections view

Each collection is a large tile showing a few randomly chosen photos, with its photo count and the month of its
earliest photo. The tiles and "add to collection" picker are ordered by that earliest photo's date (those whose photos
are not found come last, then by name). The top-left dropdown is alphabetical by name. The tile image is regenerated when
the collection is created or edited (photos added or removed), and lazily if one of its photos was deleted, so opening
the view does no composing. Select tiles like photos (click, Ctrl, Shift, Ctrl+A) and press **Delete**: a dialog
offers to also move the collections' photos to the Recycle Bin. Double-click or Enter opens a collection in the grid.

Select exactly one collection tile and click **Export** to copy its photos, videos and JSON sidecars to an external
folder. Enter the full destination folder path; it is created if needed and must be outside the configured media roots
and collections folder. Files keep their names, metadata and modified times; originals are not changed. Online-only
originals are downloaded for the copy. Existing byte-identical files are skipped. Conflicting filenames (including
different files with the same name within the collection) or missing members/sidecars stop the export before copying.
If copying fails partway through, the error is shown and completed files are kept; retrying skips identical copies.

Deleting a photo in the viewer removes it from its collections only after its last indexed copy has been deleted.
Undo restores the memberships as well as the files, without overwriting later collection edits or recreating a
collection that no longer exists. Failed deletions keep their memberships. Cleanup failures are reported separately
and do not prevent Undo of the photo deletion. A batch rewrites each affected collection only once, using an in-memory
photo-ID-to-collections index rather than scanning collection files for each deletion.

Startup and Rescan refresh the membership index and report missing counts on collection tiles; they never prune
references automatically. For files deleted outside the viewer, choose **Remove missing members** in Collections.
It previews all affected collections and requires confirmation. Finish syncing, reconnect drives and Rescan first;
cleanup is refused while scanning or when a media root is unavailable. Changes since the preview require another
preview. Each modified collection's original JSON is saved under `<collections folder>\_backups\<batch id>` before
writing; errors and the backup location are shown. Restore an original from there manually if needed, then Rescan.
This explicit cleanup is not part of Undo. External collection-file additions and membership edits require Rescan
to refresh the in-memory reverse index.
Undo membership recovery, like file Undo, lasts only for the current viewer process. After a restart, restoring
photos manually from Trash does not re-add their removed collection memberships.

### Undo

Deleting, trimming and undoing from Photo view unload the video player first, so a playing or paused video does not
keep the file open. If that fails, the current item is shown again.

Deleting moves files to native Trash. On Windows, `recycle.py` reads the Recycle Bin's `$I`/`$R` records and restores
the newest deletion started by the viewer operation. On macOS, Foundation returns the exact resulting Trash URL for
each file and the process retains that identity for Undo; restoration never guesses by basename. This covers repeated
deletions of the same original, renamed collision entries and native Trash on another volume. A `.json` only goes
once its photo has, and a file that cannot be moved is reported independently. A photo comes back with its `.json`;
a collection deleted with its photos, or several collections deleted in one go, are one undo step. Undoing a trim
brings the original video back, deletes the trimmed video and points the sidecar at the original again (other edits
made to it since are kept).
The list of what can be undone lives in the viewer process, so it covers deletions and trims made since the viewer
started (`GET /api/undo` says what the next undo is, `POST /api/undo` does it). Exact macOS Undo destinations and
collection memberships are intentionally process-local, matching the existing Windows behavior. Undo reports an
emptied/moved Trash item, a destination collision, a permission failure or another native error without overwriting.

### Rotation

* JPEG: the EXIF Orientation tag is edited losslessly in the file. PNG without EXIF is re-saved losslessly.
* HEIC, GIF, PNG with EXIF and online-only files: the rotation is stored as a `rotation` field in the sidecar, so
  it shows only in this viewer (the file is not changed, and the first time you are told so).
* MOV, MP4 and M4V videos: FFmpeg updates display-rotation metadata, copying **all tracks without re-encoding**.
  Existing orientation is respected. Stream hashes, codecs, duration, capture date/location and Apple camera
  tags are checked before atomic replacement; a failure leaves the original video untouched. Requires
  `ffmpeg` and `ffprobe`, with FFmpeg's `-display_rotation` support (FFmpeg 6 or newer).
  Players that ignore display metadata will still show the stored orientation.
* AVI videos, videos with mirrored/nonstandard display matrices, and online-only videos with an existing ID:
  rotation is saved in the sidecar, used for thumbnails
  and cached playback, and shows only in this viewer. AVI originals are unchanged. Online-only originals
  are not downloaded just to rotate; a video without an existing ID must first be downloaded and added to a
  collection or edited to create its sidecar. Playback or trimming can download it as usual.

A rotated JPEG/PNG or remuxed video gets a new modified time, so OneDrive syncs it again. Video rotation retains
the original ID, sidecar metadata and collections; a sidecar is created before changing a video that lacks one.
Rotation does not add an Undo step; three more clockwise turns return to the original orientation. The video
player is unloaded while saving and reopened afterwards. `rotation` is read-only in the metadata editor.

### Panoramas

The **Panorama** button is enabled for two or more selected photos (no videos). Selection order does not matter:
the viewer sorts by capture date and requires each consecutive gap to be **60 seconds or less**, with **no limit
on the total time span**. For example, gaps of 11, 12 and 10 seconds qualify, as does a longer sequence spanning
several minutes if every adjacent gap qualifies. The server checks this again before stitching.

Multi-picture JPEG (MPO) files, including `.jpg` photos with embedded large thumbnails, use their primary photo.
Animated images remain unsupported.

Hugin automatically matches, aligns, levels, crops and blends the photos. There must be enough overlapping detail;
nearby capture times alone do not guarantee a panorama. Disconnected photos or a crop excluding an input are reported
as errors, not silently saved as a partial panorama. A progress message stays visible while stitching.
Failures open a message box that stays until acknowledged with **OK** (or Enter), rather than a timed toast.

Original photos and their sidecars are unchanged. A new JPEG and `.json` are saved beside the earliest photo as
`<YYYYMMDD-HHMMSS>.<id>.jpg` / `<YYYYMMDD-HHMMSS>.<id>.json`, using a fresh content-based ID. The result opens in Photo
view and is added to the current collection, if one was open. Its date comes from the earliest photo's chosen
capture time, including manual corrections, never the stitching time. The same clock is written to JPEG EXIF;
known offsets are written to `OffsetTime` and `OffsetTimeOriginal`, while unknown offsets remain absent.
The JPEG capture time and offset must match the panorama sidecar before anything is published.
Tags and people are combined without duplicates, distinct titles/descriptions are joined, and other
metadata such as location/place/event uses the first non-empty value in capture order. `source` is `panorama`;
read-only `panorama_from` records every original's root, relative filename and complete source metadata, preserving
conflicting values and source identities without assigning an original's ID to the new photo. Input-specific
`original_date_taken`, correction history and Apple Photos metadata remain only inside `panorama_from`;
they are not inherited as the panorama's own dates. Its timezone source follows the first photo's chosen date.

All stitching scratch files are under the configured `temp_dir` (the OS temp folder if omitted), never beside
the photos unless that location was explicitly configured. The folder is created if needed; an unavailable or
unwritable location is an error. The original deployment explicitly uses `D:\temp`, outside OneDrive.
Inputs are lossless, orientation-correct TIFF copies retaining lens EXIF; temporary projects, remaps and blends are
removed on success or failure. Only the completed JPEG and sidecar are copied into the library, without overwriting
existing files. Creation does not consume an Undo step because it changes no originals; delete an unwanted result
normally (that deletion can be undone).

### Trimming videos

**T** (or the scissors button) pauses the video and asks for the part to keep. Times are whole seconds: digits
only are seconds (`75`), with a colon they are minutes:seconds (`1:15`); `0:01` to `0:12` keeps seconds 1 to 12.
The start defaults to `0:00` and the end to the end of the video; a blank or too-large end means the end, and
"Now" fills in where the video is paused. Anything else (end not after start, the whole video, a start past the
end) is refused with a message, and nothing changes.

The kept part is copied without encoding it again when it can be, otherwise encoded again exactly.

* **Copy** (a `.mov`, `.mp4` or `.m4v`): the video and sound are copied from the last key frame at or before the
  start into a file of the same name and format, in place of the original. That takes a second or two and leaves the
  picture untouched, but a copy can only begin at a key frame, so it starts a little early: an iPhone video has a
  key frame about every second (`0:05` starts at 4.67 s on an iPhone 16 Pro, 3.00 s on an iPhone 4); one ffmpeg made
  (like a converted AVI) has one every few seconds. It may also run a few frames past the end, and the last frame
  can jump slightly (B-frames just before the cut are dropped). The toast shows where the copy starts. The copy is
  checked: same codecs, length, date/place, and a clean decode of its first and last 3 seconds.
* **Encode again** as `<stem>.mp4` when the nearest key frame is more than 2 s (`trim.MAX_EARLY`) before the start,
  the video is another format (AVI), a copy would keep the whole video (cutting off only the first second or two
  and keeping the rest, when the first key frame after the start of the video comes after the new start), or the
  copy fails its check (logged, then encoded instead).
  The cut is then exact to the second. HEVC stays HEVC (x265 CRF 20, 10-bit HDR kept), anything else becomes
  H.264 (x264 CRF 18); AAC sound is copied, other sound becomes AAC. Encoding runs at about real time for 1080p30,
  and the result is then decoded once to check it, so this takes up to twice as long as the part kept takes to
  play (a 12 s part of an iPhone 14 Pro HDR clip: 20 s; longer for 4K). A phone video is stored upright (no
  rotation flag). The result is checked like a conversion (length, codecs, date/place, a clean decode). If
  `<stem>.mp4` already exists (and is not the video itself), the trim is refused rather than replace it.

Either way only the video and the sound that plays are kept: an iPhone's spatial-audio and motion-data tracks are
dropped, and so is Dolby Vision metadata except in a copied `.mp4`/`.m4v` (the `.mov` writer cannot keep it). The
date, place and camera tags are kept, and the original is moved to the Recycle Bin only after the check passes.
If publishing the trimmed video or its metadata fails, the viewer attempts to restore the original. If that
recovery also fails, it reports the error and the location of any retained trimmed copy for manual recovery.

The sidecar (created if the video had none) keeps the id, date and collections, names the new file in `file` and
records `trimmed_from`: `{"file": <original name>, "sha256": <original's SHA-256>, "start": s, "end": s}`, where
`start` is where the kept part really starts (the key frame, for a copy). Trimming a trimmed video keeps the first
original and its times count from it, so a copy of the original found later is still recognised as a duplicate
(`iphoto\plan.py` reads `trimmed_from` like `converted_from`). Needs ffmpeg and ffprobe (see Setup). An online-only
video is downloaded to be trimmed.

### Video playback

Videos play directly when the browser can (h264/aac in mp4/mov/m4v, or HEVC if the browser reports support);
when multiple audio tracks exist, a compatible AAC/MP3 track is selected, so optional Apple APAC spatial audio
does not force conversion. If a conversion is needed, its MP4 copy contains one AAC track, not the spatial track;
the original retains all its tracks.
Everything else is converted first. If a browser reports HEVC support but errors, or knows the video's length and
shows no picture within 6 s (a wedged hardware decoder), the viewer retries once with the converted H.264 copy, then
shows a message instead of a blank player. Restarting the browser clears a wedged decoder.

Playback copies share the configurable conversion-cache budget described above. To avoid them, convert a library's
unplayable videos (Motion-JPEG `.avi`, PCM
audio) to `.mp4` once with `python .\iphoto\video_convert.py <folder>` (lists them; add `--apply` to convert,
which moves the originals to the Recycle Bin); `iphoto\plan.py` does the same for videos merged into a library.
The sidecar keeps the photo's id and collections and records the original as `converted_from`.

## Sidecars, ids and collections

Each photo has an optional `<name>.json` next to it. Collections are JSON files of photo **ids** in the collections
folder (default `D:\OneDrive\Pictures\Collections`), so they survive photos being moved. Imported media keeps its
ids; a file without a sidecar gets one the first time it is added to a collection or edited.

In the global collection every file is named `<YYYY>\<MM>\<YYYYMMDD-HHMMSS>.<id>.<lowercase ext>` and has a sidecar
`<YYYYMMDD-HHMMSS>.<id>.json`; its former file names are kept in the sidecar's `previous_names` list.
Metadata from Apple Photos is recorded with source `iphoto` (the `iphoto` sidecar field and `date_source`/`location.source`
values; older records called this `icloud`).

Flickr and Camera Roll media are now merged into the global collection, so their separate roots are not needed.
Collections supersede the legacy `albums.json` for viewing curated albums. A collection's `source`
(e.g. `flickr:album:<id>`) records its origin, not a media location; it stays unchanged when media moves.
If deduplication keeps a photo with a different ID, update only the affected collection `items`.
Keep the original album export as an archive, together with an ID map or resolved album copy;
do not reimport all export albums or restore deleted members just because a root was merged.
The global sidecars no longer keep the historical `albums` and `flickr_ids` fields: live membership is in
Collections and identity is in `id`. Keep any legacy Flickr aliases or original album membership needed for
archival lookups outside the indexed media tree, not as editable per-photo metadata.

Cloud originals are marked with a cloud badge. Grid thumbnail requests first try the thumbnail cache
(including the other cached size), or the Windows shell, which gets previews from OneDrive
(`shellthumb.py`; the first one can take a second or two). If neither supplies a preview, the viewer reads the
original to generate and cache a thumbnail, which may download it. This includes tiles prefetched just outside
the visible grid. Background thumbnail warming and collection previews do not download originals.
The shell is only asked about OneDrive's
`RECALL_ON_DATA_ACCESS` placeholders. (The `RECALL_ON_OPEN` attribute that Windows reports on many local files under
the local library is not a cloud state and is ignored.)
Opening the photo or playing the video does download it. `python warm_thumbnails.py` fills the cache for everything
that is local now, so each file still has a thumbnail if it later goes online-only and OneDrive is not reachable.
Dates of such files come from the file name until they are local, then from EXIF (Rescan picks that up).
On Windows, JSON sidecars are read even when online-only: downloading that small metadata file retains IDs,
capture dates, rotation and collection membership without downloading the photo/video itself. macOS keeps
sidecars unread during indexing and grid browsing unless they are known-local, but opening or playing an item explicitly downloads and
loads its existing sidecar before the original is served. This preserves the media/metadata pair needed for
rotation, editing and collection membership after an on-demand download.

## One-off imports

For preparing a new photo/video source, see the
[prepare-mediaview-import skill](.github/skills/prepare-mediaview-import/SKILL.md).
It covers dates, sidecars, IDs and video conversion, then offers adding the prepared location
to `config.json` or merging it into the global collection.

Apple Photos export is documented in [iPhotoExport](iPhotoExport/README.md); preparation and checked copying
are supplied by `iphoto\plan.py` and `iphoto\copy_plan.py`. Their historical CLI defaults are not portable:
supply explicit source, destination, duplicate-reference and plan-output paths as the skill describes.

`import_saved.py` is a historical migration helper, **not a setup step**. It expects roots named
`Saved pictures` and `Camera Roll`; it is a dry run unless `--apply` is given.

    python import_saved.py    # Saved pictures trip folders -> collections; links Camera Roll originals

The one-off Flickr export/deduplication and album-import commands were intentionally not migrated.
Existing Flickr IDs, sidecars and collection provenance remain supported.

## macOS status and work needed

Portable local-files, browser, metadata, collection, HEIC, FFmpeg and native Trash code is implemented for macOS.
The remaining gaps are verification limits around user-specific cloud providers, Apple Silicon panorama binaries,
Safari playback and removable volumes; see the exact status below rather than interpreting this as full parity.

| Area | Current behavior / required work |
| --- | --- |
| Local files and configuration | Native absolute paths, spaces/Unicode, case-sensitive directories and literal backslashes are supported. `--folder` and manual config work without OneDrive. The macOS default app directory is `~/Library/Application Support/MediaViewer`; existing installs must be moved manually when changing from an older checkout. |
| Delete, Undo and trim recovery | macOS uses Foundation's native Trash result URL and restores that exact item, including sidecar pairs, partial batches, collisions and missing parents. If File Provider rejects the Foundation operation, the viewer asks Finder to move the item and captures Finder's exact Trash path instead. Windows `$I/$R` behavior is retained. |
| iCloud originals | Foundation's ubiquitous-item download-status key is checked before indexing/probing, sidecar identity creation, thumbnail warming, trim and panorama input. An indeterminate iCloud state fails closed. Opening, playing or exporting can intentionally request the original and trigger download. |
| OneDrive/File Provider originals | macOS `SF_DATALESS` flags and provider-related xattrs fail closed when Foundation does not prove the item local. Trash operations resolve the `~/OneDrive` symlink to its CloudStorage target. Index scans do not hydrate originals or sidecars; explicit opening/playing or deletion downloads and handles the existing sidecar with the media. Browser thumbnail requests reuse cached previews first, then may download the original. |
| Cloud thumbnails without downloading | Windows shell thumbnails remain Windows-only. No unverified macOS provider thumbnail API is called: cached previews avoid downloads, but uncached browser thumbnail requests may download originals. Background warming and collection preview generation still require local originals or safe cached/shell previews. |
| Videos | Apple Silicon and Intel Homebrew locations are discovered. Rotation validates packet hashes while allowing FFmpeg 9's added display-matrix side-data hash. Playback fallback, audio and H.264 fixtures are covered; Safari and device-specific HDR/H.265 decoding still need a smoke test. |
| Panoramas | All eight CLI tools are checked in PATH, Hugin app bundles and the `danwald/hugin` Homebrew prefix. Hugin 2026.0.0 was built from source on Apple Silicon and validated with a real 1877×896 stitch; the third-party Homebrew formula itself currently needs compatibility patches for Homebrew 7. Scratch cleanup and publication are covered by portable tests. |
| Input and permissions | Selection, save, Undo and grid zoom accept Command as well as Control. Normal Control behavior is preserved, and native folder-permission errors are shown. The viewer does not request broad Full Disk Access. |

For a local-files-only check, run from the repository root using a supported Python environment:

```sh
python3 -m pip install -r requirements.txt
python3 server.py --folder "/Users/you/Pictures/ViewerTest" --no-browser
```

Use a fully downloaded disposable copy outside cloud storage. A literal native-path example is provided in
[config.example.macos.json](config.example.macos.json). Real native Trash and removable-volume tests must use
uniquely named generated fixtures and are intentionally not part of normal automated tests. The Apple Photos export
workflow in [iPhotoExport](iPhotoExport/README.md) is separate from viewer cloud-provider and Trash behavior.

## Code structure

`server.py` handles HTTP and startup; `application.py` owns viewer workflows, Undo and mutation coordination.
`library.py` indexes media and sidecars, while `collection_store.py` manages collection files. `media.py`,
`rotate.py`, `trim.py`, `panorama.py`, `recycle.py` and the platform helpers handle media and native operations. The
`repo_modules.py` bridge supplies the Apple Photos preparation helpers without relying on import order;
`media_metadata.py` contains shared date, GPS, video-probing and import-naming helpers.
In `static/`, `navigation.js` coordinates the current view and list requests; the view modules render it and
`actions.js` handles user operations.

## Tests

Run from the repository root, with the Python requirements installed; use a current Node.js for frontend tests.
Tests must use scratch roots/copies and mocked Trash operations, never a real library or Trash.

    python -m unittest test_media_metadata test_library test_collection_store test_server test_imports test_rotate test_recycle test_platform
    python -m unittest discover -s iphoto -p test_plan.py
    node --experimental-vm-modules --test frontend.test.cjs

CI installs and verifies FFmpeg and ffprobe on both Windows and macOS so video integration tests run rather than
being skipped for missing tools. Platform-adapter tests mock native APIs and path conventions independently of
the host OS; they do not exercise the real macOS Trash or cloud providers on Windows.

For coding agents, see [AGENTS.md](AGENTS.md). The import skill is specialized data-migration guidance,
not an installation prerequisite, and agents that do not auto-discover `.github/skills` should read it
explicitly when doing imports.

## Repository migration

This project was moved from `random_sessions/viewer` to the root of
[MediaMongoose](https://github.com/skottmckay/MediaMongoose). Update checkout paths and launcher commands;
the application still uses its existing `MediaViewer` config/cache directories and configured media/collections.
No personal config or media is moved or renamed. Historical batch plans, logs and ZIP bundles remain in the
old repository and are not required to run the viewer or export new Apple Photos media.
