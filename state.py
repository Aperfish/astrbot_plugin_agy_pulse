"""Per-group cursors and notification decisions."""
from dataclasses import dataclass

from .models import LEVELS, PayloadError, timestamp

RECENT_LIMIT = 64


@dataclass
class GroupCursor:
    reset_initialized: bool = False
    reset_id: str | None = None
    reset_at: str | None = None
    scheduled_id: str | None = None
    watch_key: str | None = None
    recent_scheduled_ids: tuple[str, ...] = ()
    recent_watch_keys: tuple[str, ...] = ()

    @classmethod
    def load(cls, value):
        if not isinstance(value, dict):
            return cls()
        fields = {}
        for key in ("reset_id", "reset_at", "scheduled_id", "watch_key"):
            field = value.get(key)
            fields[key] = field if isinstance(field, str) and field else None
        try:
            timestamp(fields["reset_at"])
        except PayloadError:
            fields["reset_at"] = None
        for key in ("recent_scheduled_ids", "recent_watch_keys"):
            items = value.get(key)
            if isinstance(items, (list, tuple)):
                fields[key] = tuple(item for item in items if isinstance(item, str) and item)[-RECENT_LIMIT:]
        return cls(reset_initialized=value.get("reset_initialized") is True, **fields)

    def needs_reset(self, reset):
        if reset is None or reset.id == self.reset_id:
            return False
        if self.reset_at is None:
            return True
        previous = timestamp(self.reset_at)
        if reset.announced_at != previous:
            return reset.announced_at > previous
        if self.reset_id and reset.id.isdecimal() and self.reset_id.isdecimal():
            return (len(reset.id), reset.id) > (len(self.reset_id), self.reset_id)
        return False

    def needs_scheduled(self, event):
        return event is not None and event.id != self.scheduled_id and event.id not in self.recent_scheduled_ids

    def needs_watch(self, event):
        return event is not None and event.key != self.watch_key and event.key not in self.recent_watch_keys

    def record(self, kind, event):
        if kind == "reset":
            self.reset_initialized = True
            if self.needs_reset(event):
                self.reset_id = event.id
                self.reset_at = event.announced_at.isoformat()
        elif kind == "scheduled":
            self.scheduled_id = event.id
            self.recent_scheduled_ids = (*self.recent_scheduled_ids, event.id)[-RECENT_LIMIT:]
        elif kind == "watch":
            self.watch_key = event.key
            self.recent_watch_keys = (*self.recent_watch_keys, event.key)[-RECENT_LIMIT:]


def minimum_watch(config, event):
    return LEVELS[event.level] >= LEVELS.get(config.get("watch_min_level", "strong"), 2)
