# Standalone product plan

Status: implementation plan, revised 22 December 2026. The one-off local metadata/config migration
is complete, including single-root configuration and the MediaMongoose application-data location.
The Preview view/delete/Undo boundary and strict Standard onboarding are implemented.
Shared Import foundations, transactional import jobs and the Standard grid Import workflow are
implemented. The desktop launcher and Windows standalone preview are implemented and validated.
Native macOS packaging is configured; native execution, signing and notarization remain release gates.

## 1. Product contract

Keep the existing Python backend and browser UI. This does not need a frontend rewrite,
an Electron shell or a database-backed photo library. There is only one existing installation;
its migration is a standalone one-off, not a feature or permanent compatibility layer.

Confirmed scope:

- **Preview:** view an arbitrary folder, inspect metadata, delete media and undo deletions.
  No metadata editing, collections editing, date correction, rotation, trimming, panorama creation,
  export or import. Navigation, playback, thumbnails, date navigation and rescanning remain.
- **Standard:** first launch asks for the global collection directory and creates the initial
  configuration. Accept only an empty directory or a conforming managed library.
  Subsequent launches preserve existing functionality and configuration.
  Add Import to the grid toolbar, including when the library is empty.
- **Duplicates:** identical content and verified original/conversion relationships. Resized,
  re-encoded or edited images are not automatically merged. Similar capture dates, titles or
  coordinates are not sufficient evidence.
- Continue supporting **Windows x64 and macOS Apple Silicon**, with explicit platform-specific
  validation. No Mac Intel release is required.

"Global collection" means one managed library root containing `Media` and `Collections` directories,
not one of the curated collections stored as lists of IDs. There is no multi-root configuration.

## 2. Current implementation: reuse and gaps

| Area | Evidence | Required change |
| --- | --- | --- |
| Arbitrary-folder startup | [config.py](./config.py), [server.py](./server.py) | Implemented Preview restrictions, isolated caches and same-folder instance reuse. |
| First-run configuration | [config.py](./config.py) | Replace the roots array and independently configured collections path with one library root. Add strict layout validation and interactive onboarding. |
| UI/API policy | [application.py](./application.py), [server.py](./server.py), [static/app.js](./static/app.js), [static/single.js](./static/single.js) | Infer Preview from its launch context. Toolbar visibility alone will not block shortcuts or direct API requests. |
| Metadata UI | [application.py](./application.py), [static/panel.js](./static/panel.js) | The editor exposes almost every sidecar field and suggests discovered legacy fields. Introduce curated fields and separate provenance/technical details. |
| Date parsing | [media_metadata.py](./media_metadata.py) | Reuse offset-preserving EXIF/video parsing and capture-local clock helpers. |
| Date evidence reconciliation | [normalize_dates.py](./normalize_dates.py), [iphoto/plan.py](./iphoto/plan.py) | Cleanup has stronger reconciliation rules than import planning. Share evidence handling without treating the cleanup script as the import service. |
| Import preparation | [iphoto/plan.py](./iphoto/plan.py), [iphoto/copy_plan.py](./iphoto/copy_plan.py) | Reuse scanning, hashing, probes and conversion validation. Existing naming uses the original stem, not the global collection's timestamp + ID convention. |
| Duplicate metadata merge | [import_saved.py](./import_saved.py) | `sync_pair` unions tags and fills selected empty fields. It is not a general existing/incoming-preference merge engine. Historical global merge tooling is not present. |
| Duplicate references | [iphoto/plan.py](./iphoto/plan.py) | Existing reference matching can skip identical bytes or known converted/trimmed originals. It does not merge metadata into the global collection. Trimmed originals need a stricter product policy. |
| Video conversion | [iphoto/video_convert.py](./iphoto/video_convert.py), [media.py](./media.py), [programs.py](./programs.py) | Reuse playable checks, conversion and validation. Unify executable discovery: the import converter currently depends on PATH, whereas the viewer also searches macOS locations. |
| Stable identity and publication | [library.py](./library.py), [collection_store.py](./collection_store.py), [application.py](./application.py) | Preserve sidecar IDs and ID-based memberships. Reuse mutation coordination and checked publication patterns, adding durable import recovery. |
| Distribution | [requirements.txt](./requirements.txt), [repo_modules.py](./repo_modules.py), [CI](./.github/workflows/mediaview.yml) | Produce a standalone directory with a double-click executable/app; leave FFmpeg installation external for version one. Add the launcher after the functional work. |

Important: the existing date editor adapts to unstructured folders; not every edit inherently
requires year/month folders. Preview's narrower behavior is an intentional product restriction,
not just a fix to filename detection.

## 3. Modes, configuration and first run

### Preview

- Treat `--folder PATH` as Preview, preserving its existing CLI compatibility and cache isolation.
- Do not add a persisted `product_mode` setting or a separate legacy/product toggle. Standard is
  simply the normal behavior; Preview is determined by the arbitrary-folder launch context.
  Expose derived capabilities (or a Preview flag) to the UI, separately from its grid/single mode.
- Enforce capabilities in application workflows, before any file/sidecar/collection mutation.
  Return an explicit forbidden-operation response for disabled API operations.
- Apply the same capabilities to toolbar buttons, panel controls, shortcuts and action handlers.
  Replace "Edit metadata" with read-only metadata inspection; do not merely disable Save.
- Retain native Trash and current session-scoped deletion Undo. Preview must not create sidecars
  or assign IDs just to browse/delete. Existing media/sidecar pairs must still be handled together.
- Hide collection workflows in Preview but preserve existing folder-specific collection files.
  Do not remove them as part of this transition or cache cleanup.
- Import is unavailable in Preview, including direct API calls. Opening Standard separately from
  the eventual launcher does not give a Preview server access to the Standard library.
  Import is available only in Standard with a managed library root.
- Allow derived thumbnail/playback caches; "Preview" does not mean read-only because deletion
  is explicitly permitted. Opening cloud media can still download it, with current warnings.

### Standard onboarding

1. If valid new-format configuration exists, load it; do not re-prompt, reset paths or normalize media.
   Invalid configuration and an unavailable drive need distinct recovery screens, not first-run reset.
2. Otherwise start a minimal setup UI before constructing the normal indexed application.
3. Ask for the library root's absolute directory. Permit an empty directory, explicit creation of
   a new empty directory, or an already conforming managed library. Cancelling changes nothing.
4. Validate permissions and separation from application configuration/cache/scratch locations.
   For an empty root create `Media` and `Collections`. For an existing library verify the two
   child directories, year/month organization, timestamp-and-ID filenames, matching sidecars,
   capture dates and IDs, and collection JSON. Do not initialize a mixed/unstructured library.
   Reject nonconforming input with a diagnostic and direct the user to choose a new empty root
   and initialize it by importing the old folder. Preview can still browse the old folder.
5. Exclusively and atomically create the initial configuration, then start indexing and the normal UI.
   If another launch created it meanwhile, load that configuration rather than overwrite it.

Retain `--default-directory`, `--config`, `--port 0` and `--no-browser` for automation/source usage.
The existing noninteractive bootstrap should remain noninteractive.

For version one, both setup and Import can prompt with an absolute-path text field and validation.
A browser directory-upload control does not provide the native path needed by this local-copy workflow.
A native Browse adapter can be added to the launcher without changing the import service; do not
make a desktop-webview rewrite a prerequisite.

### Single-root configuration

Use `root`, an absolute path string. Remove `roots`, root display-name configuration,
`global_root` and `collections_dir` from the configuration file:

```json
{
  "root": "D:\\Pictures\\MyLibrary",
  "temp_dir": "D:\\temp",
  "port": 8765
}
```

```text
<root>\
  Media\
    YYYY\MM\YYYYMMDD-HHMMSS.<id>.<ext>
    YYYY\MM\YYYYMMDD-HHMMSS.<id>.json
  Collections\
    <collection>.json
```

The directory names are `Media` and `Collections` on both platforms, including case-sensitive
macOS volumes. Index only `Media`, not the containing root; derive the collection location.
Configuration/caches remain outside the library, now under `%LOCALAPPDATA%\MediaMongoose` or
`~/Library/Application Support/MediaMongoose`. The sole existing user has manually relocated
the application-data directory; no automatic old-directory search/migration is needed.

An unavailable configured library must fail explicitly, not create replacement folders at an
unintended mount point. Existing legacy configurations are handled by the one-off migration,
not a multi-root compatibility feature.

## 4. Grid Import

### User flow

1. Select **Import** in the Standard grid toolbar; enter the source directory.
2. Preflight recursively, showing supported files, unsupported/unreadable files, estimated space,
   cloud-only inputs and any conversion requirements. Exclude application-owned staging areas;
   reject source/destination overlap, including symlinks/junctions, to prevent self-import.
3. Show the destination and confirm **copy**, never move. Source media and sidecars remain unchanged.
   Cloud downloads need explicit approval; preflight must not silently hydrate an entire library.
4. On the first duplicate, pause before applying any duplicate metadata merges. Show the existing
   and incoming records and ask which metadata to prefer, explaining missing-value preservation.
   Apply that choice to the **whole import batch**, not every file or field. If there are no
   duplicates, do not ask. A cancelled preference prompt must not commit duplicate merges.
   Include a single batch summary/choice for managed date relocations when applicable; never
   require confirmation for each conflicting file.
5. Show progress through scanning, hashing, date resolution, conversion, copying and merging.
   Keep the viewer responsive. Support cancellation between safe commit points.
6. Report imported, duplicate/merged, already imported, skipped, needs-review and failed counts
   separately, with actionable file-specific errors. Refresh the grid and collection summaries
   without overriding navigation performed while the job was running.

Import always targets `<root>\\Media`, even if a curated collection is open. Do not silently add
imports to that curated collection or recreate historical album memberships.

Start with the currently supported media types; report other formats instead of quietly ignoring
them. RAW, Live Photo pairing and perceptual duplicate detection are separate future scope.

### Service boundaries

Add a small import service, called by the application layer, with:

- A read-only planner: source media + recognized sidecars + destination inventory -> candidate plan.
- Pure date-evidence, destination-naming and metadata-merge operations.
- An executor: verify/copy/convert, publish pairs, merge duplicate metadata and update the index.
- A persistent job record and a polling API for progress, first-duplicate preference and cancellation.

Use one active import writer per destination initially. Do expensive probing/conversion outside
the index mutation lock, then revalidate snapshots and hold the existing mutation coordination only
for short commits. Add cross-process destination ownership so two Standard instances cannot publish
the same import concurrently. External file/sidecar edits must invalidate stale commits.

Do not invoke the historical preparation CLI as an opaque subprocess from an HTTP request.
Extract reusable operations while keeping those standalone tools usable.

### Managed destination and identity

```text
<root>\Media\<YYYY>\<MM>\<YYYYMMDD-HHMMSS>.<id>.<lowercase extension>
<root>\Media\<YYYY>\<MM>\<YYYYMMDD-HHMMSS>.<id>.json
```

- Resolve the capture date once and use its capture-local clock consistently for metadata and paths.
- Preserve existing valid source sidecar IDs; generate an ID only when one is absent.
  Keep the canonical existing ID when merging a duplicate. IDs are stable identity, not a promise
  that edited/rotated/trimmed bytes still hash to that ID.
- Use full SHA-256 for exact duplicate verification; the existing shortened content ID, filename,
  timestamp and file size are not sufficient proof. Size can narrow hash candidates.
- A verified whole-video conversion relationship can match an incoming original without adding
  a second managed item. Keep the original digest and conversion relationship.
- Do **not** treat `trimmed_from` as proof that the full original is redundant. A trim is a distinct
  retained version; preserve both unless the user explicitly chooses otherwise.
- Match across both existing destination files and the current batch, regardless of timestamp/path.
  Preserve every distinct source provenance entry when one managed item represents multiple inputs.
- Detect conflicting legacy IDs, shortened-ID collisions, destination collisions and ambiguous
  sidecar ownership. Stop those items for review; never overwrite or merge on an ID alone.
- For large libraries, cache verified digest evidence with invalidation; do not hash/download every
  cloud-only destination on every import. Report candidates that cannot be safely verified.

### Capture-date contract

Share the evidence model behind the recent timestamp fixes, not just its date parsing:

- Preserve an explicit manual correction as authoritative by default.
- Read EXIF `DateTimeOriginal` together with `OffsetTimeOriginal`; never drop the offset.
- Prefer trustworthy offset-bearing capture evidence, then consistent local/UTC pairs or reliable
  source offsets. Preserve the recorded capture offset rather than infer one from GPS/current OS.
- For video, offset-bearing QuickTime capture metadata agreeing with Apple Photos capture UTC can
  override a conflicting export/conversion container creation timestamp. Record the ignored evidence.
- A timestamp without an offset remains an unknown-timezone local clock. A genuinely UTC source
  remains explicitly UTC. Display, folder placement and filenames must not vary with host/browser TZ.
- Retain the cleanup policy's evidence-qualified **under five minutes** tolerance, exact five-minute
  boundary and protection/review of large legacy disagreements. Do not make a blanket "close enough"
  rule that discards conflicting timezone evidence.
- For fresh files without reliable capture metadata, offer filename/folder/mtime as clearly marked
  approximate suggestions, or skip for review. Do not silently turn an uncertain fallback into an
  authoritative capture time. GPS-only unknown-timezone cases remain unchanged/reviewable.

The shared [capture-date policy](capture_dates.py) now contains the cleanup reconciliation rules,
and cleanup keeps a thin media-reading adapter. Fresh-import fallback policy remains distinct from
conservative cleanup of existing metadata. The historical preparation resolver keeps its existing
compatibility behavior and must not be used as an opaque managed-Import service.

If duplicate merges propose new capture dates, collect them into one batch summary before applying
them. Offer one decision for all eligible managed relocations: apply resolved dates/paths, or retain
existing capture dates/paths. This can share the first-duplicate preference dialog; it is not a
per-item prompt. Manual dates stay protected. Unresolved/unsafe cases are skipped with a report,
not presented as a stream of interactive questions. Use the paired move/history/rollback workflow,
not a sidecar-only date update. The managed library is structured from initialization onward.

### Merge semantics

| Field class | Rule |
| --- | --- |
| Descriptive scalar fields | If both have meaningful values, use the batch preference. If only one does, keep it regardless of preference. Do not concatenate titles/descriptions by default. |
| Tags and people | Stable union without duplicates; preserve existing order first. |
| Location | Choose a complete validated coordinate object, not latitude from one record and longitude from another. Preserve `place` independently. |
| Identity/path/type | Derived from the retained canonical item; never overwritten by the incoming sidecar. |
| Capture date | Date resolver and explicit date-review policy above, with history. |
| `import_info` | Append distinct source records regardless of preference. |
| `date_history` | Preserve both histories; record actual date changes and their reason/evidence. |
| Technical transformation fields | Preserve canonical rotation, trim, conversion and panorama relationships; not generic scalar conflicts. |
| Unknown/custom fields | Preserve one-sided values; apply scalar preference only for supported scalar shapes. Report incompatible structured values for review rather than silently dropping data. |

Define emptiness by field type: missing/null/blank text and empty collections are empty where
appropriate; numeric zero and boolean false are values. Reusing an interrupted job must not append
the same provenance/history records again. A new deliberate import may record a new import event.

### Video policy

Reuse conversion's codec/duration/date/location/decode checks, but distinguish stored imports from
disposable playback copies. Existing conversion can preserve H.264/HEVC video in MP4 and transcode
other codecs; HEVC is not universally browser-playable.

Recommended default: copy playable inputs unchanged; remux where sufficient; produce an H.264/AAC
MP4 when conversion is required for broad playback. Keep browser-specific playback fallback for
retained HEVC/HDR media and existing libraries. Do not silently flatten HDR/Dolby Vision or drop
meaningful tracks: identify those cases during preflight and require a supported policy/confirmation.

Resolve timestamps and record original hashes before conversion. Validate the output before
publication and assign a new bare input's identity consistently with the existing converted-output
convention; retain the pre-conversion identity as provenance. Preserve valid established sidecar IDs.
Report missing FFmpeg/tools as explicit import failures, never success with missing videos.

Leave originals untouched in the source directory. Do not archive originals inside the managed
library. Keep only the usable imported representation plus its sidecar/provenance. Keeping the
source is not an archival backup guarantee.

### Failure and recovery contract

Stage output outside the indexed media namespace, then publish with no-overwrite checks on the
destination filesystem. A media/sidecar pair is not an atomic filesystem operation: journal intent,
keep metadata before-images and recover/roll back interrupted pairs explicitly.

Persist job state, chosen preference, committed items and recovery information outside disposable
caches. On restart offer recovery/resume and revalidate source/destination evidence. Cancellation
keeps completed items, cleans only owned partial output and reports exactly what was committed.
Per-item failures should not be disguised as an entirely successful batch.

Import recovery is separate from the current in-memory deletion Undo. Do not promise full-batch
Import Undo without implementing durable reversal of both new copies and duplicate metadata merges.

## 5. Metadata proposal

Separate the default editor, read-only identity and expandable provenance. Optional values need not
be serialized as empty strings/arrays just to make a field visible.

| Group | Fields | UI/ownership |
| --- | --- | --- |
| Primary description | `title`, `description`, `place`, `location` | Default editable fields in Standard; read-only in Preview. `place` is human-readable text; `location` holds validated coordinates. |
| Useful optional description | `tags`, `people`, `event` | Keep supported, without forcing empty fields onto every item. |
| Identity and capture | `id`, `type`, `file`, `date_taken` | Display by default, read-only in generic editing. Date changes use the dedicated action. |
| Provenance | `import_info` | Expandable, read-only import records. Present in the default field model, not as a large JSON editor. |
| Date provenance | `date_source`, `date_timezone_source`, `date_history` | Read-only technical/date details. `date_history` already exists; evolve it compatibly rather than introduce a competing history field. |
| Transformations | `rotation`, `converted_from`, `trimmed_from`, `panorama_from` | Preserve and expose under technical details. These affect behavior/identity and are not noise. |
| Compatibility | Existing custom fields; internal schema version | Preserve unknown values. Offer Advanced access; stop promoting arbitrary legacy keys into the default field picker. |

Example new import record:

```json
{
  "import_info": [
    {
      "original_filename": "E:\\Camera\\DCIM\\IMG_1234.HEIC",
      "import_date": "2026-12-21T09:00:00Z",
      "sha256": "<full original-file SHA-256>",
      "source": "filesystem"
    }
  ]
}
```

`original_filename` is the full original path for new imports, despite its name. `import_date`
records the import event in UTC, not the capture date. Optional source-specific identifiers and
capture evidence belong inside that source record, in a documented bounded structure. Keep Apple
Photos UTC/local evidence needed by the resolver; do not replace noisy top-level fields with an
unbounded dump of every export attribute.

Retain `converted_from`/`trimmed_from` initially because current deduplication and recovery consume
them. The original source digest in `import_info` complements these relationships; it does not
justify deleting them.

### One-off local migration: first implementation step

1. Finalize the schema against an inventory of the only existing installation. Update affected
   readers/writers for the new provenance; no general-purpose legacy migration UI or permanent
   multi-root configuration compatibility is required.
2. Use a standalone one-off script outside the shipped product. Dry-run, test on scratch copies,
   back up exact JSON bytes and retain a recovery manifest before applying local sidecar/config
   updates. This operation must not move/rename media, change capture dates or recalculate IDs.
3. The user has already moved year/month media into `Media`, placed `Collections` beside it under
   the library root and renamed the application-data directory to `MediaMongoose`. Verify these
   paths, update the active config to `root`, remove `collections_dir`, and update the code's
   default app-data path. Do not repeat their directory moves.
4. Map known `source_paths`, `camera_roll_*` and `iphoto` provenance into `import_info`, preserving
   original IDs, paths and useful capture evidence. Distinguish provider identity from canonical ID.
5. Handle `previous_names` by meaning: a date-driven rename belongs in the existing date history;
   an actual import source belongs in `import_info`. Do not invent an import event for every rename.
   Preserve unmappable legacy data until a lossless mapping/archive has been verified.
6. Do not fabricate full paths, import dates or timezone offsets for historical data. Keep partial
   names explicitly historical and omit unknown event dates.
7. Preserve existing `date_history` entries and append compatible richer records with prior/new
   capture values, source, reason and operation time when an import actually changes a date.
   Conflicting rejected date evidence belongs in source provenance/review output, not fake edits.
8. Verify IDs, capture dates, media paths/modified times and collection membership are unchanged,
   location/place meaning is preserved and a second migration proposes no further changes.
   Remove mapped legacy keys only after affected consumers are updated; preserve unknown fields.

Retain the one-off script, report and backups for this installation, not as a product migration
feature. New installations start directly with the new schema/layout.

## 6. Packaging and installation

### Recommended initial delivery

Ship a **frozen Python application with the existing browser UI**. Start with PyInstaller's
directory bundle rather than a self-extracting single executable: native libraries, external tools
and signing are easier to inspect/debug. Version one is a standalone directory/ZIP, not a full
installer. Do packaging and the minimal launcher after the core functionality can be validated
from a Python terminal.

- No user Git checkout, Python installation, pip step or Node.js runtime.
- Package backend modules, static assets, HEIF/Pillow native dependencies, Cocoa bindings where
  needed and reverse-geocoding data. Eliminate checkout-relative import assumptions or explicitly
  package them; do not break independent Apple Photos/preparation scripts.
- Add application version/build metadata and reproducible, platform-appropriate dependency locks.
  Keep a supported source/developer workflow. Do not add a frontend build just for distribution.
- Last functional milestone: a minimal native launcher window with Start Standard, Preview folder,
  running status, Open browser and Stop controls. Enforce one launcher instance per OS user using
  an OS-backed lock/IPC mechanism, not a stale PID file or a fixed port alone. A second launch
  focuses the existing window. One launcher may run a Standard server and a Preview server
  concurrently, each with its own status/stop control. Detect conflicting terminal-started servers
  without killing/adopting an unrelated process. Graceful Stop/Quit handles imports safely.
- Supply `MediaMongoose.exe` for Explorer and a double-clickable `MediaMongoose.app` for Finder.
  No terminal is required for normal packaged use. Develop/test with Python until this milestone.
- Keep loopback-only hosting and current Host/change-request checks. Add origin/session protection
  appropriate to privileged folder-selection/import/setup endpoints; never expose a general-purpose
  filesystem browser or unrestricted native-dialog endpoint.
- Use `%LOCALAPPDATA%\\MediaMongoose` and macOS
  `~/Library/Application Support/MediaMongoose`; existing local relocation is user-managed.

### Dependencies

Require users to install FFmpeg/ffprobe separately for version one. Keep the product bundle small
and check availability with actionable Windows/macOS installation guidance. Search standard
platform locations as well as PATH; Finder/Explorer launches may have a different environment.
Do not install/download tools without approval or silently skip videos that need them.

Audit bundled Python/native libraries and include required notices. If FFmpeg is bundled in a
later release, separately review that build's codec configuration and redistribution obligations.

Keep **Hugin optional**, with capability detection and actionable installation
guidance as today. Its macOS architecture/dependency/signing situation should not block browsing,
deletion or importing. A later optional bundle can make panoramas fully self-contained.

### Platform outputs and release gates

| Platform | Proposed artifact | Gates |
| --- | --- | --- |
| Windows | Standalone directory/ZIP with double-clickable x64 executable | No Python/Git required; FFmpeg checked separately; spaces/Unicode paths; native Recycle Bin; ordinary use without administrator rights. |
| macOS | Standalone arm64 `.app`, distributed as a ZIP | No Intel build; Finder launch; sign/notarize for normal downloaded-app use; Photos/removable-volume permissions; native Trash and Safari playback. |

Choose minimum OS versions from native dependency availability and real packaging tests.
Use non-App-Store distribution initially; sandbox/security-scoped access would require a separate
design for arbitrary external media roots.

Extend CI with native build/package smoke tests and protected signing/notarization release jobs.
Publish versioned artifacts, checksums and dependency/license inventory. Test replacing the
application directory: preserve all media, sidecars, config, collections and import recovery data.
Full installers and automatic updating are later work.

## 7. Implementation sequence

| Milestone | Work and dependencies | Exit criteria |
| --- | --- | --- |
| 0. One-off local migration (complete) | Local sidecars/config migrated; one root with Media/Collections; default app-data name changed. Directory moves were user-managed. | Exact backups/journal retained; stable existing IDs/dates/memberships; idempotent migration; migrated schema and root layout covered by integration checks. |
| 1. Preview boundary (complete) | Derived capabilities, application/HTTP enforcement, read-only metadata inspection, toolbar/shortcut changes; legacy folder collections preserved. | Preview viewing/delete/Undo and forbidden-operation regressions pass, including no Import access or sidecar creation; affected Standard workflows pass. |
| 2. Standard onboarding (complete) | Setup state/UI, strict empty-or-conforming layout validation, atomic exclusive config creation and unavailable-root recovery. | Mixed folders rejected with import guidance; valid libraries accepted; cancel/check changes nothing; confirmation rejects stale validation; second launch does not rewrite config. |
| 3. Shared import foundations (complete) | Shared pure capture evidence, version-one metadata/source records, batch merge/date policy, managed naming and full-digest/output-bound conversion decisions. Default editable fields are curated; existing custom fields remain accessible. | Focused regressions cover offset/tolerance boundaries, manual dates, conflicting provenance, both preferences, replay and identities; generated-file integration passes layout/index/collection checks; preparation tools still work. |
| 4. Transactional import service (complete) | Read-only preflight, date/hash planning, checked copy/conversion, per-item paired commits, OS-backed destination ownership and durable recovery records outside caches. Risky HDR/extra-track/archive conversions require review. | Generated-media API/service tests verify sources, canonical IDs, duplicates, paired publication/rollback, cancellation, external edits and partial/committed restart recovery. |
| 5. Grid Import UX (complete) | Standard-only source prompt, copy/download preflight, one batch preference/date choice, progress/issues, cancel/resume/reconnect and scoped refresh. | Empty-grid and duplicate batches use one preference prompt; closing/reopening and lost responses do not repeat submissions; late refresh does not override navigation. |
| 6. Launcher and standalone preview (Windows validated; Mac release gates pending) | Native Tk window with independent status/start/open/stop controls, OS-backed single-launcher ownership and authenticated focus activation. Pinned native PyInstaller builds include browser/native resources, licenses, ZIPs/checksums and smoke reports. FFmpeg/Hugin remain external. | Windows frozen executable and native window validated without using the real library; source lifecycle and frozen checks cover simultaneous viewers, activation, HEIF/geocoding and graceful stop. macOS arm64 workflow exists but must run natively; Developer ID/notarization and signed public releases are not complete. |

Prefer small changes following these boundaries over reorganizing every module into a new package
before behavior is secured.

## 8. Validation plan

Use mostly integration tests through configuration, application/import service and HTTP APIs with
real generated files, real sidecar JSON and the existing index/collection store. Mock native Trash,
cloud-provider status and targeted failure boundaries, not all internal collaborators.

- **Modes/onboarding:** table-driven API mutation coverage in Preview; unchanged file/sidecar
  snapshots after forbidden calls; working delete/Undo; no sidecar creation from inspection;
  no Import API access; first-run cancel/invalid path/config race; mixed-library rejection;
  root-derived Media/Collections paths and unavailable-drive behavior.
- **Dates:** real EXIF offset fixtures; QuickTime/Apple agreement versus later container creation;
  unknown timezone; manual protection; under/exactly five minutes; midnight/year boundaries;
  different process/browser timezones; output path, sidecar and display agree.
- **Merge/deduplication:** both preferences with missing/populated fields, zero/false, whole
  locations, tag unions, legacy/custom fields, repeated sources, same-batch duplicates,
  different names/dates with equal bytes, conflicting IDs, known conversions and distinct trims.
- **Execution/recovery:** copy verification; source mutation after planning; destination races;
  sidecar publication failure; disk-full/permissions; interrupted conversion; crash between pair
  writes; cancellation and resume without duplicate history; no collection membership changes.
- **Video:** generated fixtures and real FFmpeg for needed remux/transcode, audio selection,
  capture metadata, original digest mapping and validation failures. Add representative licensed
  HDR/device fixtures only where needed; confirm actual browser playback on both platforms.
- **Frontend:** extend the current Node tests for capability-aware actions, single batch-preference
  and relocation prompting independent of batch size, cancellation, progress/reconnect and
  stale-navigation/refresh behavior.
- **Packaged end-to-end:** keep a small suite: fresh launch/setup, Preview delete/Undo using approved
  disposable fixtures, import a photo plus a conversion-needed video, then reimport a duplicate
  with each preference. Run from installed artifacts, not just source.
- **Launcher:** duplicate launches focus one window; Standard and Preview can run together from it;
  stopping one leaves the other running; terminal-started conflicts are reported without killing
  processes; missing FFmpeg and server startup/shutdown failures are visible without a console.

Run the smallest existing suites covering each implementation change, then the existing Windows
and macOS CI suites:

```text
python -m unittest test_media_metadata test_library test_library_layout test_collection_store test_server test_imports test_import_foundations test_import_service test_launcher test_rotate test_recycle test_platform
python -m unittest discover -s iphoto -p test_plan.py
node --experimental-vm-modules --test frontend.test.cjs
```

All automated work uses generated/copied fixtures in non-synced scratch storage and isolated
configuration. Never test against the real collection or Recycle Bin. Real macOS provider/Trash,
Windows shell and browser/codec support need separate approved native smoke tests; mocks alone
do not establish parity.

## 9. Decisions and remaining detail

Confirmed: no persisted product-mode toggle; one `root` containing `Media`/`Collections`; no Preview
Import; strict library initialization; originals stay only at the source; one-off local migration
first; external FFmpeg; Windows x64/macOS arm64 standalone directory releases; launcher last.

Managed relocations use one batch decision, not a decision for each file. Manual dates remain
protected and unresolved items are reported/skipped without interrupting the rest of the batch.
The launcher uses standard Tkinter/ttk. Packaging targets Windows x64 and macOS arm64; current builds
are explicitly unsigned development previews. Minimum supported OS versions need native validation,
and public distribution still requires signing identities/notarization. Risky HDR/extra-track
conversions are reported for review rather than silently discarding data.
