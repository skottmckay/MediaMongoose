#!/bin/bash
# Export the Apple Photos library with osxphotos. See README.md.
# Extra arguments are passed through to `osxphotos export`, e.g. --only-new, --dry-run, --limit 5.
#
# Environment overrides:
#   PHOTOS_EXPORT_DEST  export folder            (default: /Volumes/PHOTOS/iCloud)
#   PHOTOS_LIBRARY      Photos library to export (default: ~/Pictures/Photos Library.photoslibrary
#                                                 if present, else osxphotos picks the system library)
#   OSXPHOTOS           osxphotos executable     (default: osxphotos on PATH)
set -euo pipefail

destination="${PHOTOS_EXPORT_DEST:-/Volumes/PHOTOS/iCloud}"
library="${PHOTOS_LIBRARY:-$HOME/Pictures/Photos Library.photoslibrary}"
osxphotos="${OSXPHOTOS:-$(command -v osxphotos || true)}"

if [[ -z "$osxphotos" || ! -x "$osxphotos" ]]; then
    echo "Error: osxphotos not found. Install it (see README.md) or set OSXPHOTOS." >&2
    exit 1
fi
if [[ ! -d "$(dirname "$destination")" ]]; then
    echo "Error: $(dirname "$destination") does not exist. Is the export drive mounted?" >&2
    exit 1
fi

library_args=()
if [[ -d "$library" ]]; then
    library_args=(--library "$library")
elif [[ -n "${PHOTOS_LIBRARY:-}" ]]; then
    echo "Error: Photos library not found: $library" >&2
    exit 1
fi

mkdir -p "$destination/logs"
run="$(date +%Y%m%d-%H%M%S)-$$"
log="$destination/logs/export-$run.log"
report="$destination/logs/export-$run.csv"

{
    echo "Started: $(date -Iseconds)"
    "$osxphotos" --version
    /usr/bin/caffeinate -is "$osxphotos" export "$destination" \
        ${library_args[@]+"${library_args[@]}"} \
        --directory '{created.year}/{created.mm}/images' \
        --filename '{created.strftime,%Y%m%d-%H%M%S}.{original_name}' \
        --skip-live \
        --skip-bursts \
        --skip-original-if-edited \
        --download-missing \
        --retry 3 \
        --update \
        --verbose \
        --report "$report" \
        "$@"
    echo "Finished: $(date -Iseconds)"
} 2>&1 | /usr/bin/tee "$log"
