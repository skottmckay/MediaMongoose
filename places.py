"""Offline 'where was this taken' text from GPS coordinates (nearest city in the GeoNames data that
the reverse_geocode package ships with)."""
import functools
import json
import logging
import math

NEAR_KM = 50


def valid_location(value):
    return isinstance(value, dict) and all(
        isinstance(value.get(key), (int, float)) and not isinstance(value[key], bool)
        and -limit <= value[key] <= limit
        for key, limit in (("lat", 90), ("lon", 180)))


def normalize_metadata(meta, *, fill_place=True):
    """Keep coordinates in location and human-readable text in place; preserve an existing place."""
    data = dict(meta)
    location = data.get("location")
    place = data.get("place")
    has_place = bool(place.strip()) if isinstance(place, str) else bool(place)
    if location is not None and not valid_location(location):
        if not has_place:
            data["place"] = location if isinstance(location, str) else json.dumps(location, ensure_ascii=False)
        del data["location"]
    elif valid_location(location) and not has_place and fill_place:
        place = describe(location["lat"], location["lon"])
        if place:
            data["place"] = place
    return data


def _km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


@functools.lru_cache(maxsize=8192)
def _nearest(lat, lon):
    import reverse_geocode
    return reverse_geocode.get((lat, lon))


def describe(lat, lon):
    """'City, State, Country' ('near City, ...' when the nearest town is over 50 km away), or None."""
    try:
        rec = _nearest(round(float(lat), 3), round(float(lon), 3))
    except (ImportError, OSError, TypeError, ValueError) as error:
        logging.getLogger(__name__).warning("Could not resolve place for %r, %r: %s", lat, lon, error)
        return None
    parts = []
    for part in (rec.get("city"), rec.get("state"), rec.get("country")):
        if part and part not in parts:
            parts.append(part)
    if not parts:
        logging.getLogger(__name__).warning("No place name found for %r, %r", lat, lon)
        return None
    text = ", ".join(parts)
    if _km(lat, lon, rec["latitude"], rec["longitude"]) > NEAR_KM:
        text = "near " + text
    return text
