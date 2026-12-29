# Developing MediaMongoose

[User guide](README.md) | [App installation](INSTALL.md) | [Agent instructions](AGENTS.md)

This document describes implementation contracts, validation, packaging and maintenance.
The [product plan](PRODUCT_PLAN.md) records the design and remaining release gates.

## Run from source

Use Python **3.10 or newer with Tcl/Tk** and a current browser. Keep the full checkout:
runtime helpers are imported from `iphoto` and the repository root.
Use a virtual environment on a local, non-synced path. There is no frontend install/build step;
Node.js is needed only for frontend tests.

Source dependencies are listed in `requirements.txt`. Packaging uses separate pinned requirements
and CPython 3.13/3.14; see [Building standalone packages](#building-standalone-packages).
FFmpeg/ffprobe and Hugin are external programs; see [App dependencies](INSTALL.md#dependencies).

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
handling. Apple Photos Import uses the external `osxphotos` program; the older standalone
exporter is a separate [developer utility](iPhotoExport/README.md).
Source launches open GitHub documentation through Info; packaged apps open bundled HTML.

### Terminal entry

These examples use the Windows venv; on macOS substitute `./.venv/bin/python` and native paths.

```powershell
# Standard mode; first run opens browser setup.
& ".\.venv\Scripts\python.exe" server.py

# Preview an arbitrary existing folder.
& ".\.venv\Scripts\python.exe" server.py --folder "C:\Photos\Test copy"

# Initialize an existing empty library root without browser setup.
& ".\.venv\Scripts\python.exe" server.py --default-directory "C:\Photos\Library"
```

Terminal servers stay running until Ctrl+C. `--port 0` selects a free port; `--no-browser` suppresses
browser opening. Standard's default port is 8765. Terminal Preview starts at 8766 and can reuse a
matching folder viewer or try later ports. The desktop launcher owns its servers and uses a free
Preview port.

Without a configured library, terminal browser setup accepts the full path to an existing empty
folder or managed library. Select **Use this library** to validate and initialize it.
See [First-run library setup](INSTALL.md#first-run-library-setup) for layout and data-safety rules.

## Configuration

User data locations are listed in [App installation](INSTALL.md#settings-and-data-locations).
`--config PATH` selects another configuration/cache location, not the library root. Keep it outside
the library in writable, non-synced storage. The desktop single-instance rule still applies;
close the existing launcher before testing a different configuration.

Use [the Windows example](config.example.json) or [macOS example](config.example.macos.json) as a
template for manual settings; never overwrite an existing config. The root's `Media`/`Collections`
folders must exist; writing JSON alone does not initialize them.

```json
{
  "root": "C:\\Photos\\Library",
  "temp_dir": "C:\\MediaMongoose\\Temp",
  "conversion_cache_max_mb": 1024,
  "port": 8765
}
```

- `root`: one absolute library directory. `Media` and `Collections` use those exact names on
  case-sensitive volumes. `roots` and `collections_dir` are rejected settings.
- `temp_dir`: optional absolute panorama scratch directory; defaults to the OS temp folder. Keep it
  writable, non-synced and outside the library, with enough space. Invalid locations produce errors.
- `conversion_cache_max_mb`: positive integer in MiB, default 1024. Limits full-size display/playback
  copies, not originals, metadata, thumbnails, collections or import recovery data.
- `port`: Standard's port, default 8765. An occupied port is reported; unrelated processes are not stopped.

JSON paths are literal and native: use escaped Windows backslashes or macOS paths. `~`, `$HOME` and
`%USERPROFILE%` are not expanded in JSON. Restart after config edits; Rescan does not reload settings.

## Architecture

MediaMongoose is a local Python HTTP server with a static JavaScript UI opened in the user's browser.
There is no frontend dependency installation or build step.

| Component | Responsibility |
| --- | --- |
| `launcher.py`, `launcher_runtime.py` | Native Tk/ttk window, splash/logo, owned Standard/Preview lifecycle, OS-backed single-launcher lock and authenticated loopback focus activation |
| `server.py` | Loopback HTTP routing, media ranges/static files, startup and setup/recovery states; terminal entry |
| `config.py`, `library_layout.py` | Single-root configuration, empty/conforming-library validation and exclusive atomic config publication |
| `application.py` | Workflows, capabilities, Undo and mutation coordination |
| `library.py`, `collection_store.py` | Date-sorted index, metadata pairing, stable-ID resolution and curated collection membership |
| `capture_dates.py`, `media_metadata.py` | Pure capture-evidence decisions and shared EXIF/GPS/video parsing/probing |
| `import_metadata.py`, `import_service.py` | Pure metadata/naming/identity contracts and persistent import planning/execution/recovery |
| `media.py`, `rotate.py`, `trim.py`, `panorama.py` | Derived display/playback copies and checked media operations |
| `recycle.py`, `macos.py`, `shellthumb.py`, `programs.py` | Native Trash/locality/thumbnail adapters and external-program discovery |
| `repo_modules.py` | Bridge to bare `photo_id`/`video_convert` imports under `iphoto`; keep the complete checkout for source runs |
| `static/` | Grid/single/collection views, capability-aware actions, setup and Import progress, stale-response-safe navigation/details |

### Modes and lifecycle

There is no persisted product-mode toggle. Standard uses one configured root; Preview is derived
from the arbitrary-folder launch context. Capabilities are enforced before side effects in application
workflows, with HTTP restrictions as an additional boundary. Controls, shortcuts and action handlers
use server-supplied capabilities; hiding a button is not authorization.

Preview permits viewing, read-only inspection, deletion/deletion Undo and Rescan. It does not create
metadata/IDs or edit existing folder collections. Standard-only workflows must stay inaccessible
through direct Preview API requests.

The launcher's OS file lock is per user; a second launch authenticates to an ephemeral loopback
activation listener and focuses the owner. It does not start servers or load another config.
Each owned viewer can stop independently. A terminal-started listener is never adopted/killed.
Shutdown rejects new HTTP work, ends idle/media responses, waits for owned handlers/scans/imports
and conversions to reach safe closure, then releases resources. Browser-tab closure is not shutdown.

The server binds `127.0.0.1`, validates Host headers and requires `X-Viewer: 1` for changes.
Setup and Import additionally check browser origin and session tokens. This is not a hosted
multi-user service and must not be exposed with port forwarding.
Binding stores the numeric loopback host and actual port without HTTPServer's reverse-DNS lookup,
so startup does not depend on the host resolver. Socket binding and Windows exclusive-port checks
remain enforced.

## Storage and caches

Settings and defaults are described in [INSTALL.md](INSTALL.md#settings-and-data-locations).

```text
<root>\
  Media\
    YYYY\MM\YYYYMMDD-HHMMSS.<id>.<lowercase extension>
    YYYY\MM\YYYYMMDD-HHMMSS.<id>.json
  Collections\
    <collection>.json

<config directory>\
  config.json
  index_cache.json
  cache\
  imports\
  logs\
```

Only `Media` is indexed. Sidecars, collection JSON and unfinished job/recovery records are user data,
not caches. Do not change canonical IDs on moves, transforms or metadata cleanup.
Configuration `app_dir` is derived from the config location, not a JSON setting.

First-run adoption validates year/month directories, ID/timestamp names, matching metadata/dates,
collection JSON, and recognized referenced track archives. It reports missing collection references
without pruning them. Existing config loads do not run automatic migrations or rewrite its paths.
Do not create a replacement library when a configured removable/cloud drive is unavailable.

Conversion cache budgeting covers `cache\heic` (full-size display JPEGs) and `cache\video`
(playback MP4s) together. The default is 1024 MiB. Persistent last-use metadata drives LRU eviction;
hits update recency and active conversions/responses are protected. Oversized display images are
removed after their response; an oversized video can survive playback/range requests until another
conversion needs space, shutdown or the next startup. Temporary over-budget use is possible.
Thumbnails, index/config, originals, collections and import recovery records are excluded.

Preview caches use `<app dir>\folder_cache\<path tag>`. Historical data under
`folders\<tag>\collections` is preserved, not displayed or edited. Clean only the selected folder cache:

```powershell
python server.py --folder "C:\Photos\Test copy" --clean-cache
```

This also removes its old `index_folder_<tag>.json`, if present, but not collections or the main cache.
Never use whole-app-directory deletion as cache cleanup.

## Metadata and identity

Every managed item has a matching JSON sidecar. Arbitrary Preview sources need not have one.
Pair source sidecars unambiguously; a shared stem may require `<full media filename>.json`.
Managed output uses the strict timestamp/ID pair; do not append collision suffixes or invent IDs
to bypass a conflict. Preserve `.jpeg` versus `.jpg`, lowercasing only the extension.

```json
{
  "metadata_version": 1,
  "id": "0123456789abcdef",
  "type": "image",
  "file": "20170115-092836.0123456789abcdef.jpg",
  "title": "A view",
  "date_taken": "2017-01-15T09:28:36+09:00",
  "date_source": "exif",
  "import_info": [
    {
      "source": "filesystem",
      "original_filename": "E:\\Camera\\IMG_1234.JPG",
      "import_date": "2026-12-22T03:00:00Z",
      "sha256": "<full original-file SHA-256>"
    }
  ]
}
```

An established source ID takes precedence. A new bare item gets the first 16 hex characters of
the stored media's full SHA-256; a converted bare input uses verified output bytes and retains
its original digest as provenance. Legacy numeric Flickr IDs remain valid. IDs are stable identity,
not proof that current bytes still match a pre-edit digest.

`import_info` aggregates source paths, event times and bounded provider metadata. Apple Photos
evidence lives in records with `source: "iphoto"` and provider `metadata`. Legacy source adapters
preserve known top-level provenance inside records instead of recreating `source_paths`,
`previous_names`, `iphoto` or `camera_roll_*` fields in new managed output. Never fabricate
historical full paths, import dates or offsets. `date_history` retains real corrections; retained
or rejected dates do not acquire fake correction events.

Keep technical fields such as `rotation`, `converted_from`, `trimmed_from` and `panorama_from`.
They affect behavior and lineage. Existing unknown/custom values remain available; curated
suggestions do not authorize deleting other metadata.

### Display and editing

All metadata is a read-only expansion in both modes, retaining the default File/Taken/title/location
information. Camera appears by default; lens, dimensions, exposure, aperture, ISO and focal length
are technical details. Already-local photo information can be probed without saving metadata or
hydrating an original. Standard's Edit metadata enters a separate state; Save/Cancel return to
read-only and preserve expansion. Failed saves retain the draft; navigation invalidates stale
edit sessions and drops drafts. Identity, dates/history and provenance stay locked in generic editing.

Place is free text; location is a complete validated numeric `{lat, lon, source}` object. Details
prefers saved place, then an offline city/state/country lookup, then coordinates. Saving coordinates
fills a missing place without replacing an existing name. Legacy invalid locations can normalize to
place text without overwriting an existing place.

### Capture dates

`capture_dates.py` separates pure decisions from cleanup/import media access:

- Known EXIF `OffsetTimeOriginal` and offset-bearing QuickTime capture values are retained.
- A timezone-free value remains an unknown local clock, never an assumed UTC instant.
  Explicit UTC filename/mtime sources remain UTC until justified capture-zone evidence exists.
- Display, ordering, grouping and managed names use the capture-local clock, not host/browser TZ.
- Manual dates are authoritative. Existing legacy differences greater than 48 hours are preserved
  and flagged; that heuristic is not proof of a manual correction.
- Evidence-qualified differences **under five minutes** use precedence. Exactly five minutes
  remains a conflict; the tolerance is not permission to discard disagreeing timezone evidence.
- Agreeing offset-bearing QuickTime/Apple Photos capture instants can override later
  export/conversion container creation dates; ignored container evidence is recorded.
- Conflicting provider records require review. GPS alone does not establish a timezone.
  Fresh filename/folder/mtime fallbacks are suggestions, not silently authoritative capture dates.

Standard date correction uses paired moves and collision checks, preserves IDs/memberships/embedded
metadata/media mtimes, records prior date/source/path in `date_history`, and supports session Undo.
Version-one records do not extend `previous_names`; legacy records can. The underlying correction
helper retains conservative legacy filename/folder rules for maintenance, not Preview editing.
Reject cross-month date corrections on items that reference a separate track archive: moving only
the media/sidecar would break the relative reference.

## Managed Import

See the [user workflow](README.md#import-photos-and-videos) and
[agent import skill](.github/skills/prepare-mediaview-import/SKILL.md).

### Contracts

- Preflight walks directory information without reading original contents. Reject overlap with
  managed/app-data directories and linked entries; account for unsupported files.
- Source media/metadata remain unchanged. Cloud-source reads need explicit approval.
  Possible duplicates requiring online-only destination originals are reported, not hydrated.
- Plan with the shared date/naming/schema contracts; compare full current digests. Size narrows
  candidates but short IDs, filenames, capture timestamps and locations are not duplicate proof.
- Whole-video conversion matches need evidence binding original digest to verified current output.
  `converted_from` alone is not proof. Trims and complete originals stay distinct.
- One `MergePolicy` applies per batch. Scalar preference affects conflicting populated values only;
  zero/false are values. Tags/people use stable union and coordinates stay a complete object.
  Incompatible custom structures require review. Retain canonical IDs/transformations.
- Freeze/persist the UTC import event time. Merge provenance/history idempotently on replay.
- The batch date-relocation opt-in is separate from scalar preference; protect existing manual dates.
  Publish matching media/metadata destinations, never just a sidecar date.
  Keep the retained date when a legacy date differs by more than 48 hours, or an incoming nonmanual
  date differs by more than 48 hours. A reviewed explicit incoming manual date can move a version-one
  nonmanual item. Retain dates if a move would separate media from its track archive.
- Preserve curated membership. Import neither automatically adds to the current collection nor
  restores historical albums/deleted members.
- Resolve dates/hash originals before conversion. Reuse checked codecs/duration/date/location/full
  decode validation. Conversions risking HDR loss, extra tracks or broken archive references require review.

### Jobs, publication and recovery

Jobs live in `<app_dir>\imports`, outside disposable conversion caches. Per-row records, target
snapshots, before-images, commit records and pending transactions are recovery data. Do expensive
probing/conversion outside the index mutation lock, and revalidate source/target evidence before
short filesystem/index commits.

Media/metadata pair publication is not a single atomic filesystem operation. Persist intent and
before-images, write and verify staged output before no-overwrite publication, then acknowledge
the committed row. Bind parsed destination metadata and its digest to the same byte snapshot.
On restart, verify committed pairs or roll back unfinished pairs before resuming. Verify both
ownership and content of published files even before the commit record. Uncertain ownership or
external edits stop recovery rather than overwrite data.
Do not remove an unfinished job or destination-ownership record to work around a conflict.

One OS-backed writer lock coordinates the destination per computer/user, including different configs.
Recover through the owning config if its unfinished record is reported. This is not distributed
coordination across cloud clients/computers.

Cancellation keeps completed commits and stops at safe boundaries; it is not full-batch Undo.
Graceful shutdown retains recoverable jobs. Completed rows and event time are reused on resume.
Refresh failures must not trigger repeat writes or override later user navigation.

### Apple Photos sources

[`apple_photos.py`](apple_photos.py) detects Photos library packages and the external `osxphotos`
program (`OSXPHOTOS` overrides the search). Preview (`config.for_folder`) refuses a library or a folder
inside one, `library.walk_dir` and Import scans do not descend into nested library packages, and
`ImportJobs.start` accepts only the library package itself, only on macOS with osxphotos present.

A Photos job records `origin: {"kind": "apple_photos", "library": ...}` and starts in the
`exporting` state. osxphotos exports into the job-owned `imports/<id>/photos-export/media` with its
export database beside it, writing `<file>.json` source sidecars through
[`photos_sidecar.mako`](photos_sidecar.mako). The template emits descriptive fields and the legacy
`iphoto` provider record that `import_metadata` adapts into `import_info` with `source: "iphoto"`.
A Photos date differing from the original by more than one second is emitted as `date_source: "manual"`
because the user set it; otherwise the date is Apple evidence resolved through `capture_dates` normally.
Sidecars for originals osxphotos could not export are discarded and the summary's missing/error counts
become one warning. The job then continues as an ordinary source with `exported: true`; Resume before
that re-runs osxphotos, whose `--update` mode continues from the export database. Terminal states delete
the staging folder; `photos-export.log` stays with the job records. The child process gets the app
environment without frozen-Python/loader variables and is terminated on cancel or shutdown.
The packaged app bundles the template; macOS attributes Full Disk Access and Photos Automation to
MediaMongoose itself.

### HTTP API

| Method/path | Purpose |
| --- | --- |
| `GET /api/import` | Discover latest/recoverable job and current session token |
| `POST /api/import` | Start source preflight using `source` and token |
| `GET /api/import/<id>` | Progress, counts, issues, first duplicate and batch-date summary |
| `POST /api/import/<id>/continue` | Confirm copying/download approval, or batch preference/date policy |
| `POST /api/import/<id>/cancel` | Cancel at a safe boundary |
| `POST /api/import/<id>/resume` | Recover and resume an interrupted job |

Clients use `X-Viewer: 1`, same-origin/token checks and the returned job ID. Preview cannot access
Standard Import jobs. The UI reconnects by reading status, not repeating a potentially committed write.

## Media-operation contracts

### Playback and rotation

Playable MP4/MOV/M4V H.264/HEVC inputs are served directly when the browser supports them; compatible
AAC/MP3 audio selection avoids unnecessary conversion for optional Apple APAC tracks. Cached playback
fallback is H.264/AAC. A failed/stuck HEVC decoder gets one converted retry after the watchdog.

JPEG rotation changes EXIF orientation without recompressing pixels; PNG without EXIF is losslessly
resaved. HEIC/GIF/PNG-with-EXIF and unsupported/online cases use metadata rotation.
MOV/MP4/M4V rotation remuxes all tracks without re-encoding and verifies packet hashes, codecs,
duration, capture metadata and camera tags before replacement. Existing IDs/memberships survive.
Rotation has no Undo step and rewritten originals get a new mtime. Frozen Windows tool subprocesses
must not spawn console windows.

### Trim

Stream copy uses a preceding key frame no more than `trim.MAX_EARLY` (2 seconds) before the request.
Other formats/no suitable key frame/failed copy checks re-encode to `<stem>.mp4`; collisions are refused.
HEVC re-encoding retains 10-bit HDR; other video uses H.264. Only selected video/audio tracks are
retained; extra tracks and some Dolby Vision metadata can be dropped. This differs from managed
Import's conservative conversion-review guards.

`trimmed_from: {file, sha256, start, end}` records the first original and actual retained range;
re-trims count from that original. Verified publication moves the original to native Trash.
Failure attempts recovery and explicitly reports any retained output needing manual intervention.
Undo restores the original and its metadata while preserving later unrelated edits.

### Panorama

Sort inputs by capture clock; each adjacent gap must be at most 60 seconds, with no total-span cap.
Use the primary MPO image; reject animated inputs. Hugin matches/aligns/blends lossless oriented TIFFs
with lens EXIF in configured scratch storage. Missing tools, disconnected/partial stitches and
unusable scratch locations are explicit errors.

Keep originals unchanged. The new JPEG/sidecar use the first photo's chosen date, including manual
corrections and known offsets; verify EXIF/sidecar agreement before no-overwrite publication.
Merge tags/people, join distinct titles/descriptions and retain first non-empty descriptive values.
`panorama_from` retains complete input metadata; input-specific dates/provenance do not become the
new panorama's own history. Publish the result to the current collection when applicable.
Panorama creation does not create an Undo entry.

### Collections, deletion and Undo

Membership uses IDs, not paths. Maintain the reverse membership index; deletion removes membership
only when the last indexed copy disappears. Undo restores memberships without overwriting later
edits or recreating a deleted collection. Explicit missing-member cleanup requires a preview revision,
available roots and backups under `Collections\_backups`; scan/startup never prune automatically.

Media and metadata are trashed/restored as a pair where possible, with partial failures explicit.
Windows restores using native `$I`/`$R` records from the operation. macOS retains the exact Foundation
Trash URL, including provider/Finder fallback results; do not guess by basename. File/collection/date
Undo is process-local, with up to 50 batches; restarting loses it.

## Platform behavior and validation

| Area | Contract / remaining native checks |
| --- | --- |
| Local paths | Native absolute paths, spaces/Unicode, case-sensitive directories and literal backslashes on macOS must work. No global separator replacement or assumed owner drive layout. |
| Cloud indexing | Never hydrate originals during scans/background warming. Windows can read online-only small JSON metadata; macOS requires known-local metadata unless explicitly opening media. First-run validation follows the same rule and checks unread metadata by managed filename/folder. |
| macOS locality | Foundation iCloud state, `SF_DATALESS` and provider xattrs fail closed when locality is unknown. Explicit open/export/deletion can request an original/paired metadata. |
| Windows shell previews | Use shell thumbnails only for appropriate `RECALL_ON_DATA_ACCESS` placeholders. `RECALL_ON_OPEN` alone is not an online-only signal. |
| Thumbnails | Browser requests reuse cache/safe shell previews, then may download originals; include offscreen prefetch in user warnings. Background callers do not download. |
| Videos | Real FFmpeg fixtures validate portable behavior. Safari/device-specific HEVC/HDR and hardware decoder behavior need native browser checks. |
| Trash/providers/volumes | Mocked adapters do not prove native Trash restoration or provider/removable-volume parity. Obtain approval before real tests with generated fixtures. |
| macOS app release | Native arm64 bundle/dependencies/Finder permissions, signing/notarization and minimum OS need native release qualification. No Intel package. |

Hugin installation is in [INSTALL.md](INSTALL.md#hugin-optional-panorama-creation). Discovery covers PATH,
standard app bundles and the community Homebrew prefix; all eight tools are required. The tap is not
an official installer and recipes can change. Diagnose native build failures against its current
documentation.

## Testing

Install source dependencies as described in [Run from source](#run-from-source). Run the smallest
relevant tests from the repository root:

```text
python -m unittest test_media_metadata test_library test_library_layout test_collection_store test_server test_imports test_import_foundations test_import_service test_launcher test_release test_rotate test_recycle test_platform
node --experimental-vm-modules --test frontend.test.cjs
```

CI runs Windows/macOS tests with FFmpeg/ffprobe. Mock native Trash/provider boundaries, not all internal
collaborators. Prefer generated-media integration tests through config/service/HTTP contracts, pure
decision tests for hard branches, and a small set of native/package checks.
Trim timing fixtures disable B-frames to keep copy boundaries consistent across encoder builds;
production copy verification and re-encoding fallback remain enabled.

Use disposable generated/copied fixtures, an isolated config and non-synced scratch; never a real
photo library for validation. The default tests skip the real Recycle Bin test; the Windows hosted
CI job explicitly opts into it for a generated fixture. Only with approval, set
`MEDIAMONGOOSE_TEST_REAL_TRASH=1` for `python -m unittest test_recycle.RealBinTest` on Windows.
Windows server example after choosing a writable non-synced scratch location:

```powershell
python server.py --config "D:\temp\MediaMongoose-check\config.json" --port 0 --no-browser
```

Agree on a writable native scratch location elsewhere; do not assume D: exists. Stop only owned
servers. Do not stop a user's running viewer casually because its Undo state is lost.

## Building standalone packages

Follow the [package-mediamongoose skill](.github/skills/package-mediamongoose/SKILL.md) for complete
new-machine Windows/macOS commands, resource pitfalls and cleanup. Build natively with standard
CPython 3.13 or 3.14 plus Tcl/Tk, in a dedicated environment:

```powershell
python -m venv "D:\temp\MediaMongoose-build-env"
& "D:\temp\MediaMongoose-build-env\Scripts\python.exe" -m pip install --only-binary=:all: -r requirements-build.txt
& "D:\temp\MediaMongoose-build-env\Scripts\python.exe" -m pip check
& "D:\temp\MediaMongoose-build-env\Scripts\python.exe" build_app.py --verify
```

Examples assume an agreed non-synced scratch path; use native equivalents on macOS. Requirements and
[constraints](constraints-build.txt) are pinned. The builder refuses mismatched versions, wrong
architecture, and nonempty or existing custom work/output paths.
Build intermediates and smoke reports go under `build/<target>`; final deliverables go under
`package/<target>`. The target is `windows-x64` or `macos-arm64`, and both trees are ignored
by Git. These default trees are builder-owned: each build clears `build/<target>` first and
replaces all of `package/<target>` only after PyInstaller succeeds, so one package remains.
Use `--work-dir PATH` and `--dist-dir PATH` to select other locations, for example
to preserve a previous build or keep artifacts outside a synced checkout.
Custom paths are never cleared: the work directory must be empty and outputs must not exist.
Do not manually assemble a basic PyInstaller command: native HEIF libraries, geocoding data/dynamic
SciPy imports, Tcl/Tk ZIP resources, browser assets, `logo.png` and helper imports need collection.
The builder also generates the app icon (`.icns` on macOS, `.ico` on Windows) from a fixed
mongoose-head crop of `logo.png` (`ICON_CROP` in `build_app.py`); no separate icon file is committed.

Outputs are a directory/app, versioned ZIP, SHA-256 checksum, dependency inventory and notices.
The pinned build-only Markdown dependency renders `README.md`, `INSTALL.md` and `DEVELOPER.md`
into styled HTML under the build `docs` directory, then bundles them under the app's `docs` resources.
Info opens those local pages in frozen apps; source runs open GitHub documentation. Guide-to-guide
links stay offline, heading anchors/tables/code are rendered, and other relative repository links
point to the app version's GitHub tag. Missing guides or browser failures are reported explicitly.
The extracted-ZIP check compares all three generated pages with the packaged copies.
No FFmpeg/Hugin, configs, media or jobs are bundled. Inventory records Python; separately pin/record
its native Tcl/Tk version for repeatable release inputs. Do not claim byte-identical signed builds.
`--verify` checks the ZIP checksum, extracts into fresh build scratch, compares the packaged logo,
static assets, license, rendered documentation and dependency inventory with the checkout, and runs that extracted app's
frozen smoke check with a 120-second timeout. macOS extraction uses native `ditto` to preserve the
bundle. A successful check writes a versioned `.smoke-report.json` under the build directory,
binding the result to that archive's SHA-256. Reports are CI diagnostics, never consumer package
contents or release assets. A failure prevents CI from uploading a successful package artifact.
Viewer startup retains a 30-second smoke deadline. On timeout, the report identifies the viewer's
state and captures its startup worker's Python stack, without local-variable values. Use this native
diagnostic to identify the blocking operation; do not skip the check or assume expected negative-test
tracebacks are the failure. A passing source-test job does not prove the frozen smoke check passes.
For Windows, the verified extraction at `build/windows-x64/zip-check` also receives the dependency
inventory and a `.files.sha256` manifest covering the app files and inventory. CI uploads this tree
directly so GitHub's artifact ZIP has the app folder at its root, without a nested app ZIP.
This manifest checks extracted files, not GitHub's outer artifact ZIP. Canonical release ZIPs retain
their separate `.zip.sha256` checksums. macOS artifacts retain the native ZIP to preserve bundle
symlinks and executable permissions; never upload the raw `.app` with `upload-artifact`.

To check an already-built **frozen executable** separately, use a new absolute report path:

```powershell
$dist = Join-Path $PWD 'package\windows-x64'
$report = Join-Path $PWD 'build\windows-x64\smoke-report.json'
$exe = Join-Path $dist 'MediaMongoose\MediaMongoose.exe'
$process = Start-Process $exe -ArgumentList @("--smoke-test", "`"$report`"") -PassThru -Wait
$result = Get-Content -LiteralPath $report -Raw | ConvertFrom-Json
if ($process.ExitCode -ne 0 -or $result.success -ne $true -or $result.frozen -ne $true) {
    throw "Frozen smoke test failed"
}
```

On macOS use `package/macos-arm64/MediaMongoose.app/Contents/MacOS/MediaMongoose --smoke-test <absolute report path>`.
The isolated frozen check starts and closes the native Tcl/Tk splash and covers single-instance
activation, simultaneous viewers, the setup endpoint/assets, logo, HEIF, offline geocoding and
complete shutdown of both viewers. It never opens the real config/library. Also verify the actual ZIP
checksum/current assets. macOS ZIP creation uses `ditto` to preserve `.app` structure/signatures.

### ZIP prerelease workflow

The [package workflow](.github/workflows/package.yml) runs the reusable Windows/macOS source-test
workflow for the exact checkout, then builds both native targets with pinned packaging dependencies.
Consumer artifacts contain the verified app, checksums and dependency inventory. Archive-bound smoke
reports are uploaded separately as `MediaMongoose-<target>-smoke-diagnostics`, including available
reports on failure. Tag builds also retain the canonical Windows ZIP in a separate
`MediaMongoose-windows-x64-release-inputs` artifact for the release job.

- **Validate without releasing:** run **Package unsigned previews** manually on a branch with
  **create_draft** left false. Download the two unsigned artifacts from the successful run.
- **Prepare a prerelease:** update the literal `VERSION` in `launcher.py`, commit it, and push a tag
  exactly matching `v<VERSION>` (for example `v0.1.2`). The tag push runs tests and both package jobs.
  Alternatively, manually run the workflow on that existing tag with **create_draft** true.
  A mismatched tag or a draft request on a branch fails before tests/builds.
- **Review and publish:** only after both native packages pass, the final job creates one **draft,
  prerelease** GitHub Release with both ZIPs and their checksums and inventories, without smoke reports.
  Check release notes and perform native end-user qualification before manually publishing.
  The tag must still point at the tested commit. Existing releases/assets are never overwritten.
  A failed test/build blocks draft creation. An upload failure can leave an incomplete draft: inspect
  and remove it before retrying. Use a new version/tag if source changes are needed; do not move tags.

The repository must permit Actions and the release job's `contents: write` token. Dispatching requires
workflow access; creating/pushing tags requires repository write access. Builds/tests have only
`contents: read`. Nothing automatically publishes a draft or marks an unsigned preview as trusted.
Native Mac Finder/Trash/provider/Safari/permissions checks, Developer ID/notarization and Windows
public code signing remain release gates. Never bypass OS untrusted-software warnings.

#### Release helper

From the repository root, with all intended changes committed on `main`:

```powershell
python release.py patch
# Or: python release.py minor
# Or: python release.py major
```

The argument chooses the **next development version**, not the version being released. For a current
`VERSION = "0.1.1"`, all three commands release `v0.1.1`; patch then advances `main` to `0.1.2`,
minor to `0.2.0`, and major to `1.0.0`. `main` is accepted as an alias for `major`.
The script reads the current literal version from `launcher.py`, fetches the configured upstream,
and rejects dirty/non-main checkouts, an upstream other than remote `main`, a behind branch, or an
existing version tag. It does not stage or commit pending user changes, rebase, force-push, or move tags.
Checkout identity resolves both paths, accepting equivalent Windows short paths/junctions and macOS
directory aliases without accepting a different repository root.

An annotated current-version tag and any already-committed local `main` changes are pushed together
atomically. Only after that succeeds does the script update just `launcher.py`, commit the development
version bump, and push `main` again. The tag remains on the released code, not the version-bump commit.
Git hooks and signing configuration are respected. Authentication must already be available.
The script does not wait for CI or publish the resulting draft; review both native jobs and publish
manually as described above.

If a push or hook fails, read the reported state before retrying. A failed atomic push retains the local
tag: inspect the remote and retry the push manually if appropriate. If the release push succeeded but
the bump/second push failed, the release tag is already live; finish the bump or retry its push manually
after checking `git status` and `git log`. Do not rerun the release command for that version or delete/move
an already-pushed tag to work around a failure.

### Signing prerequisites

Signing a ZIP with a detached signature can authenticate a download, but does not make Windows or
macOS trust the app inside. SHA-256 checksum files detect changes; they are not publisher signatures.
For native OS trust, sign the app before producing its final archive:

- **Windows:** obtain a publicly trusted code-signing identity through a certificate provider or
  eligible managed signing service. Complete its identity validation and keep private keys in the
  provider's supported hardware/cloud custody, not the repository. Add a protected CI signing step
  for the app's executable and other project-owned PE binaries, with a trusted timestamp, then verify
  Authenticode signatures before archiving. Signing identifies the publisher but does not guarantee
  immediate SmartScreen reputation or eliminate every warning.
- **macOS:** enroll in the Apple Developer Program and obtain a Developer ID Application certificate.
  Securely provision the certificate/private key and notarization credentials to a protected native
  Mac job. Sign nested code and the `.app` with the required hardened-runtime settings and tested
  entitlements; submit an archive using `notarytool`, wait for acceptance, staple the ticket to the
  app (not the ZIP), then recreate the final ZIP with `ditto`. Verify signing, notarization/Gatekeeper,
  and the final extracted app on macOS.

Both require protected release credentials, restricted workflow access, signature verification,
fresh checksums after signing/stapling, and smoke tests of the final signed ZIP. Update unsigned
filenames and dependency-inventory signing claims only when real signing is implemented. No signing
credentials or signing/notarization steps are currently configured.

## Maintenance utilities

These operations are not ordinary setup/import steps. Review a dry run, back up exact metadata and
obtain approval for the specific data operation. Stop viewers before applying date cleanup.

### Capture-date cleanup

```powershell
python normalize_dates.py --plan "D:\temp\dates.json"
# --config PATH selects another config; --root PATH targets a copied media tree.
python normalize_dates.py --plan "D:\temp\dates.json" --apply --backup-dir "D:\temp\date-backup"
```

Plans/backups must be new paths outside media roots and synced storage. Read only known-local
media/metadata; no original bytes, config or collections are rewritten. Plan paired moves first.
Preflight/recheck hashes, destinations and decisions before apply; keep byte backups/journal.
Failures attempt rollback and retain explicit recovery errors. Bounded permission retries proceed
only after verified rollback. Replan after changed data/partial recovery.

`--refresh` reconsiders unresolved entries and saves the previous plan as `.before-refresh`;
it does not apply changes or revisit protected/leave-as-is decisions. The shared capture rules above
protect manual dates, large legacy differences and GPS-only unknown zones.

### Location cleanup and thumbnail warming

```powershell
python normalize_locations.py
python normalize_locations.py --apply --backup-dir "D:\temp\location-backup"
python warm_thumbnails.py
```

Location cleanup reads existing metadata, not media. Only changed metadata is written with exact
backups under `<root number>\<relative path>`; custom place names survive. Use `--config PATH`
where needed and Rescan/reload details afterward. Thumbnail warming creates both grid sizes for
local originals only and skips unsafe cloud reads; it can be stopped/repeated.

## Apple Photos export

Standard Import exports a Photos library directly; see [Apple Photos sources](#apple-photos-sources).
The independent [Apple Photos exporter](iPhotoExport/README.md) remains for maintaining a separate,
incrementally updated export folder that can also be imported.
Preserve its tracked filenames and `.osxphotos_export.db`; never reorganize the tracked
export or delete its database to fix duplicates. Import copies without changing that source.
