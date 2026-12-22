# Working on MediaMongoose

- Read [README.md](README.md) for setup, configuration, behavior and macOS limitations.
  Keep the full repository checkout: `repo_modules.py` imports helpers from `iphoto`, and shared capture
  metadata helpers live in `media_metadata.py`. Run the commands below from the repository root.
- Do not assume the original owner's drive letters, OneDrive layout or active config.
  Use [config.example.json](config.example.json) only as a template for a new config; never overwrite an
  existing config with it.   Use `--folder` to browse ordinary folders without import preparation.
  Config has one absolute `root`, containing `Media` and `Collections`; it has no `roots` array or
  `collections_dir`. `--default-directory PATH` initializes an empty library root or accepts an existing
  Media/Collections layout. Existing configs are never automatically rewritten.
- Validate with scratch roots and copies, never a real photo library or Recycle Bin.
  Keep scratch files outside OneDrive and other synced folders. In the original Windows deployment use
  `D:\temp`; on another machine agree on a writable, non-synced location instead of assuming D: exists.
  Panorama scratch uses `temp_dir` in the viewer config, defaulting to the OS temp folder; the original
  deployment sets it to `D:\temp`. Folder mode ignores the config and uses the OS temp folder.
  Use an isolated `--config` directory and `--port 0 --no-browser` for server checks.
  `--folder` isolates caches and collections, but edits/deletions still affect that folder's actual files.
  Stop only processes started for your check.
- Do not import, rename, rewrite metadata, download cloud-only originals or delete media without approval
  for that data and operation. For import work, read the
  [prepare-mediaview-import skill](.github/skills/prepare-mediaview-import/SKILL.md) explicitly if your
  agent does not discover repository skills automatically. Its historical paths are not portable defaults.
- Preserve existing sidecar IDs and collection membership. Treat sidecars and collections as user data,
  not caches. Restarting a viewer loses its in-memory Undo history.
- Install Python dependencies from `requirements.txt`; FFmpeg and Hugin are separate programs.
  There is no frontend dependency installation or build step. Node.js is needed only for frontend tests.

Run the smallest relevant tests; the existing suites are:

```text
python -m unittest test_media_metadata test_library test_library_layout test_collection_store test_server test_imports test_import_foundations test_import_service test_launcher test_rotate test_recycle test_platform
python -m unittest discover -s iphoto -p test_plan.py
node --experimental-vm-modules --test frontend.test.cjs
```

Windows shell thumbnails and native Trash restoration are platform adapters, not portable filesystem
operations. Do not claim macOS cloud-provider or Trash/trim-recovery parity from mocked tests alone. Ask before a
real Trash test or creating provider-backed fixtures.

The one-off Flickr export/deduplication and album-import commands, historical import plans and ZIP bundles
were not migrated. Preserve legacy media IDs and provenance when reading existing libraries. Keep the
Apple Photos export workflow in `iPhotoExport` and preparation/conversion tools in `iphoto` usable independently.
Default app/config/cache locations use `MediaMongoose`. Existing installation moves and metadata
migration are one-off maintenance, not automatic startup behavior; require approval for any new data operation.

Managed Import foundations are pure operations in `capture_dates.py` and `import_metadata.py`.
Freeze the batch import event time for replay, and never treat an ID or a `converted_from` claim alone
as duplicate proof. Conversion evidence must bind the original digest to the verified current output.
The historical `iphoto` planner remains a separate preparation tool with its existing naming/output format.
Integrated Import jobs live under `<app_dir>\imports`, outside disposable conversion caches. Their per-row
records, before-images and recovery journal are user recovery data, not scratch. Never remove an unfinished
job or its destination-ownership record to work around an import conflict; recover through the owning config.

Desktop entry is `launcher.py`; terminal entry remains `server.py`. Packaging uses an isolated environment
with `requirements-build.txt` and native `build_app.py` outputs. Never test a package against the real library;
`--smoke-test ABSOLUTE_REPORT` generates isolated fixtures. macOS arm64/signing require native release checks.
