"""Minimal profile backup format. Does not include environment or credentials."""
import re


class SnapshotError(ValueError):
    pass


_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_FIELDS = {"name", "description", "model", "provider", "soul"}
_LIMITS = {"description": 8192, "model": 256, "provider": 128, "soul": 65536}


def _profile(value, redact):
    if not isinstance(value, dict) or set(value) != _FIELDS:
        raise SnapshotError("Invalid profile fields")
    name = value["name"]
    if not isinstance(name, str) or not _NAME.fullmatch(name) or name == "default":
        raise SnapshotError("Invalid profile name")
    result = {"name": name}
    for field, limit in _LIMITS.items():
        text = value[field]
        if not isinstance(text, str) or len(text.encode("utf-8")) > limit:
            raise SnapshotError("Invalid profile text")
        if redact(text) != text:
            raise SnapshotError("Profile text contains a possible secret")
        result[field] = text
    return result


def build_snapshot(profiles, souls, redact):
    if not isinstance(profiles, list) or len(profiles) > 100:
        raise SnapshotError("Invalid profile list")
    records = []
    names = set()
    for profile in profiles:
        if not isinstance(profile, dict):
            raise SnapshotError("Invalid profile")
        if profile.get("is_default") or profile.get("name") == "default":
            continue
        name = profile.get("name")
        value = {
            "name": name,
            "description": profile.get("description") or "",
            "model": profile.get("model") or "",
            "provider": profile.get("provider") or "",
            "soul": souls.get(name, ""),
        }
        parsed = _profile(value, redact)
        if name in names:
            raise SnapshotError("Duplicate profile")
        names.add(name)
        records.append(parsed)
    records.sort(key=lambda item: item["name"])
    return {"version": 1, "profiles": records}


def parse_snapshot(value, redact=lambda text: text):
    if not isinstance(value, dict) or set(value) != {"version", "profiles"} or value["version"] != 1:
        raise SnapshotError("Invalid snapshot")
    if not isinstance(value["profiles"], list) or len(value["profiles"]) > 100:
        raise SnapshotError("Invalid snapshot profiles")
    profiles = [_profile(item, redact) for item in value["profiles"]]
    if len({item["name"] for item in profiles}) != len(profiles):
        raise SnapshotError("Duplicate profile")
    return {"version": 1, "profiles": profiles}

