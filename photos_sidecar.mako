<%doc>
osxphotos --sidecar-template for MediaMongoose's Apple Photos Import. Writes "<exported file>.json" in the
source-metadata format that import_service reads: descriptive fields plus Apple provenance under "iphoto".
A date the user changed in Photos is explicit and is therefore kept as a manual date.
</%doc><%! import json %><%
    taken = photo.date
    original = photo.date_original
    provider = {
        "asset_uuid": photo.uuid,
        "original_filename": photo.original_filename,
        "date_taken": taken.isoformat(),
        "favorite": bool(photo.favorite),
        "edited": bool(photo.hasadjustments),
        "albums": sorted(photo.albums),
        "osxphotos_version": version,
    }
    data = {
        "title": photo.title or "",
        "description": description or "",
        "tags": sorted(keywords),
        "people": sorted(name for name in persons if name and name != "_UNKNOWN_"),
        "date_taken": taken.isoformat(),
    }
    if original is not None and abs((taken - original).total_seconds()) > 1:
        provider["date_original"] = original.isoformat()
        provider["date_adjusted"] = True
        data["date_source"] = "manual"
    else:
        data["date_source"] = "iphoto"
        data["date_timezone_source"] = "iphoto"
    if location and location[0] is not None and location[1] is not None:
        data["location"] = {"lat": location[0], "lon": location[1]}
    data["iphoto"] = provider
%>${json.dumps(data, ensure_ascii=False, indent=2)}
