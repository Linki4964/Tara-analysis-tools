"""Ephemeral, data-free status for an interactive asset review request."""
from collections import OrderedDict
from time import monotonic
from uuid import UUID

_MAX_ENTRIES = 128
_TTL = 1800
_entries = OrderedDict()


def normalize_id(value):
    if not value:
        return None
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return None


def _prune():
    now = monotonic()
    for key, entry in list(_entries.items()):
        if now - entry["updated"] > _TTL:
            _entries.pop(key, None)
    while len(_entries) > _MAX_ENTRIES:
        _entries.popitem(last=False)


def update(value, phase, detail=""):
    key = normalize_id(value)
    if not key:
        return
    now = monotonic()
    previous = _entries.get(key)
    started = previous["started"] if previous else now
    stage_started = previous["stage_started"] if previous and previous["phase"] == phase and previous["detail"] == detail else now
    _entries[key] = {"phase": phase, "detail": detail, "started": started,
                     "stage_started": stage_started, "updated": now}
    _entries.move_to_end(key)
    _prune()


def get(value):
    _prune()
    key = normalize_id(value)
    entry = _entries.get(key)
    if not entry:
        return None
    now = monotonic()
    return {"phase": entry["phase"], "detail": entry["detail"],
            "elapsedSeconds": int(now - entry["started"]),
            "phaseSeconds": int(now - entry["stage_started"])}
