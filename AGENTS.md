# Working on MediaMongoose

- Read [README.md](README.md) for user behavior, [INSTALL.md](INSTALL.md) for app/dependency
  installation, and [DEVELOPER.md](DEVELOPER.md) for source installation, architecture, configuration contracts,
  testing, maintenance, packaging and platform limits.
  Keep the full repository checkout: `repo_modules.py` imports helpers from `iphoto`, and shared capture
  metadata helpers live in `media_metadata.py`. Run the commands below from the repository root.
- Do not assume drive letters, cloud-storage layout or the active config.
  Use [config.example.json](config.example.json) only as a template for a new config; never overwrite an
  existing config with it. Use `--folder` to browse ordinary folders without importing them.
  Config has one absolute `root`, containing `Media` and `Collections`; it has no `roots` array or
  `collections_dir`. `--default-directory PATH` initializes an empty library root or accepts an existing
  Media/Collections layout. Existing configs are never automatically rewritten.
- Standard first-run setup accepts only an empty root or a conforming managed library; it must not
  adopt an arbitrary source folder. Import copies into `<root>\Media`. Preview allows viewing,
  read-only inspection, deletion and deletion Undo only; no editing, collections or Import.
- **All metadata** controls read-only visibility in both modes, not edit state. In Standard,
  **Edit metadata** explicitly enters editing; Save/Cancel return to read-only and preserve expansion.
  Camera stays in default details; technical camera fields belong in All metadata.
- Validate with scratch roots and copies, never a real photo library or Recycle Bin.
  Keep scratch files outside OneDrive and other synced folders. Agree on a writable, non-synced location,
  such as `D:\temp` on Windows; do not assume that drive exists on another machine.
  Panorama scratch uses `temp_dir` in the viewer config, defaulting to the OS temp folder.
  Folder mode ignores the config and uses the OS temp folder.
  Use an isolated `--config` directory and `--port 0 --no-browser` for server checks.
  `--folder` isolates caches and preserves existing folder collections; deletion still affects
  that folder's actual media and existing metadata. Preview never creates sidecars or IDs.
  Stop only processes started for your check.
- Do not import, rename, rewrite metadata, download cloud-only originals or delete media without approval
  for that data and operation. For import work, read the
  [managed Import skill](.github/skills/prepare-mediaview-import/SKILL.md) explicitly if your
  agent does not discover repository skills automatically. Use integrated Standard Import;
  the skill covers its safeguards and recovery.
- Preserve existing sidecar IDs and collection membership. Treat sidecars and collections as user data,
  not caches. Restarting a viewer loses its in-memory Undo history.
- Source installs use Python dependencies from `requirements.txt`; frozen app users do not need
  Python or pip. Packaging uses separate pinned build requirements. FFmpeg and Hugin are external programs.
  There is no frontend dependency installation or build step. Node.js is needed only for frontend tests.

Run the smallest relevant tests; the existing suites are:

```text
python -m unittest test_media_metadata test_library test_library_layout test_collection_store test_server test_imports test_import_foundations test_import_service test_launcher test_release test_rotate test_recycle test_platform
node --experimental-vm-modules --test frontend.test.cjs
```

Windows shell thumbnails and native Trash restoration are platform adapters, not portable filesystem
operations. Do not claim macOS cloud-provider or Trash/trim-recovery parity from mocked tests alone. Ask before a
real Trash test or creating provider-backed fixtures. The standard command above skips the real
Recycle Bin test. Never set `MEDIAMONGOOSE_TEST_REAL_TRASH=1` for routine local validation.

Preserve existing media IDs and provenance when reading libraries. Keep the independent Apple Photos
export workflow in `iPhotoExport` usable. Default app/config/cache locations use `MediaMongoose`;
startup must not rewrite existing config or library metadata.

Managed Import foundations are pure operations in `capture_dates.py` and `import_metadata.py`.
Freeze the batch import event time for replay, and never treat an ID or a `converted_from` claim alone
as duplicate proof. Conversion evidence must bind the original digest to the verified current output.
Integrated Import jobs live under `<app_dir>\imports`, outside disposable conversion caches. Their per-row
records, before-images and recovery journal are user recovery data, not scratch. Never remove an unfinished
job or its destination-ownership record to work around an import conflict; recover through the owning config.

Desktop entry is `launcher.py`; terminal entry remains `server.py`. Packaging uses an isolated environment
with `requirements-build.txt` and native `build_app.py` outputs. Never test a package against the real library;
`--smoke-test ABSOLUTE_REPORT` generates isolated fixtures. macOS arm64/signing require native release checks.
For build/rebuild/package requests, follow the
[package-mediamongoose skill](.github/skills/package-mediamongoose/SKILL.md).
Read it explicitly if repository skills are not automatically discovered; it includes new-machine
Windows/macOS commands, pinned dependency setup, frozen verification and cleanup.
