"""Content-based photo id, meant to be used for every library that is merged into the collection.

    id = the first 16 hex digits of the SHA-256 of the media file's bytes

The hash is taken over the media file exactly as it is stored (never the .json sidecar), so:
  * the same bytes always give the same id, whichever library, folder or file name they came from;
  * copying, renaming, moving or changing the modified time does not change the id;
  * re-saving, resizing or stripping metadata makes a different file, so a different id.
16 hex digits is 64 bits, which makes an accidental clash among a million photos about 3 in 100 million.
Anything that needs certainty should compare the full digest (file_digest) rather than the short id.

To give another library the same ids:  photo_id(file_digest(path))   or   python photo_id.py <files...>
"""
import hashlib
import sys

ID_LENGTH = 16
CHUNK = 1 << 20


def file_digest(path):
    """Full SHA-256 of the file as a lower-case hex string."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def photo_id(digest):
    return digest[:ID_LENGTH]


if __name__ == "__main__":
    for p in sys.argv[1:]:
        print(photo_id(file_digest(p)), p)
