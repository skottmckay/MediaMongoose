"""Pure metadata, naming and identity contracts for managed imports; no file operations."""
import copy
import datetime as dt
from dataclasses import dataclass
import json
import os
import re

import capture_dates
import library
import media_metadata
import places
from repo_modules import photo_id

METADATA_VERSION = 1
DESCRIPTIVE_FIELDS = ("title", "description", "place", "location", "tags", "people", "event")
MEDIA_ID = re.compile(r"(?:[0-9a-f]{16}|[0-9]+)")
FULL_DIGEST = re.compile(r"[0-9a-fA-F]{64}")
DATE_FIELDS = ("date_taken", "date_source", "date_timezone_source")
TECHNICAL_FIELDS = {"rotation", "converted_from", "trimmed_from", "panorama_from", "extra_tracks_archive",
                    "conversion", "conversion_audio", "original_date_taken", "date_precision", "capture_subsecond",
                    "source", "copied_from"}
LEGACY_SOURCE_FIELDS = {"iphoto", "iphoto_assets", "iphoto_asset_uuids", "source_paths", "previous_names",
                        "camera_roll_ids", "camera_roll_sources", "camera_roll_metadata_conflicts",
                        "flickr_metadata_conflicts", "duplicate_sources", "imovie", "previous_index_date"}


@dataclass(frozen=True)
class MergePolicy:
    prefer: str
    update_dates: bool = False

    def __post_init__(self):
        if self.prefer not in ("existing", "incoming"):
            raise ValueError("metadata preference must be existing or incoming")
        if type(self.update_dates) is not bool:
            raise ValueError("update_dates must be true or false for the whole import batch")


class MetadataConflict(ValueError):
    def __init__(self, fields):
        self.fields = tuple(sorted(set(fields)))
        super().__init__("Metadata needs review: %s" % ", ".join(self.fields))


def full_digest(value):
    if not isinstance(value, str) or not FULL_DIGEST.fullmatch(value):
        raise ValueError("identity verification requires a full SHA-256 digest")
    return value.lower()


def media_id(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not MEDIA_ID.fullmatch(str(value)):
        raise ValueError("media ID must be 16 lowercase hex digits or a legacy numeric ID")
    return str(value)


def identity_for(digest, data):
    digest = full_digest(digest)
    return media_id(data["id"]) if data.get("id") not in (None, "") else photo_id.photo_id(digest)


def managed_relative_paths(date_taken, identity, extension):
    """Return paths relative to Media, with a matching metadata filename."""
    when = capture_dates.parse_date(date_taken)
    if when is None:
        raise ValueError("managed paths require a valid capture date")
    identity = media_id(identity)
    if not isinstance(extension, str) or extension.lower() not in library.IMAGE_EXTS | library.VIDEO_EXTS:
        raise ValueError("unsupported managed media extension")
    extension = extension.lower()
    stem = "%s.%s" % (when.strftime("%Y%m%d-%H%M%S"), identity)
    folder = os.path.join(when.strftime("%Y"), when.strftime("%m"))
    return os.path.join(folder, stem + extension), os.path.join(folder, stem + ".json")


def managed_paths(root, date_taken, identity, extension):
    """Return media/metadata paths under root/Media using the capture-local clock."""
    if not isinstance(root, str) or not os.path.isabs(root):
        raise ValueError("managed library root must be an absolute path")
    media, sidecar = managed_relative_paths(date_taken, identity, extension)
    return os.path.join(root, "Media", media), os.path.join(root, "Media", sidecar)


def archive_relocation_blocked(data, old_path, new_path):
    return ("extra_tracks_archive" in data and data["extra_tracks_archive"] is not None
            and os.path.dirname(old_path) != os.path.dirname(new_path))


def _json(value):
    try:
        return json.dumps(value, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError("import metadata must contain finite JSON values: %s" % error) from error


def _utc_time(value):
    when = media_metadata.parse_capture_datetime(value.isoformat() if isinstance(value, dt.datetime) else value)
    if when is None or when.tzinfo is None:
        raise ValueError("import event time must include a UTC offset")
    return when.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def import_record(original_path, digest, imported_at, *, source="filesystem", metadata=None):
    if not isinstance(original_path, str) or not os.path.isabs(original_path):
        raise ValueError("original filename must be an absolute source path")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("import source must be a non-empty name")
    record = {"source": source, "original_filename": os.path.normpath(original_path),
              "sha256": full_digest(digest), "import_date": _utc_time(imported_at)}
    if metadata is not None:
        if not isinstance(metadata, dict):
            raise ValueError("source metadata must be an object")
        _json(metadata)
        record["metadata"] = copy.deepcopy(metadata)
    return record


def _empty(value):
    return value is None or isinstance(value, str) and not value.strip() \
        or isinstance(value, (list, dict)) and not value


def _union(*lists):
    result, seen = [], set()
    for values in lists:
        for value in values:
            key = _json(value)
            if key not in seen:
                seen.add(key)
                result.append(copy.deepcopy(value))
    return result


def _records(data, field):
    records = data.get(field, [])
    if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
        raise ValueError("%s must contain a list of objects" % field)
    return records


def _tags(value):
    if _empty(value):
        return []
    values = value.split(",") if isinstance(value, str) else value
    if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
        raise ValueError("tags and people must contain names")
    return list(dict.fromkeys(item.strip() for item in values if item.strip()))


def _validate(data):
    if not isinstance(data, dict):
        raise ValueError("import metadata must be an object")
    if not all(isinstance(name, str) for name in data):
        raise ValueError("metadata field names must be strings")
    _json(data)
    if type(data.get("metadata_version", METADATA_VERSION)) is not int \
            or data.get("metadata_version", METADATA_VERSION) != METADATA_VERSION:
        raise ValueError("unsupported metadata version")
    legacy = LEGACY_SOURCE_FIELDS.intersection(data)
    if legacy:
        raise ValueError("Source-specific metadata must be represented by import_info records: %s"
                         % ", ".join(sorted(legacy)))
    for name in ("title", "description", "place", "event"):
        if name in data and data[name] is not None and not isinstance(data[name], str):
            raise ValueError("%s must be text" % name)
    for name in ("date_source", "date_timezone_source"):
        if name in data and data[name] is not None and not isinstance(data[name], str):
            raise ValueError("%s must be text" % name)
    if not _empty(data.get("date_taken")) and capture_dates.parse_date(data["date_taken"]) is None:
        raise ValueError("date_taken must be a valid capture date")
    if not _empty(data.get("location")) and not places.valid_location(data["location"]):
        raise ValueError("location must contain complete, valid latitude and longitude coordinates")
    _records(data, "import_info")
    _records(data, "date_history")


def _chosen_date(decision):
    if not isinstance(decision, dict) or decision.get("status") != "candidate":
        raise MetadataConflict(["date_taken"])
    when = capture_dates.parse_date(decision.get("date"))
    if when is None:
        raise MetadataConflict(["date_taken"])
    if not isinstance(decision.get("source"), str) or not decision["source"].strip():
        raise ValueError("a resolved capture date requires its source")
    if decision.get("timezone_source") is not None and not isinstance(decision["timezone_source"], str):
        raise ValueError("capture timezone source must be text")
    return when.isoformat(timespec="seconds")


def source_metadata(data):
    """Adapt legacy input provenance without changing its files or losing provider evidence."""
    if not isinstance(data, dict):
        raise ValueError("source metadata must be an object")
    result = copy.deepcopy(data)
    records = list(_records(result, "import_info"))
    for field in sorted(LEGACY_SOURCE_FIELDS):
        if field not in result:
            continue
        value = result.pop(field)
        if field in ("iphoto", "iphoto_assets"):
            values = value if field == "iphoto_assets" else [value]
            if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):
                raise ValueError("%s provider data must contain objects" % field)
            for item in values:
                record = {"source": "iphoto", "metadata": item}
                if item.get("original_filename"):
                    record["original_filename"] = item["original_filename"]
                records.append(record)
        elif field == "source_paths":
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError("source_paths must contain filenames")
            records.extend({"source": "filesystem", "original_filename": item} for item in value)
        else:
            records.append({"source": "legacy", "metadata": {field: value}})
    result["import_info"] = _union(records)
    _validate(result)
    return result


def prepare_metadata(data, *, root, extension, digest, decision, record):
    """Prepare a new managed item from canonical source metadata and an explicit date decision."""
    _validate(data)
    if not isinstance(decision, dict):
        raise ValueError("capture decision must be an object")
    if not isinstance(record, dict):
        raise ValueError("import record must be an object")
    _json(record)
    if data.get("date_source") == "manual":
        chosen = data.get("date_taken")
    else:
        chosen = _chosen_date(decision)
    identity = identity_for(digest, data)
    path, sidecar = managed_paths(root, chosen, identity, extension)
    kind = library.kind_of(path)
    if data.get("type") not in (None, kind):
        raise MetadataConflict(["type"])
    result = copy.deepcopy(data)
    result.update(metadata_version=METADATA_VERSION, id=identity, type=kind, file=os.path.basename(path),
                  date_taken=capture_dates.parse_date(chosen).isoformat(timespec="seconds"))
    if data.get("date_source") != "manual":
        result["date_source"] = decision["source"]
        if decision.get("timezone_source") is not None:
            result["date_timezone_source"] = decision["timezone_source"]
        else:
            result.pop("date_timezone_source", None)
    result.setdefault("title", "")
    result.setdefault("description", "")
    for name in ("tags", "people"):
        if name in result:
            result[name] = _tags(result[name])
    source = {**copy.deepcopy(record), **import_record(
        record.get("original_filename"), record.get("sha256"), record.get("import_date"),
        source=record.get("source"), metadata=record.get("metadata"))}
    source["capture"] = {field: result[field] for field in DATE_FIELDS if field in result}
    if "ignored_container_date" in decision:
        source["ignored_container_date"] = decision["ignored_container_date"]
    result["import_info"] = _union(_records(data, "import_info"), [source])
    return {"media_path": path, "metadata_path": sidecar, "metadata": result}


def merge_metadata(existing, incoming, policy, *, decision=None, imported_at=None):
    """Merge a verified duplicate without changing the retained identity or touching the filesystem."""
    _validate(existing)
    _validate(incoming)
    if not isinstance(policy, MergePolicy):
        raise ValueError("duplicate merging requires a batch MergePolicy")
    media_id(existing.get("id"))
    media_id(incoming.get("id"))
    if existing.get("type") not in ("image", "video") or incoming.get("type") != existing["type"]:
        raise MetadataConflict(["type"])
    if (not isinstance(existing.get("file"), str) or os.path.basename(existing["file"]) != existing["file"]
            or library.kind_of(existing["file"]) != existing["type"]):
        raise MetadataConflict(["file"])
    if capture_dates.parse_date(existing.get("date_taken")) is None:
        raise MetadataConflict(["date_taken"])
    result = copy.deepcopy(existing)
    special = {"id", "type", "file", "metadata_version", "tags", "people", "import_info", "date_history",
               *DATE_FIELDS, *TECHNICAL_FIELDS}
    conflicts = []
    for name in sorted(set(existing) | set(incoming)):
        if name in special:
            continue
        old, new = existing.get(name), incoming.get(name)
        if _empty(new):
            continue
        if _empty(old):
            result[name] = copy.deepcopy(new)
        elif name == "location":
            result[name] = copy.deepcopy(new if policy.prefer == "incoming" else old)
        elif isinstance(old, (dict, list)) or isinstance(new, (dict, list)):
            if _json(old) != _json(new):
                conflicts.append(name)
        elif policy.prefer == "incoming":
            result[name] = new
    if conflicts:
        raise MetadataConflict(conflicts)
    for name in ("tags", "people"):
        values = _union(_tags(existing.get(name)), _tags(incoming.get(name)))
        if values or name in existing or name in incoming:
            result[name] = values
    result["import_info"] = _union(_records(existing, "import_info"), _records(incoming, "import_info"))
    history = _union(_records(existing, "date_history"), _records(incoming, "date_history"))
    if history or "date_history" in existing or "date_history" in incoming:
        result["date_history"] = history
    snapshot = {name: incoming[name] for name in ("file", *DATE_FIELDS, *sorted(TECHNICAL_FIELDS))
                if name in incoming and not _empty(incoming[name])}
    if snapshot or str(incoming["id"]) != str(existing["id"]):
        result["import_info"] = _union(result["import_info"],
                                       [{"source": "duplicate", "source_id": str(incoming["id"]), "metadata": snapshot}])
    date_changed, relocation = False, None
    if policy.update_dates and existing.get("date_source") != "manual":
        if (isinstance(decision, dict) and decision.get("status") == "protected_manual"
                and incoming.get("date_source") == "manual"):
            when = capture_dates.parse_date(incoming.get("date_taken"))
            decision = {"status": "candidate", "date": incoming.get("date_taken"), "source": "manual",
                        "timezone_source": (incoming.get("date_timezone_source") or "manual")
                        if when and when.tzinfo else None}
        chosen = _chosen_date(decision)
        if capture_dates.parse_date(chosen).isoformat() != capture_dates.parse_date(existing["date_taken"]).isoformat():
            event = {name: existing[name] for name in ("file", *DATE_FIELDS) if name in existing}
            event.update(new_date_taken=chosen, reason="import", changed_at=_utc_time(imported_at))
            result["date_history"] = _union(history, [event])
            result["date_taken"] = chosen
            date_changed = True
            media, sidecar = managed_relative_paths(chosen, existing["id"], os.path.splitext(existing["file"])[1])
            result["file"] = os.path.basename(media)
            relocation = {"media": media, "metadata": sidecar}
        result["date_source"] = decision["source"]
        if decision.get("timezone_source") is not None:
            result["date_timezone_source"] = decision["timezone_source"]
        else:
            result.pop("date_timezone_source", None)
    result["metadata_version"] = METADATA_VERSION
    return {"metadata": result, "date_changed": date_changed, "relocation": relocation}


def duplicate_match(existing, incoming, *, existing_digest, incoming_digest, verified_conversion=None):
    """Compare current full digests; a whole-video conversion also needs output-bound validation evidence."""
    old = full_digest(existing_digest) if existing_digest is not None else None
    new = full_digest(incoming_digest) if incoming_digest is not None else None
    old_id, new_id = media_id(existing.get("id")), media_id(incoming.get("id"))
    if existing.get("type") not in ("image", "video") or incoming.get("type") != existing["type"]:
        return {"status": "conflict", "reason": "media types disagree"}
    if old is None or new is None:
        return {"status": "unverified", "reason": "current full file digests are required"}
    if old == new:
        return {"status": "exact", "reason": "identical current media bytes"}
    for output, output_digest, original_digest in ((existing, old, new), (incoming, new, old)):
        conversion = output.get("converted_from")
        if output["type"] != "video" or output.get("trimmed_from") or not isinstance(conversion, dict):
            continue
        original = full_digest(conversion.get("sha256"))
        if original != original_digest:
            continue
        if (isinstance(verified_conversion, dict)
                and full_digest(verified_conversion.get("original_sha256")) == original
                and full_digest(verified_conversion.get("output_sha256")) == output_digest):
            return {"status": "converted", "reason": "verified whole-video conversion of this original"}
        return {"status": "unverified", "reason": "conversion lineage is not verified against the current output"}
    if old_id == new_id:
        return {"status": "conflict", "reason": "one media ID describes different content"}
    return {"status": "different", "reason": "no verified duplicate relationship; trims are distinct from originals"}
