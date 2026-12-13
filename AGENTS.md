# Working on MediaMongoose

- Read [README.md](README.md) for setup, configuration, behavior and macOS limitations.
  Keep the full repository checkout: `repo_modules.py` imports helpers from `iphoto`, and shared capture
  metadata helpers live in `media_metadata.py`. Run the commands below from the repository root.
- Do not assume the original owner's drive letters, OneDrive layout or active config.
  Use [config.example.json](config.example.json) only as a template for a new config; never overwrite an
  existing config with it. Roots can be ordinary folders; import preparation is not required for browsing.
  `--default-directory PATH` bootstraps a missing config with PATH itself as the media root and collections
  beside the config. Existing configs are never rewritten; discover import destinations from their roots.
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
python -m unittest test_media_metadata test_library test_collection_store test_server test_imports test_rotate test_recycle test_platform
python -m unittest discover -s iphoto -p test_plan.py
node --experimental-vm-modules --test frontend.test.cjs
```

Windows shell thumbnails and native Trash restoration are platform adapters, not portable filesystem
operations. Do not claim macOS cloud-provider or Trash/trim-recovery parity from mocked tests alone. Ask before a
real Trash test or creating provider-backed fixtures.

The one-off Flickr export/deduplication and album-import commands, historical import plans and ZIP bundles
were not migrated. Preserve legacy media IDs and provenance when reading existing libraries. Keep the
Apple Photos export workflow in `iPhotoExport` and preparation/conversion tools in `iphoto` usable independently.
Existing `MediaViewer` app/config/cache locations are unchanged by this repository move; do not rename them
or migrate user media/config as part of code maintenance.
