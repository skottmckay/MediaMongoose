---
name: prepare-mediaview-import
description: Prepare new photos and videos for MediaView (MediaViewer), preserving capture dates, metadata and collection IDs; then ask whether to add the prepared location to config.json or merge it into the global collection.
---

# Prepare photos and videos for MediaView

Use this skill when importing external media, preparing a new library root, or merging another
photo/video source into the global collection. Prepare and verify the batch first, then let the
user choose:

1. Keep it at its prepared location and add that location to the viewer's `config.json`.
2. Merge it into the global collection selected from the active config.

Do not silently choose a destination, rewrite the config, or delete source files.

## Handoff to another installation

Read [viewer setup](../../../README.md) and its
[sample config](../../../config.example.json) first; this skill prepares/imports media, not the
application itself, and an arbitrary folder can be browsed without preparation. Read the recipient's active
config and confirm their global destination; no root name or media path is predefined. Commands below are
PowerShell/Windows examples: replace example paths with approved locations and use native paths on macOS.
Consult the viewer README for current platform limitations, especially cloud-provider availability and
safe previews. Do not treat an unverified provider state as permission to probe or hash originals.

## Existing setup

Commands below run from the repository root in PowerShell. Use Windows paths and quote paths
containing spaces. Read the relevant scripts before executing them and use approved paths
from the active config rather than assuming a library location.

- Viewer: [README.md](../../../README.md),
  [server.py](../../../server.py), [config.py](../../../config.py).
- Default active config: `%LOCALAPPDATA%\MediaViewer\config.json`, outside the repository.
  `--config PATH` selects another config; identify which config the user's viewer actually uses.
  On macOS the current default is `~/Library/Application Support/MediaViewer/config.json`.
  A missing config can be created with
  `python .\server.py --default-directory "<existing media directory>"`; that exact directory
  becomes the root, and collections default to `<config directory>\collections`.
  An existing config is never rewritten.
- Re-read the active config each time and ask which root is the global import destination if unclear.
  Root names are display labels, not extra directories; renaming a root changes viewer item keys and
  index-cache keys (`<root name>\<rel>`), but not media IDs or collections.
  Existing roots may already contain merged sources; do not recreate old roots or reimport exports.
  `saved:<folder>` collections can reference
  the retained originals rather than duplicate trip exports.
  A configured root may live inside cloud storage and become online-only after upload.
  Do not hash/probe online-only files without approval to download them.
- Apple Photos metadata is labelled `iphoto` (not `icloud`, which is only the storage service):
  the `iphoto`/`iphoto_assets`/`iphoto_asset_uuids` sidecar fields and `date_source`/
  `location.source` value `"iphoto"`. Use that label for future Apple Photos imports.
- Index, thumbnail and playback-conversion caches live beside the config, not in the media tree.
- The viewer recursively indexes roots and combines them into one capture-date-sorted list,
  with root name and path as tie-breakers. It does not require an organized folder layout.
- Live Photo stills and videos remain separate items: do not hide or discard a matching MOV just
  because a still image exists.

## Requirements and invariants

### Layout and capture dates

The global collection uses normalized names, each with a sidecar:

```text
<configured global root>\<YYYY>\<MM>\<YYYYMMDD-HHMMSS>.<id>.<lowercase ext>
<configured global root>\<YYYY>\<MM>\<YYYYMMDD-HHMMSS>.<id>.json
```

Example: `2005\12\20051201-174900.120511261.jpg` with `20051201-174900.120511261.json`.
The timestamp is the sidecar's `date_taken`; the ID is the sidecar `id` (16 hex digits, or a
legacy numeric Flickr ID). Keep `.jpeg` versus `.jpg`; only lowercase the extension. Every
former basename goes in the sidecar's append-only `previous_names` list, so source text
such as Flickr's `img_4693jpg_120511261_o` is retained in metadata rather than the filename.

A prepared batch, before merging, uses
`<prepared root>\<YYYY>\<MM>\<YYYYMMDD-HHMMSS>.<original stem>.<ext>` (the planner's output,
e.g. `2005\12\20051217-205932.IMG_1234.jpg` with an optional `20051217-205932.IMG_1234.json`).
Months are two digits. Prefix once, not on every import. Set organized media and sidecar
modified times to `date_taken`; do not rewrite the embedded EXIF just to rename or relocate
a photo.

For a root kept in place, existing names/layout can remain. In particular, Camera Roll photos
do not need timestamp prefixes or sidecars for every file.

Prefer embedded EXIF `DateTimeOriginal` for images and the video's capture/creation tags.
Use the existing date helpers, not filesystem copy time or upload time:

- [media_metadata.py](../../../media_metadata.py): shared metadata/date, EXIF/GPS and probe
  helpers, including `resolve_video_time` and `dest_names`.
- [library.py](../../../library.py): `derive_date`, `date_from_name`.
- [repo_modules.py](../../../repo_modules.py) bridges the root metadata module and `iphoto` helpers.
- `date_taken` preserves a known capture offset; timezone-free means an unknown local clock.
  Display, grouping and organized filenames use that clock, never the current machine's timezone.
- `YYYYMMDD_HHMMSSmmm_iOS` filenames are UTC; the viewer retains UTC until a capture timezone is established.
- EXIF `OffsetTimeOriginal` and Apple `com.apple.quicktime.creationdate` preserve capture offsets. Older camera
  `creation_time` values can be local despite a `Z` marker. The repository deliberately treats
  those as wall-clock unless a confirmed override says otherwise. Do not apply a blanket
  timezone shift.
- For existing sidecars, use [normalize_dates.py](../../../normalize_dates.py) to create a reviewed dry-run plan.
  Explicit manual dates are authoritative. Preserve and flag legacy differences greater than 48 hours; do not
  label that heuristic as proven user confirmation. Conflicting or GPS-only timezone evidence requires review.
  Apply only after scratch-copy tests and approval, with new non-synced plan/backup locations and the viewer stopped.

The viewer can fall back to filenames, year/month folders and mtime, but these are not proof of
a capture date. The generic merge planner skips undated files unless given a date override.
Report missing/suspicious dates and obtain a decision; do not discard all PNGs/screenshots or
infer trip dates/titles from folder names without approval. Keep provenance in `source_paths`.
Do not add `date_uploaded`.

### Formats and playback

The viewer currently indexes images `.jpg`, `.jpeg`, `.png`, `.gif`, `.heic` and videos
`.mov`, `.mp4`, `.m4v`, `.avi` (case-insensitive). Unsupported files need an explicit disposition.
AppleDouble files beginning `._`, thumbnail caches and export databases are not media.

**Convert only videos that need it, not every MOV/AVI by extension.**
Use [iphoto\video_convert.py](../../../iphoto/video_convert.py):

- `.mp4`, `.mov`, `.m4v` with H.264 or HEVC and AAC/MP3/no audio are kept unchanged.
- HEVC requires browser support; Edge on Windows can support it, while the VS Code browser
  may require the viewer's cached H.264 fallback. Do not promise zero cache conversions.
- Other containers/codecs (e.g. Motion-JPEG AVI/MOV, PCM audio) become `.mp4`.
  H.264/HEVC video is copied when possible, with audio converted to AAC; other video becomes
  H.264, CRF 18, preset slow, with AAC audio.
- The helper preserves the capture time/location tags and verifies codecs, duration
  (within the greater of 0.5 seconds or 2%), date/place and a complete error-free decode before
  publishing the temporary output. Unsupported extra Apple data tracks are dropped.
- Check actual media format, not only the export extension or Photos asset type. Edited
  Live Photo animations can be exported with `.jpeg` names while containing QuickTime video.
  Confirm with ffprobe, then obtain approval to correct the extension and sidecar `file`/`type`,
  preserving bytes and ID. Do not extract an arbitrary frame and call it the selected still.
- iPhone MOVs may contain both Apple APAC spatial audio and a stereo AAC compatibility track,
  in either order. The viewer and import probe share compatible audio-track selection, so APAC
  is optional when AAC/MP3 is available. Conversions explicitly map that selected track and retain
  one AAC track, not spatial audio; unchanged originals retain all tracks. HEVC may still need a
  cached H.264 copy in a browser without HEVC support. Do not strip all audio or assume the first
  or last track is the only one.
- Existing policy is to retain the verified usable conversion in the library rather than a
  redundant unplayable original. The in-place `--apply` command sends originals to the
  Recycle Bin. Explain this and obtain authorization for the specific batch before using it.
  `copy_plan.py` instead copies/converts to a destination and leaves the external source alone.

### Sidecars, identity and collections

A sidecar normally replaces the media extension with `.json`. If two media files share a stem,
use `<full media filename>.json` to avoid ambiguity, and set `file` to the exact media basename.
Reuse `pick_sidecars`/`sidecar_describes` in
[library.py](../../../library.py).

For newly identified media, compute the full SHA-256 of the media file's bytes (not its sidecar)
with [iphoto\photo_id.py](../../../iphoto/photo_id.py), then use its first 16 lowercase hex digits
as the `id`. Run it from the repository root with
`python .\iphoto\photo_id.py "<media file path>"`; for multiple files, pass each path as an
argument. In Python, use `photo_id(file_digest(path))` from that module. The viewer's
`library.Index.build_sidecar` uses the same method when it creates a sidecar.

Copying, renaming, moving or changing a file's modified time does not change its ID. Re-saving,
resizing, converting or stripping metadata changes the bytes and therefore produces a different
ID. Compare **full** digests to prove duplicates, not names, sizes or short IDs.

Existing sidecar IDs take precedence. Flickr can have legacy Flickr IDs; preserve them.
Do not rehash an existing identity after conversion, rotation or moving. Collections are JSON
files of media IDs, not paths, and depend on that stability. Identical bytes can share an ID,
but differently encoded/edited copies are not automatically the same photo.

Outside the global collection, sidecars are optional until they add meaningful metadata or stable
identity is needed: location, description, tags, an approved date override, collection
membership, or conversion provenance. Adding media to a collection/editing metadata in the viewer
creates a sidecar lazily. Global media always need one because their name contains the ID.
Preserve existing fields, including title, description, tags, people, comments,
`rotation`, `copied_from`, `original_date_taken`, `converted_from`, `trimmed_from` and `previous_names`.

An illustrative sidecar shape (derive the real ID and values, do not copy these literals):

```json
{
  "id": "0123456789abcdef",
  "title": "IMG_1234",
  "description": "",
  "type": "image",
  "file": "20051217-205932.0123456789abcdef.jpg",
  "date_taken": "2005-12-17T20:59:32",
  "date_source": "exif",
  "location": null,
  "source_paths": ["original-folder/IMG_1234.jpg"],
  "previous_names": ["20051217-205932.IMG_1234.jpg"]
}
```

Location is `{"lat": ..., "lon": ..., "source": ...}` when known. Preserve its provenance;
review `exif_assumed_nw` rather than blindly applying the helper's missing-hemisphere assumption
to a new source. Flickr geo fallback is opt-in, not authoritative by default.
`source_paths` use `/` inside JSON as the existing planner does; filesystem commands use `\`.
Conversions need `converted_from: {"file": "<original basename>", "sha256": "<full original digest>"}`
and must keep the original ID. Videos trimmed in the viewer keep the same ID: a `.mov`/`.mp4`/`.m4v`
is usually stream-copied in place under the same name (starting at the key frame up to 2 s before the
requested start), otherwise re-encoded to `<stem>.mp4`. Both record `trimmed_from: {"file", "sha256",
"start", "end"}` (seconds into the first original, `start` being where the kept part really begins; a
re-trim keeps that original), so a trimmed file's digest no longer matches its original. The metadata
editor cannot change identity/capture-date fields;
apply approved corrections through the import plan/sidecar, not the editor.

### Legacy albums and collection origins

The viewer reads Collections, not Flickr's `albums.json`. Preserve existing collection curation
rather than recreating every album in a raw export.
A collection's `source` (e.g. `flickr:album:<id>` or `saved:<folder>`) is provenance, not a media
path or a root lookup. Moving media does not require changing it.

If a duplicate is kept under another ID, remap affected collection `items`, keeping all other
fields and the `source` string unchanged. Verify that no collection gains missing members.
Existing missing members caused by earlier deletions are not an invitation to restore photos.

Archive the original `albums.json` outside the indexed media tree with the Flickr-to-global ID
map. A separate archival `albums.resolved.json` can project original membership onto the retained
IDs; it is not the live collection store and may still include IDs of previously deleted media.
Dedicated Flickr export/import commands, including `import_albums.py`, are intentionally excluded
from this repository. Preserve legacy IDs and provenance when handling already prepared media.

Global sidecars omit the obsolete per-photo `albums` and `flickr_ids` fields. Preserve the primary `id`
(including an existing Flickr ID); live membership belongs in Collections. Keep any historical album
membership and Flickr alias mappings needed for archival lookups outside the indexed media tree.
Do not reintroduce those two fields when merging import or duplicate metadata.

## Workflow

### 1. Inspect and establish scope

Identify the source, active config, intended prepared location, available disk space and source
metadata. Inventory media types, dates, existing sidecars, duplicates and cloud placeholders.
Keep per-batch plans/reports outside the repository and indexed media roots, using an approved
`<batch plan directory>`. Never overwrite an existing batch plan.

Do not hash/probe cloud-only files without authorization to download them. Match
`library.is_local`: `OFFLINE` (`0x1000`) or `RECALL_ON_DATA_ACCESS` (`0x400000`) means unavailable.
`RECALL_ON_OPEN` (`0x40000`) alone is **not** cloud-only; local files in the global library
can have it. The planner reads source bytes and does not skip placeholders automatically.

Use the existing Python environment. The dependencies are in
[requirements.txt](../../../requirements.txt); install only if missing:

```powershell
python -m pip install -r .\requirements.txt
Get-Command ffmpeg, ffprobe
```

`ffprobe` is mandatory for the generic planner; conversions also need `ffmpeg`. FFmpeg is not a pip package: if
either is missing, ask before installing it with `winget install --id Gyan.FFmpeg -e`; only processes started
afterwards see the updated PATH.

Choose the appropriate preparation path:

- **Raw, sidecar-free folders:** `iphoto\plan.py` and `copy_plan.py` also handle non-iPhoto
  folders. Follow the staged example below.
- **Already prepared files/existing sidecars:** preserve their names, IDs, dates and metadata.
  Use a reviewed file-pair mapping and existing helpers; do not feed them blindly through
  `plan.py`, which ignores input JSON and adds another timestamp prefix.
- **Flickr export:** dedicated Flickr preparation commands are intentionally excluded.
  For already prepared media, use the preservation path above, retaining legacy IDs and provenance.
- **Apple Photos/osxphotos export:** consult
  [iPhotoExport\README.md](../../../iPhotoExport/README.md). Preserve its export database and
  tracked filenames/layout; copy out for reorganization or conversion. Never move/rename
  tracked export files or delete `.osxphotos_export.db`, which would cause repeat exports.
  For a quiescent export database, use SQLite URI `mode=ro&immutable=1` and explicitly close the
  connection; `mode=ro` alone can still create WAL/SHM scratch files in a WAL-mode export.
  Do not use immutable reads while an export writer is active or when uncheckpointed WAL data
  must be included.

The generic planner supports JPEG/PNG/GIF and AVI/MOV/M4V/MP4/MPG, **not HEIC**.
Do not let an HEIC batch disappear into `unsupported_type`: use the viewer's HEIC-capable
metadata reader and a reviewed mapping instead. An already timestamped osxphotos export also
needs that preservation path rather than another prefix.

Some Canon CR2 files contain a full-resolution camera-rendered JPEG. With approval, extract
that JPEG rather than pretending to develop the RAW: verify TIFF compression 6, orientation,
StripOffsets/StripByteCounts, complete JPEG bytes and full dimensions. Preserve capture metadata
in a sidecar because the embedded JPEG may lack it. Compare duplicates using the extracted JPEG,
not Pillow's TIFF RGB rendering, which can interpret its colors differently. WebP can be converted
losslessly to PNG; compare decoded pixels. Whether to retain/archive originals is a user decision.
Existing source files remain untouched unless their removal was separately authorized.

### 2. Plan and prepare without touching originals

For a raw, sidecar-free batch:

```powershell
# Set this to the approved global root's path from the active config.
$globalRoot = Read-Host "Global library directory"
python .\iphoto\plan.py `
  --src "<source directory>" `
  --dest "<prepared directory>" `
  --flickr "$globalRoot" `
  --out "<batch plan directory>" `
  --sidecars needed
```

Review `report.txt`, `manifest.csv`, `skipped.csv` and `sample_sidecars.json`. Resolve every
plan error and account for every excluded file before copying.

Important limitations:

- `--flickr` is a historical name for **one** duplicate-reference tree. The example checks the
  global collection, not all configured roots. Independently compare full digests against the
  remaining relevant roots, plus original digests in existing `converted_from` and `trimmed_from`
  records (`plan.py` reads both for the reference tree's sidecars).
  Do not claim a complete dedupe merely because this command succeeded.
- `--sidecars needed` does **not** force a sidecar just for conversion. If any planned video
  conversion needs its identity/provenance retained, rerun with `--sidecars all`.
- The planner accepts an existing same-size media destination (and any existing converted
  destination) as a resume candidate. That is not an identity check. Use a new empty staging
  location; verify existing outputs against the approved plan before any resume.
- It does not merge preexisting source metadata or automatically dedupe every configured root.
  Use the preservation path when those requirements apply.

Approved date overrides go in `<out>\overrides.json`, keyed by normalized source-relative path:

```json
{
  "trip/IMG_1234.jpg": {
    "date_taken": "2005-12-17T20:59:32",
    "date_source": "inferred",
    "original_date_taken": "2005-12-17T19:59:32"
  },
  "trip/unwanted.jpg": {"skip": "user-approved exclusion"}
}
```

Record `original_date_taken` only if known. Do not fabricate it. Rebuild/review the plan after
changing overrides. Overrides for files already excluded by `--flickr` can be reported unused.
Only load trusted, locally generated `plan.pickle` files.

Inspect vendor filenames before accepting a year/month folder fallback: a filename may contain
a precise capture timestamp even when the enclosing month is wrong. Get approval for inferred
dates/timezones. For date-only corrections, record the limited precision rather than claiming
that midnight was the capture time. Apply a correction only to the identified files, not every
other photo in the same event folder.

After approval:

```powershell
python .\iphoto\copy_plan.py --out "<batch plan directory>" --verify-hash
```

This command **writes files without an `--apply` flag**. It verifies copied media against the
planned SHA-256; conversions use the converter's validation instead of matching original bytes.
Do not mark preparation complete if verification fails.

### 3. Validate preparation and ask for the destination

Inspect representative photos/videos, including each converted codec group, using an isolated
folder viewer:

```powershell
python .\server.py --folder "<prepared directory>"
```

Folder mode ignores the main config, defaults to port `8766`, and uses separate caches and
collections under `%LOCALAPPDATA%\MediaViewer\folder_cache\<tag>` and `folders\<tag>\collections`.
If the port is occupied, consult the README for supported configuration; do not stop another user's viewer.
Test thumbnails, whole-photo display, video picture/audio, capture dates and metadata.
Folder-mode collections do not automatically become main-library collections.

Present the verified counts, date range, excluded/duplicate files, conversions, and unresolved
decisions. Ask the user to choose **add this prepared location to config** or **merge into the approved
global root from the active config**, showing its actual path. If the user already explicitly chose, honor that choice.

### 4A. Keep the prepared location and add it to config

Ensure the location is permanent/available and writable when sidecars or viewer edits are
needed. If the prepared path was temporary, agree on its permanent location first.

Back up the active config and append one entry to its existing `roots` array:

```json
{"name": "New batch", "path": "<permanent prepared directory>"}
```

This is an entry, **not a replacement config**. Preserve all existing roots, `collections_dir`,
port and other settings. Root names must be unique ignoring case. Avoid duplicate or overlapping
root paths: the viewer indexes a file once per root and does not dedupe the all-media grid.
If an existing root already covers the location, no new entry is needed.
Parse/validate the edited JSON with `config.from_dict` before publishing it.

Restart the affected viewer to load changed roots; Rescan alone does not reload the config.
Use the user's actual config/port, not an assumed default. Confirm the new media are indexed.
Preserve or explicitly migrate any collections created during folder-mode validation, keeping
their IDs and avoiding collection-file collisions.

### 4B. Merge into the global collection

Re-read the active config and confirm the global destination's current path.
Keep `YYYY\MM` directly beneath that root, with no new source-specific top-level folder.

Build a final source-to-target mapping from the **prepared files**. Do not rerun the raw planner
on them: that can double-prefix names, lose sidecar fields and change converted-media IDs.
Recheck duplicates and collisions because the global library may have changed during preparation.
Target names use the normalized global form above: every imported file needs a sidecar with its
ID, the prepared basename is appended to `previous_names` and `file` is set to the new name.
Check both media and sidecar targets case-insensitively, including the shared
`<timestamp>.<id>` stem across extensions.

- Compare full digests against existing media, `converted_from.sha256` and `trimmed_from.sha256`.
  A renamed, converted or trimmed duplicate must not be imported again.
- Exact asset timestamps and camera models are candidate evidence, not sufficient proof by
  themselves. Verify picture/video content, or obtain a decision for edited crops, selected
  frames and trimmed videos. Distinct-looking photos can share a copied timestamp.
- Never overwrite different content, even with the same name/size. Resolve conflicts explicitly,
  using a deterministic suffix if needed; update sidecar `file` and its filename together.
- When dropping a duplicate with useful metadata or collection references, reconcile those
  explicitly. Do not lose tags or collection membership, or silently strand an old ID; conflicting identities
  require a reviewed mapping and any directly affected collection updates.
- Transfer media and their sidecars as pairs, preserving metadata, ID, rotation and capture mtime.
  Reuse `iphoto.copy_plan.copy_media(src, dest)` from
  [iphoto\copy_plan.py](../../../iphoto/copy_plan.py) for non-overwriting copies through temporary
  siblings, and [json_files.py](../../../json_files.py)'s `write_json` for sidecars.
  Check both destinations first: an existing media destination is not proof of identical content,
  and `write_json` is not a collision check or permission to replace an existing sidecar.
- Copy through temporary outputs and verify final SHA-256 against **prepared** media bytes.
  Verify sidecar content, `file`, date/mtime, exact added counts and collection resolution.
  Existing files elsewhere in the global tree must remain untouched.

The configured global root already covers these files; do not add the batch as another root.
Use Rescan for new media in an unchanged root (`POST /api/rescan`) and wait until
`GET /api/status` reports `state: "ready"` with no unexpected missing roots. Check the actual
added items/date range, not just a total count that could change through concurrent user edits.
Non-GET viewer API requests require the `X-Viewer: 1` header.
If a configured source root was moved into the global tree, update/remove only its obsolete
entry after verification and approval, preventing double indexing.
Restart to load changed roots, with approval: a live viewer's in-memory Undo history is cleared
on restart, although its Recycle Bin files remain.

Renaming media already in a root needs no restart: Rescan picks up the new paths. Thumbnail,
HEIC display and playback-conversion caches are keyed by path, size, mtime and sidecar rotation
(`media.Media._stamp`), so a rename orphans them; move existing entries to the new key or accept
regeneration. Undo after a rename restores a deleted file under its old name.

Source/staging cleanup is separate from importing. Delete only approved, verified redundant
files, using the Recycle Bin for originals where appropriate. Do not erase an osxphotos export,
its database, entire source trees or other batches.

## Finish

Report the chosen option, permanent media location, config changes (if any), media/sidecar counts,
duplicates/exclusions, conversions, validation results and any originals retained.
Optional: `python .\warm_thumbnails.py` (or `--config PATH`) prepares main-library thumbnails
for locally available files before OneDrive makes them online-only.

Stop only viewers/helpers started for this check. To remove that folder viewer's caches after it
stops, use `python .\server.py --folder "<prepared path>" --clean-cache`; this keeps its
collections. Never delete the main app directory or collection files as cache cleanup.
