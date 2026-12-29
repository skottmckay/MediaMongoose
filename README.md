# MediaMongoose

Browse and organize your photos and videos locally, using your web browser.

- [Install the app and dependencies](INSTALL.md)
- [Run from source and developer documentation](DEVELOPER.md#run-from-source)

## Start here

Open the MediaMongoose launcher:

- **Start library** opens your managed library in the browser. On first run, enter its path or use
  **Browse...** to choose a folder.
- **Choose folder...** opens an arbitrary folder in Preview.
- **Open browser** reopens either running viewer.
- **Stop** stops that viewer; **Quit** stops both after confirmation when needed.

Choose a mode

| | Standard library | Preview folder |
| --- | --- | --- |
| View photos/videos, navigate, inspect metadata | Yes | Yes |
| Delete and undo deletion | Yes | Yes |
| Edit metadata or capture dates; rotate, trim, create panoramas | Yes | No |
| Collections, export and Import | Yes | No |
| Folder layout | Managed by MediaMongoose | Any existing layout |

**For a new Standard library, choose an empty folder.** MediaMongoose creates `Media` and `Collections`
inside it. You can also select an existing conforming MediaMongoose library. An unorganized photo
folder cannot be adopted directly: choose an empty library and use **Import** to copy it in, or use
Preview to browse it without reorganizing.

Standard and Preview can run together from one launcher. Closing a browser tab does not stop its
server. Opening the desktop app again focuses the existing launcher.

**Preview is not read-only:** deletion affects the selected folder's actual files. Use disposable
copies when experimenting.

## Browse and select

The grid combines photos and videos into one list sorted by capture date. The status bar shows the
current file path. Wide/tall panoramic photos fit inside their tiles instead of being cropped.

| Action | Controls |
| --- | --- |
| Open a photo/video | Double-click or Enter |
| Return to grid | Esc, Backspace or G |
| Navigate | Arrow keys, Home/End, PageUp/PageDown |
| Go to a date | **Go to date** or J |
| Select in grid | Click; Ctrl/Command+click; Shift+click; click a day heading |
| Select all / clear | Ctrl/Command+A / Esc |
| Toggle selection | Space in grid |
| Grid thumbnail size | `+` / `-`, toolbar buttons, or Ctrl/Command+wheel |
| Play/pause | Space in Photo view |
| Show/hide details | I or the panel button |
| Delete | Delete |
| Undo | Ctrl/Command+Z or **Undo** |
| Collections (Standard) | K; C adds selected media to a collection |
| Rotate / trim (Standard) | R / T in Photo view |

**Rescan** picks up files or collection changes made outside the app. It does not reload configuration.

## Details and metadata

Default details show the title, description, capture date, location, Camera and file information
when available. **All metadata** expands the read-only view, keeping those details and adding saved
metadata plus technical information such as lens, dimensions, exposure, aperture, ISO and focal length.

In Standard, **Edit metadata** separately enters editing. Save and Cancel return to read-only while
preserving the All metadata checkbox. Failed saves keep the draft open. Navigating away drops unsaved
edits. Preview never offers editing.

Title, description, place, location, tags, people and event are suggested editable fields. Tags/people
are comma-separated. Location accepts latitude and longitude; place is a human-readable name.
An existing place is preserved unless you change it. Clearing a saved place removes it.
Additional fields can be added from the picker or **Custom...**.

Identity, capture history and import provenance are read-only. Use **Change date and time** rather
than the generic editor to correct capture dates.

### Change capture date and time

In Standard, select **Change date and time** beside Taken. **Use original time** offers the saved
original/embedded capture time when available. Times use the clock where the media was captured;
known UTC offsets are preserved and an unknown timezone stays unknown.

Review the destination before saving: the media and its metadata move together to the corrected
year/month and timestamped filename. IDs and collection membership are preserved. Collisions are
rejected rather than overwritten. Date changes can be undone during the same running server session.
Open cloud-only media first; correcting the date does not itself download originals.
Dates on media with a separate track archive can only be corrected within the same year/month.

## Import photos and videos

In the Standard grid, select **Import**, including when the library is empty:

1. Enter the full source directory path and select **Scan source**. Review supported files,
   unsupported files, cloud-only inputs, source size and available space.
2. Select **Copy to library**. Enable downloading cloud-only source items only if desired;
   otherwise they are skipped. Originals and source metadata remain unchanged.
3. If duplicates exist, choose **Prefer existing** or **Prefer incoming** once for the whole batch.
   The preference resolves conflicts only: if one item has a value and the other does not, that
   value survives. Tags and people are combined.
4. Optionally select **Apply resolved capture dates** for the whole batch. This is independent of
   the descriptive preference. Existing manual dates stay protected, and large unresolved date
   differences or moves that would break a track-archive reference are reported without changing the date.
5. Review the imported, merged, already-imported, skipped, needs-review and failed counts.

Required video conversions are checked before use; originals remain at the source, not archived inside the library.
Uncertain dates, ambiguous duplicates and conversions that risk losing HDR or extra tracks are
reported for review rather than silently accepted. Resized/edited photos are not automatically
treated as duplicates, and a trimmed video is distinct from its full original.

Closing the Import window leaves the job running; select Import again to reopen progress.
**Cancel import** stops at the next safe item boundary and keeps completed changes. It is not a
full-batch Undo. After a server restart, **Resume import** recovers interrupted work before continuing.
Do not delete recovery records or edit the same library from another computer during Import.

### Import from Apple Photos (macOS)

The files inside a `.photoslibrary` package are internal copies: derivatives lack capture dates, and
date adjustments, titles, keywords and people exist only in the Photos database. MediaMongoose
therefore refuses to browse a Photos library in Preview and skips libraries nested in other sources.

To import one, install [osxphotos](INSTALL.md#osxphotos-optional-apple-photos-import), select
**Import**, then **Use Apple Photos library** (or enter the library path) and **Export from Photos**.
MediaMongoose exports originals (or the edited version, if one exists) with their Photos metadata into
a temporary folder in the import job, then continues as an ordinary Import. Photos-adjusted dates are
kept as manual dates. iCloud-only originals are downloaded through Photos, which can take a long time
and needs free space for the export as well as the library copy. The Photos library is not changed.
Live Photo videos and non-selected burst frames are not exported. The temporary export is deleted when
the job finishes; its log remains with the import records. Items Photos cannot export are reported;
import again later to retry them.

## Collections and export

Collections are curated groups, not additional media directories. Use **New collection** or C with
selected media, or select a collection from the top-left list. K opens the collection tiles;
double-click or Enter opens a selected tile.

Removing media from a collection keeps its files. Deleting a collection keeps its media unless you
explicitly select the option to delete them too. Media deletion removes affected memberships;
Undo restores them during the same running session.

Select one collection tile and choose **Export** to copy its media and metadata to an external
directory. Originals stay unchanged. Identical destination files are skipped; conflicts are
reported. Online-only originals may download for export.

For files deleted outside the app, **Remove missing members** previews missing references and asks
for confirmation. Reconnect drives, finish syncing and Rescan first. Collections are backed up
before cleanup; cleanup itself is not part of Undo.

## Media actions

These are Standard-only. Back up your library before editing.

- **Rotate:** R or the rotate button turns the current item clockwise. Some formats save rotation
  inside the file; others display it only in MediaMongoose. Rotation has no Undo step.
- **Trim video:** T or the scissors button keeps the selected time range. Enter seconds (`75`) or
  minutes:seconds (`1:15`). A lossless stream copy may start at an earlier key frame; the result
  shows the actual start. Otherwise the video is re-encoded. Extra tracks may be dropped.
  The original goes to Trash/Recycle Bin after verification and can be restored with Undo.
- **Panorama:** select at least two overlapping photos, then **Panorama**. Each consecutive capture
  gap must be at most 60 seconds; there is no total-span limit. Hugin is required. Originals stay
  unchanged; the new JPEG uses the first photo's capture time and joins the current collection, if any.

## Cloud files, deletion and backups

A cloud badge means the original is not known to be local. Opening media, export or generating an
uncached thumbnail may download it, including thumbnails prefetched just outside the visible grid.
Background thumbnail warming does not download originals. Windows and macOS provider behavior differs;
see [platform details](DEVELOPER.md#platform-behavior-and-validation).

Delete moves media and existing metadata to native Trash/Recycle Bin. Undo applies only to changes
made by that running server, with up to 50 entries; stopping/restarting it loses the history.
An emptied Trash, a destination collision or a permission error can prevent restoration.

Back up the complete library (`Media` and `Collections`), configuration and unfinished import recovery
data. Keep metadata with its media; do not rename, move or remove these files casually. Thumbnails and
playback copies can be regenerated, but collections and recovery records are not caches.

## Troubleshooting

- **No media shown:** wait for scanning, check the selected folder/drive, then Rescan. Supported types
  are JPEG, PNG, GIF, HEIC, MOV, MP4, M4V and AVI; RAW/WebP are not directly indexed.
- **Library unavailable or configuration error:** reconnect/correct it and select Retry. Do not
  overwrite settings or initialize an unintended empty library to bypass the error.
- **Video/panorama unavailable:** check the tool status under the launcher's **Info** and follow
  [dependency installation](INSTALL.md#dependencies), then restart MediaMongoose.
- **Video stays blank:** the app retries HEVC playback with an H.264 copy; restarting the browser can
  clear a stuck decoder. FFmpeg is required.
- **Import stopped:** inspect its issues and use Resume where offered. Do not repeat a write merely
  because the browser lost the response.
- **Another instance/port conflict:** use the existing launcher or stop only your own server. The
  launcher never kills or adopts an unrelated process.

The launcher's **Info** shows the configuration and diagnostics paths. Diagnostics are under the
configuration directory's `logs` folder. See [settings and data locations](INSTALL.md#settings-and-data-locations) and
[developer documentation](DEVELOPER.md) for technical diagnostics. MediaMongoose is a local app,
not a hosted multi-user service; do not expose its server through port forwarding.

**Info** also offers **User guide** and **Installation**. The app opens these bundled guides
in your browser without needing internet access.
Links to external websites still require internet access.
