"""Validation for the public AGY Resets v1 contract."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
from urllib.parse import urlsplit

UTC = timezone.utc
LEVELS = {"elevated": 1, "strong": 2}


class PayloadError(ValueError):
    """The upstream response does not match the v1 contract."""


def utc_now():
    return datetime.now(UTC)


def http_url(value):
    if not isinstance(value, str) or not value or any(
        char.isspace() or ord(char) < 32 or ord(char) == 127 or char == "\\"
        for char in value
    ):
        return False
    try:
        url = urlsplit(value)
        return (
            url.scheme in ("http", "https")
            and bool(url.hostname)
            and url.username is None
            and (url.port is None or url.port > 0)
        )
    except ValueError:
        return False


def timestamp(value):
    if not isinstance(value, str) or "T" not in value:
        raise PayloadError("expected ISO 8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError as exc:
        raise PayloadError("invalid timestamp") from exc
    if parsed.utcoffset() is None:
        raise PayloadError("expected explicit timezone")
    return parsed.astimezone(UTC)


def _object(value, name):
    if not isinstance(value, dict):
        raise PayloadError(f"{name}: expected object")
    return value


def _array(value, name):
    if not isinstance(value, list):
        raise PayloadError(f"{name}: expected array")
    return value


def _required(obj, key):
    if key not in obj:
        raise PayloadError(f"{key}: missing required field")
    return obj[key]


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise PayloadError(f"{name}: expected nonempty string")
    return value


def _string(obj, key, choices=None):
    value = _text(obj.get(key), key)
    if choices is not None and value not in choices:
        raise PayloadError(f"{key}: unsupported value")
    return value


def _optional_string(obj, key):
    value = _required(obj, key)
    if value is not None and not isinstance(value, str):
        raise PayloadError(f"{key}: expected string or null")
    return value


def _strings(obj, key):
    return tuple(_text(item, key) for item in _array(obj.get(key), key))


def _number(obj, key):
    value = _required(obj, key)
    if value is not None and (
        type(value) not in (int, float) or value < 0
        or (isinstance(value, float) and not isfinite(value))
    ):
        raise PayloadError(f"{key}: expected nonnegative finite number or null")
    return value


@dataclass(frozen=True)
class Source:
    author: str
    url: str

    @classmethod
    def parse(cls, value, *, primary=True):
        obj = _object(value, "source")
        if primary:
            _string(obj, "type")
        url = _string(obj, "url")
        if not http_url(url):
            raise PayloadError("source.url: expected HTTP(S) URL")
        return cls(_string(obj, "author"), url)


@dataclass(frozen=True)
class RelatedSource:
    id: str
    source: Source
    posted_at: datetime
    role: str

    @classmethod
    def parse(cls, value):
        obj = _object(value, "related source")
        return cls(
            _string(obj, "id"), Source.parse(obj, primary=False),
            timestamp(obj.get("posted_at")),
            _string(obj, "role"),
        )


@dataclass(frozen=True)
class Reset:
    id: str
    announced_at: datetime
    kind: str
    models: tuple[str, ...]
    plans: tuple[str, ...]
    trigger: str
    limit_change: str | None
    note: str | None
    text: str
    source: Source
    sources: tuple[RelatedSource, ...]

    @classmethod
    def parse(cls, value):
        obj = _object(value, "reset")
        return cls(
            _string(obj, "id"), timestamp(obj.get("announced_at")),
            _string(obj, "kind"),
            _strings(obj, "models"), _strings(obj, "plans"),
            _string(obj, "trigger"), _optional_string(obj, "limit_change"),
            _optional_string(obj, "note"), _string(obj, "text"), Source.parse(obj.get("source")),
            tuple(RelatedSource.parse(item) for item in _array(obj.get("sources"), "sources")),
        )


@dataclass(frozen=True)
class ScheduledReset:
    id: str
    status: str
    announced_at: datetime
    text: str
    source: Source

    @classmethod
    def parse(cls, value):
        obj = _object(value, "scheduled_reset")
        return cls(
            _string(obj, "id"), _string(obj, "status", ("scheduled",)),
            timestamp(obj.get("announced_at")), _string(obj, "text"), Source.parse(obj.get("source")),
        )


@dataclass(frozen=True)
class Watch:
    level: str
    reason: str
    observed_at: datetime
    expires_at: datetime
    rule: str
    track_record: str
    text: str
    source: Source

    @property
    def key(self):
        return f"{self.level}|{self.observed_at.isoformat()}"

    @classmethod
    def parse(cls, value):
        obj = _object(value, "active_watch")
        # The watch is presented as an observation signal. Ignore any upstream probability.
        observed_at = timestamp(obj.get("observed_at"))
        expires_at = timestamp(obj.get("expires_at"))
        if expires_at <= observed_at:
            raise PayloadError("watch expiration must follow its observation")
        return cls(
            _string(obj, "level", LEVELS), _string(obj, "reason"),
            observed_at, expires_at, _string(obj, "rule"), _string(obj, "track_record"),
            _string(obj, "text"), Source.parse(obj.get("source")),
        )


@dataclass(frozen=True)
class Stats:
    total: int
    last_reset_at: datetime | None
    days_since_last: float | None
    avg_interval_days: float | None
    median_interval_days: float | None
    longest_gap_days: float | None

    @classmethod
    def parse(cls, value):
        obj = _object(value, "stats")
        total = _number(obj, "total")
        if type(total) is not int:
            raise PayloadError("total: expected nonnegative integer")
        last_reset_at = _required(obj, "last_reset_at")
        return cls(
            total, timestamp(last_reset_at) if last_reset_at is not None else None,
            _number(obj, "days_since_last"), _number(obj, "avg_interval_days"),
            _number(obj, "median_interval_days"), _number(obj, "longest_gap_days"),
        )


@dataclass(frozen=True)
class Meta:
    generated_at: datetime
    cached_after_error: bool = False

    def freshness(self, now):
        age = now - self.generated_at
        if age > timedelta(minutes=30):
            return "上游缓存已超过 30 分钟"
        if age < -timedelta(minutes=5):
            return "上游时间戳超前超过 5 分钟"
        return None

    @classmethod
    def parse(cls, value):
        obj = _object(value, "meta")
        _string(obj, "api_version", ("v1",))
        return cls(timestamp(obj.get("generated_at")))


@dataclass(frozen=True)
class Status:
    latest_reset: Reset | None
    scheduled_reset: ScheduledReset | None
    active_watch: Watch | None
    stats: Stats
    meta: Meta

    @classmethod
    def parse(cls, value):
        obj = _object(value, "status response")
        data = _object(obj.get("data"), "data")
        reset = _required(data, "latest_reset")
        scheduled = _required(data, "scheduled_reset")
        watch = _required(data, "active_watch")
        return cls(
            Reset.parse(reset) if reset is not None else None,
            ScheduledReset.parse(scheduled) if scheduled is not None else None,
            Watch.parse(watch) if watch is not None else None,
            Stats.parse(data.get("stats")), Meta.parse(obj.get("meta")),
        )


@dataclass(frozen=True)
class History:
    resets: tuple[Reset, ...]
    has_more: bool
    next_cursor: str | None
    meta: Meta

    @classmethod
    def parse(cls, value):
        obj = _object(value, "history response")
        page = _object(obj.get("pagination"), "pagination")
        has_more = page.get("has_more")
        cursor = _optional_string(page, "next_cursor")
        if type(has_more) is not bool or (has_more and not cursor):
            raise PayloadError("pagination: invalid page information")
        return cls(
            tuple(Reset.parse(item) for item in _array(obj.get("data"), "data")),
            has_more, cursor, Meta.parse(obj.get("meta")),
        )
