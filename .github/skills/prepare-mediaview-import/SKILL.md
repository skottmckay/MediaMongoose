---
name: prepare-mediaview-import
description: Safely use or extend MediaMongoose managed Import, preserving capture dates, provenance, IDs, collection membership and recovery data.
---

# Managed Import in MediaMongoose

Use the app's **Import** in the Standard grid for supported source directories.

Read:

- [User Import workflow](../../../README.md#import-photos-and-videos).
- [Installation and first run](../../../INSTALL.md#first-run-library-setup).
- [Implementation contracts](../../../DEVELOPER.md#managed-import).
- [Agent safety instructions](../../../AGENTS.md).

## Establish scope before data operations

Confirm the source directory, destination library and user's approval to copy/import that data.
Do not perform a real import merely to validate code, infer the user's drive layout or download
cloud-only media without approval. Use generated/disposable copies for development.

The config contains one absolute `root`, with `Media` and `Collections` children. No `roots` array
or configurable `collections_dir` exists. Standard first run accepts an empty root or a conforming
managed library, never an arbitrary unorganized source. Startup does not rewrite existing configs.

Default config locations:

- Windows: `%LOCALAPPDATA%\MediaMongoose\config.json`.
- macOS: `~/Library/Application Support/MediaMongoose/config.json`.

Identify any actual `--config` override before acting. Import always targets `<root>\Media`,
not the current curated collection. Do not add a source directory as another root.

Preview uses an arbitrary folder, ignoring Standard config. It permits viewing/read-only inspection,
deletion and deletion Undo only. It cannot import, edit metadata/media or create collections.
It does not create sidecars or assign IDs, and deletion still affects real files.

## Use the managed workflow

1. Select **Import** in Standard; it is available in an empty library too.
2. Enter the absolute source directory and **Scan source**. Preflight reads directory information,
   not original contents. Review supported/unsupported files, bytes, cloud-only inputs and free space.
   Sources cannot overlap the library or app-data/cache directories; linked entries are not imported.
3. Confirm **Copy to library**. Enable downloading cloud-source media/metadata only with approval;
   otherwise cloud-only inputs are skipped. Sources remain unchanged. Converted originals are not
   archived inside the managed library.
4. If duplicates exist, publication pauses. Show the first pair and obtain one **Prefer existing**
   or **Prefer incoming** choice for the whole batch. Missing values survive either preference;
   zero/false remain real values. Tags/people form a stable union and coordinates stay a whole object.
5. The separate **Apply resolved capture dates** checkbox is one batch opt-in, not a per-file prompt.
   It does not derive from descriptive preference. Existing manual dates stay protected; report
   protected large differences and moves that would break track-archive references.
6. Review imported/merged/already-imported/skipped/needs-review/failed counts and individual issues.
   Uncertain dates, risky conversions, ambiguous identities and collisions are not silently accepted.
7. Closing progress leaves the job running. Cancel stops at a safe item boundary and keeps completed
   commits; it is not full-batch Undo. After restart use Resume to recover the pending pair first.

Import does not recreate source albums, restore deleted members or add imports to an open curated
collection. Any separately requested membership migration needs its own approved mapping.

## Preserve implementation invariants

- Managed media/metadata form one strict pair:

  ```text
  <root>\Media\YYYY\MM\YYYYMMDD-HHMMSS.<id>.<lowercase extension>
  <root>\Media\YYYY\MM\YYYYMMDD-HHMMSS.<id>.json
  ```

- Use the capture-local clock once for dates and paths. Keep `.jpeg` versus `.jpg`, lowercasing
  only the extension. Never append collision suffixes, change IDs to evade conflicts or overwrite
  another pair. Ambiguous source metadata ownership needs review.
- Preserve established IDs and ID-based collection membership. Generate a missing ID from the
  stored media representation; retain original bytes' full digest as provenance after conversion.
- Exact duplicate proof requires current full digests. Filenames, sizes, short IDs, timestamps,
  coordinates or camera models only suggest candidates. Resized/edited photos are not perceptual
  duplicates. Do not hide Live Photo video merely because a still exists.
- Whole-video conversion matching additionally needs evidence bound to the verified current output.
  `converted_from` alone is not proof; a trim and its complete original remain distinct.
- Preserve EXIF `OffsetTimeOriginal`/offset-bearing QuickTime capture values. Unknown zones remain
  unknown; do not infer them from the host or GPS alone. Agreeing QuickTime/Apple capture instants
  can override later container creation evidence; conflicting provider records need review.
- Manual dates stay authoritative; apply existing-date protections and strict threshold boundaries
  through the shared resolver. Filename/folder/mtime guesses are not authoritative capture times.
  Do not silently relabel inferred metadata `manual` or strip evidence to force an import.
- Version-one provenance uses `import_info`, including source path, frozen UTC batch event time,
  original digest and bounded provider metadata. Apple Photos records use `source: "iphoto"`.
  Adapt legacy source fields into records without rewriting sources or inventing missing history.
- Preserve useful description, tags, people, place/location, comments/custom values and technical
  transformation records. `date_history` records actual date changes; version-one output does not
  recreate top-level `previous_names` or source-specific fields.
- Resolve capture evidence before conversion. Reuse checked duration, codecs, capture date/place
  and full decode. Managed conversions risking HDR/Dolby Vision, extra tracks or archive references
  are reported for review; do not bypass those guards.

For code changes, reuse [capture_dates.py](../../../capture_dates.py),
[import_metadata.py](../../../import_metadata.py) and [import_service.py](../../../import_service.py).
Do not implement HTTP Import by writing JSON/media manually.
Normal API clients must discover the session token and use the persisted job protocol documented in
[DEVELOPER.md](../../../DEVELOPER.md#http-api), including Host/origin/`X-Viewer` protections.

## Recovery and completion

Keep `<app_dir>\imports`, per-row before-images, pending transactions and destination-ownership records.
They are user recovery data, not scratch or conversion cache. A job owned by another configuration
must be recovered through that config; never delete ownership/journal files to bypass a conflict.
The lock is local, not distributed across computers/cloud-sync clients.

Recheck source/target evidence before publication. Recover verified committed pairs or roll back
unfinished owned output; preserve external edits and report uncertain ownership. Freeze/reuse the
event time and completed rows so resume does not append duplicate provenance or repeat merges.
Retry a view refresh after a lost response, not the potentially committed write.

Report actual paths, counts, issues, conversions, retained originals and verification results.
Use approved native disposable-fixture checks for cloud/Trash behavior; mocks do not establish parity.
Stop only owned helpers. Source cleanup is separate and requires explicit approval.

## Apple Photos export sources

Standard Import accepts a `.photoslibrary` package directly on macOS when `osxphotos` is installed:
it exports into job-owned staging, then imports it as an ordinary source and deletes the staging
when the job ends. Choose the library itself, never a folder inside it, and never browse its
internal files as media. Exporting a real library needs the same approval as importing it.

The independent [Apple Photos exporter](../../../iPhotoExport/README.md) can provide source files.
Preserve its tracked filenames and `.osxphotos_export.db`; never reorganize the tracked export or
delete its database to work around duplicates. Import copies from it without changing the source.
