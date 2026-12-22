"""Pure capture-date decisions shared by cleanup and the managed import pipeline."""
import datetime as dt

import media_metadata as metadata

LEGACY_PROTECTION_HOURS = 48
MATCH_SECONDS = 2
SMALL_DIFFERENCE_SECONDS = 5 * 60
APPROXIMATE_SOURCES = {"filename", "filename_utc", "filename_date", "folder", "mtime", "inferred", "flickr"}


def valid_date(when):
    return isinstance(when, dt.datetime) and metadata.MIN_YEAR <= when.year <= dt.date.today().year + 1


def parse_date(value):
    when = metadata.parse_capture_datetime(value.isoformat() if isinstance(value, dt.datetime) else value)
    return when if valid_date(when) else None


def _clock_difference(a, b):
    return abs((metadata.capture_clock(a) - metadata.capture_clock(b)).total_seconds())


def legacy_date_conflict(saved, reference):
    saved, reference = parse_date(saved), parse_date(reference)
    return bool(saved and reference and _clock_difference(saved, reference) > LEGACY_PROTECTION_HOURS * 3600)


def choose_date(data, kind, *, embedded=None, container=None, fresh=False,
                tolerance=SMALL_DIFFERENCE_SECONDS, suggestions=()):
    """Resolve supplied evidence without reading media or assuming the current machine's timezone.

    Existing-item cleanup protects manual/large legacy corrections. Fresh imports may accept a
    reliable embedded or saved clock without an existing date; approximate fallbacks need review.
    """
    if kind not in ("image", "video"):
        raise ValueError("capture evidence requires an image or video type")
    if not isinstance(data, dict):
        raise ValueError("capture metadata must be an object")
    if data.get("date_source") is not None and not isinstance(data["date_source"], str):
        raise ValueError("capture date source must be text")

    def disagrees(seconds):
        return seconds > MATCH_SECONDS and seconds >= tolerance

    current = parse_date(data.get("date_taken"))
    if current is None and (not fresh or data.get("date_taken") not in (None, "")):
        return {"status": "unresolved", "reason": "missing or invalid saved capture date"}
    if current is not None and data.get("date_source") == "manual":
        return {"status": "protected_manual", "reason": "explicit manual date is authoritative"}
    approximate = current if fresh and data.get("date_source") in APPROXIMATE_SOURCES else None
    if approximate is not None:
        current = None
    embedded, container = parse_date(embedded), parse_date(container)
    instant = container if kind == "video" and container and container.tzinfo else None
    if kind == "video" and embedded is None and container and container.tzinfo is None:
        embedded = container
    original = parse_date(data.get("original_date_taken"))
    reference = embedded or original
    if not fresh and legacy_date_conflict(current, reference):
        return {"status": "protected_legacy", "reason": "sidecar differs by >48 hours; preserve and review"}
    apple_times = [parse_date(record.get("date_taken")) for record in metadata.source_records(data, "iphoto")]
    apple_times = [when for when in apple_times if when is not None and when.tzinfo is not None]
    apple_time = apple_times[0] if apple_times else None
    if apple_times and disagrees((max(apple_times) - min(apple_times)).total_seconds()):
        return {"status": "unresolved", "reason": "Apple Photos capture sources disagree"}
    ignored_container = None
    if apple_time:
        if instant and disagrees(abs((instant - apple_time).total_seconds())):
            if (kind == "video" and embedded and embedded.tzinfo
                    and not disagrees(abs((embedded - apple_time).total_seconds()))):
                ignored_container = instant.isoformat()
            else:
                return {"status": "unresolved", "reason": "Apple and container instants disagree"}
        instant = apple_time
    source = "exif" if kind == "image" else "video"
    if embedded and embedded.tzinfo:
        if instant and disagrees(abs((embedded - instant).total_seconds())):
            return {"status": "unresolved", "reason": "embedded offset and source instant disagree"}
        chosen, zone_source = embedded, "embedded"
    elif embedded or original:
        chosen = embedded or original
        if embedded and original and disagrees(_clock_difference(embedded, original)):
            return {"status": "unresolved", "reason": "embedded and saved original clocks disagree"}
        offset = metadata.match_capture_offset(chosen, instant, tolerance)
        if offset and disagrees(abs((chosen.replace(tzinfo=offset) - instant).total_seconds())):
            offset = None
        if instant and offset is None:
            return {"status": "unresolved", "reason": "local/UTC pair does not establish a plausible offset"}
        if offset:
            chosen, zone_source = chosen.replace(tzinfo=offset), "matched_local_utc"
        elif current and current.tzinfo and not disagrees(_clock_difference(chosen, current)):
            chosen, zone_source = chosen.replace(tzinfo=current.tzinfo), data.get("date_timezone_source", "sidecar")
        else:
            zone_source = None
            if current and disagrees(_clock_difference(current, chosen)):
                return {"status": "unresolved", "reason": "conflicting local clocks without timezone evidence"}
    elif apple_time and apple_time.utcoffset() != dt.timedelta(0):
        chosen, source, zone_source = apple_time, "iphoto", "iphoto"
    elif fresh and current and data.get("date_source", "sidecar") not in APPROXIMATE_SOURCES:
        chosen, source = current, data.get("date_source") or "sidecar"
        zone_source = (data.get("date_timezone_source") or "sidecar") if current.tzinfo else None
    else:
        if not fresh:
            return {"status": "leave_as_is", "reason": "capture-local time unknown; GPS alone requires confirmation"}
        proposed = []
        suggested = approximate or current
        if suggested:
            proposed.append({"date": suggested.isoformat(timespec="seconds"), "source": data.get("date_source")})
        for value, date_source in suggestions:
            when = parse_date(value)
            if when is not None:
                proposed.append({"date": when.isoformat(timespec="seconds"), "source": date_source})
        return {"status": "needs_review", "reason": "no reliable capture date; approximate dates require approval",
                "suggestions": proposed}
    if not embedded and original:
        source = data.get("date_source") or "sidecar"
    result = {"status": "candidate", "reason": "preferred capture source; differences under five minutes accepted",
              "date": chosen.isoformat(timespec="seconds"), "source": source, "timezone_source": zone_source}
    if ignored_container is not None:
        result["reason"] = "QuickTime and Apple capture times agree; conflicting container creation date ignored"
        result["ignored_container_date"] = ignored_container
    return result
