"""Configuration helpers and group-origin matching."""
from math import isfinite


def bounded_number(config, name, default, minimum, maximum=float("inf")):
    try:
        value = float(config.get(name, default))
    except (TypeError, ValueError, OverflowError):
        return default
    return min(max(value, minimum), maximum) if isfinite(value) else default


def group_session(origin):
    """Return (platform ID, group ID) for an AstrBot group origin."""
    if isinstance(origin, str):
        parts = origin.split(":", 2)
        if len(parts) == 3 and parts[0] and parts[1] == "GroupMessage" and parts[2]:
            if not any(char.isspace() for char in origin):
                return parts[0], parts[2]
    return None


def group_entries(config):
    entries = config.get("group_ids", [])
    if not isinstance(entries, (list, tuple)):
        return []
    return list(dict.fromkeys(
        str(value).strip() for value in entries
        if (isinstance(value, str) or type(value) is int) and str(value).strip()
    ))


def matches_group(origin, entry):
    session = group_session(origin)
    return bool(session and (entry == origin or (entry.isascii() and entry.isdigit() and entry == session[1])))


def group_allowed(config, origin):
    if not group_session(origin):
        return False
    matched = any(matches_group(origin, entry) for entry in group_entries(config))
    return not matched if config.get("group_mode") == "blacklist" else matched


def wants_group_entry(config, subscribe):
    return subscribe != (config.get("group_mode") == "blacklist")
