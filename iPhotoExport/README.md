# iPhotoExport

Export the Apple Photos library, including items stored only in iCloud, to a folder with [osxphotos](https://github.com/RhetTbull/osxphotos).
After the first full export, later runs add only new photos.
MediaMongoose's Standard **Import** can now export a Photos library itself (see
[Import from Apple Photos](../README.md#import-from-apple-photos-macos)); use this script when you
want to keep a separate, incrementally updated export folder.
Run the commands below from `iPhotoExport`. The script is invoked through Bash so it does not depend on
the executable bit surviving a Windows checkout or copy. For preparing exports for the viewer, see the
[import guidance](../.github/skills/prepare-mediaview-import/SKILL.md).

## What gets exported

- **Layout:** `YYYY/MM/images/YYYYMMDD-HHMMSS.<original name>`, based on each item's creation date in Photos.
  For example: `2016/12/images/20161219-103619.IMG_4434_edited.jpeg`.
- **iCloud:** items that are stored only in iCloud are downloaded through Photos.
- **Edited photos:** only the edited version is exported, with an `_edited` suffix. Unedited photos are exported as the original.
- **Live Photos:** the still image is exported, but the motion clip is not. Ordinary videos are exported.
- **Bursts:** only the selected burst photo is exported. The other burst frames cannot be downloaded reliably from iCloud.
- **Not exported:** items in Recently Deleted. No format conversion or metadata rewriting is done.

osxphotos uses `.osxphotos_export.db` in the export folder to track what has already been exported.
**Do not delete it, and do not rename or move exported files.**
Otherwise, later updates export those items again as duplicates.

## Setting up a new machine

1. **Sign in to Photos and download the library.** Open Photos, sign in with the Apple Account, and turn on iCloud Photos.
   Wait until Photos finishes syncing. "Optimize Mac Storage" is fine, because the script downloads originals as needed.
2. **Install osxphotos.** The project recommends [uv](https://github.com/astral-sh/uv):

   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   uv tool install --python 3.13 osxphotos
   osxphotos --version
   ```

   You can install it with `brew tap RhetTbull/osxphotos && brew install osxphotos` or `python3 -m pip install osxphotos` instead.
3. **Grant permissions.** In System Settings → Privacy & Security → Full Disk Access, enable the app that will run the script,
   such as Terminal, iTerm, or VS Code. Restart that app.
   On the first export, macOS asks whether that app can control Photos. Click **Allow**.
4. **Mount the export drive.** By default, the script exports to `/Volumes/PHOTOS/iCloud`.
   To use another folder, set `PHOTOS_EXPORT_DEST`; see [Configuration](#configuration).
5. **Test the setup:**

   ```bash
   bash ./export-photos.sh --dry-run --limit 5
   bash ./export-photos.sh --limit 5
   ```

   Check that five files appear under `YYYY/MM/images/` with the expected names.
   The test files are tracked in the export database, so the full run does not export them again.
6. **Run the full export:**

   ```bash
   bash ./export-photos.sh
   ```

   About 5,000 items took about 2.5 hours and used 38 GB. Keep the Mac on power, awake, and connected to the internet.
   The script prevents idle sleep, but closing the laptop lid will still stop the export.
7. Check the result. If `missing` or `error` is not `0`, see [Troubleshooting](#troubleshooting).

### Using an existing export folder

The export database identifies photos by the UUIDs in the Photos library.
Those UUIDs may be different on another Mac, even when the library is synced through iCloud.
Before you point a new Mac at an existing export folder, run:

```bash
bash ./export-photos.sh --dry-run
```

If the dry run would export nearly everything again, do not continue with that folder.
Either keep updating the export from the original Mac, or export to a new, empty folder.

## Adding new photos

1. Mount the export drive. Open Photos and make sure iCloud has finished syncing.
2. Run:

   ```bash
   bash ./export-photos.sh --only-new
   ```

3. Check the summary line at the end. It is also saved in the newest `logs/export-*.log` file in the export folder:

   ```text
   Processed: N photos, exported: N, ..., missing: 0, error: 0
   ```

### Modes

| Command | Purpose |
| --- | --- |
| `bash ./export-photos.sh` | Run the first full export, or re-export new and changed items. This also re-exports photos edited since their last export, restores exported files that were deleted, and retries items reported as `missing`. |
| `bash ./export-photos.sh --only-new` | Export only items that have never been exported. Use this for routine updates. |
| `bash ./export-photos.sh --dry-run` | Show what would be exported without exporting/downloading media. The wrapper still creates the destination/log directory and writes a run log; it is not filesystem-read-only. You can combine it with either mode above. |
| `bash ./export-photos.sh --only-new --dry-run --limit 5` | Run a quick check before a long export. |

The script passes any extra arguments to `osxphotos export`.
Each run writes a timestamped `.log` and asks osxphotos to save a `.csv` report under
`<export folder>/logs/`. The wrapper initializes that directory and its log even for `--dry-run`;
report contents/availability depend on osxphotos and its selected mode.
Only run one export into the same folder at a time.

## Configuration

Set these environment variables to override the defaults:

| Variable | Default |
| --- | --- |
| `PHOTOS_EXPORT_DEST` | `/Volumes/PHOTOS/iCloud` |
| `PHOTOS_LIBRARY` | `~/Pictures/Photos Library.photoslibrary`, if it exists. Otherwise, osxphotos uses the system library. |
| `OSXPHOTOS` | `osxphotos` found on `PATH` |

For example:

```bash
PHOTOS_EXPORT_DEST=/Volumes/Backup/Photos bash ./export-photos.sh --only-new
```

The script runs the following command:

```bash
osxphotos export "$PHOTOS_EXPORT_DEST" \
  --library "$PHOTOS_LIBRARY" \
  --directory '{created.year}/{created.mm}/images' \
  --filename '{created.strftime,%Y%m%d-%H%M%S}.{original_name}' \
  --skip-live --skip-bursts --skip-original-if-edited \
  --download-missing --retry 3 --update --verbose \
  --report "$PHOTOS_EXPORT_DEST/logs/export-<timestamp>.csv"
```

If you change `--directory` or `--filename` for an existing export, osxphotos exports the whole library again using the new names.

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `osxphotos not found` | osxphotos is not installed, or its folder is not on `PATH`. uv installs tools in `~/.local/bin`. | Install osxphotos. Then run `uv tool update-shell` and open a new terminal, or set `OSXPHOTOS=/path/to/osxphotos`. |
| `... does not exist. Is the export drive mounted?` | The parent folder of the export folder is missing. | Mount the drive, or set `PHOTOS_EXPORT_DEST`. |
| `Operation not permitted` reading `Photos.sqlite` | The app running the script does not have Full Disk Access. | Enable Full Disk Access for that app in System Settings → Privacy & Security, restart the app, and run the script again. |
| macOS asks whether the app can control Photos | `--download-missing` uses AppleScript to control Photos. | Click **Allow**. If you denied it, enable it in System Settings → Privacy & Security → Automation. |
| `missing: N` with N greater than 0 in the summary | Photos did not download some items. Log lines such as `AppleScript export has failed 10 consecutive times, restarting Photos app` show this. | Let the run finish, then run `bash ./export-photos.sh` without `--only-new`. Items already exported are skipped, and missing items are retried. Repeat until `missing: 0`. |
| The export stalls on one item for a long time | Photos has stopped responding. | Quit and reopen Photos. If the export does not continue, stop it with Ctrl+C and run the script again. Completed exports are kept. |
| `error: N` with N greater than 0 in the summary | Several causes are possible. | Run `osxphotos exportdb <export folder>/.osxphotos_export.db --last-errors`, then run the script again. |
| `could not get authorization to access Photos library` | `--use-photokit` was added. It needs Photos permission that this setup does not grant. | Remove `--use-photokit`. The script uses AppleScript instead. |
| A file name ends in ` (1)` | Two separate library items have the same timestamp and original name. | No action is needed. Each file is a separate photo. |
| The export database seems wrong | The database is damaged or out of sync. | Run `osxphotos exportdb <export folder>/.osxphotos_export.db --check`. If it reports problems, run the same command with `--repair`. |

### Things to avoid

- **Do not use `osxphotos exportdb --delete-file`.** It can remove the database records for other files from the same photo.
  The next update then creates `(1)` duplicates.
- **Do not run two exports into the same folder at the same time.** Both exports write to the same database.
- **Do not add `--cleanup` or `--overwrite`.** They can delete or replace files that were already exported.
- If you edit a photo in Photos after it was exported, `bash ./export-photos.sh` without `--only-new` exports the new `_edited` file.
  The previous version stays, so delete it manually if you do not want both.
- `.osxphotos_export.db` contains records for originals that were skipped because an edited version exists. This is normal.

Tested with osxphotos 0.78.1 on macOS 27.
