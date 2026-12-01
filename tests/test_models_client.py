import asyncio
from dataclasses import replace
from datetime import timedelta
from email.utils import format_datetime
from types import SimpleNamespace

import aiohttp
import pytest

from astrbot_plugin_agy_pulse import client as client_module
from astrbot_plugin_agy_pulse.client import AgYClient, UpstreamError
from astrbot_plugin_agy_pulse.models import History, PayloadError, Status, http_url


def test_status_and_history_contract(status_payload):
    s = Status.parse(status_payload)
    assert s.latest_reset.models == ("gemini", "argon")
    assert s.latest_reset.sources[0].role == "primary"
    assert s.scheduled_reset.status == "scheduled"
    assert s.active_watch.key == "strong|2026-12-01T06:19:52+00:00"
    assert s.stats.avg_interval_days == 11.4
    h = History.parse({
        "data": [status_payload["data"]["latest_reset"]],
        "pagination": {"has_more": True, "next_cursor": "abc"},
        "meta": status_payload["meta"],
    })
    assert h.resets == (s.latest_reset,)
    assert h.has_more and h.next_cursor == "abc"


def test_null_events_and_stats(status_payload):
    data = status_payload["data"]
    for key in ("latest_reset", "scheduled_reset", "active_watch"):
        data[key] = None
    for key in data["stats"]:
        data["stats"][key] = 0 if key == "total" else None
    result = Status.parse(status_payload)
    assert result.latest_reset is result.scheduled_reset is result.active_watch is None
    assert result.stats.total == 0 and result.stats.avg_interval_days is None


@pytest.mark.parametrize(("path", "value"), [
    (("data", "latest_reset", "id"), 100),
    (("data", "latest_reset", "models"), "gemini"),
    (("data", "latest_reset", "plans"), ["all", False]),
    (("data", "latest_reset", "kind"), ""),
    (("data", "latest_reset", "trigger"), 42),
    (("data", "latest_reset", "source", "type"), " "),
    (("data", "latest_reset", "source", "url"), "javascript:alert(1)"),
    (("data", "latest_reset", "announced_at"), "2026-12-01T07:20:00"),
    (("data", "latest_reset", "sources", 0, "role"), []),
    (("data", "scheduled_reset", "status"), "cancelled"),
    (("data", "active_watch", "level"), "critical"),
    (("data", "active_watch", "reason"), ""),
    (("data", "active_watch", "expires_at"), "2026-12-01T06:19:52Z"),
    (("data", "active_watch", "track_record"), {}),
    (("data", "stats", "total"), True),
    (("data", "stats", "days_since_last"), -1),
    (("data", "stats", "median_interval_days"), float("nan")),
    (("meta", "api_version"), "v2"),
    (("meta", "generated_at"), "nonsense"),
])
def test_reject_bad_fields(status_payload, path, value):
    target = status_payload
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    with pytest.raises(PayloadError):
        Status.parse(status_payload)


def test_reject_missing_and_bad_page(status_payload):
    del status_payload["data"]["latest_reset"]
    with pytest.raises(PayloadError, match="missing"):
        Status.parse(status_payload)
    with pytest.raises(PayloadError, match="pagination"):
        History.parse({"data": [], "pagination": {"has_more": True, "next_cursor": None}})


@pytest.mark.parametrize(("minutes", "expected"), [(30, False), (30.01, True), (-5, False), (-5.01, True)])
def test_freshness_boundaries(status_payload, now, minutes, expected):
    meta = replace(Status.parse(status_payload).meta, generated_at=now - timedelta(minutes=minutes))
    assert bool(meta.freshness(now)) is expected


@pytest.mark.parametrize("value", [None, "file:///tmp/a", "https:///tmp", "https://a:bad", "https://user@a",
                                  "https://bad host/path", "https://example.org\\@other.org"])
def test_invalid_urls(value):
    assert not http_url(value)


class Response:
    def __init__(self, status, payload=None, headers=None):
        self.status = status
        self.payload = payload
        self.headers = headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status >= 400:
            raise aiohttp.ClientResponseError(SimpleNamespace(real_url="upstream"), (), status=self.status)


class Session:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []
        self.closed = False

    def get(self, url, **kwargs):
        self.requests.append((url, kwargs))
        payload = next(self.responses)
        if isinstance(payload, Exception):
            raise payload
        return payload

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_coalesces_requests_and_caches_status_and_history(monkeypatch, status_payload):
    history = {"data": [], "pagination": {"has_more": False, "next_cursor": None}, "meta": status_payload["meta"]}
    session = Session(Response(200, status_payload), Response(200, history), Response(200, status_payload))
    clock = [12]
    monkeypatch.setattr(client_module, "monotonic", lambda: clock[0])

    def new_session(**kwargs):
        assert kwargs["trust_env"] is True
        assert kwargs["timeout"].total == 10
        return session

    monkeypatch.setattr(client_module.aiohttp, "ClientSession", new_session)
    client = AgYClient({"proxy": "http://proxy.example:7777"})
    first, second, third = await asyncio.gather(client.status(), client.status(), client.status())
    assert first is second is third
    assert (await client.history()).resets == ()
    assert session.requests[1][1]["params"] == {"limit": 5}
    assert session.requests[0][1]["proxy"] == "http://proxy.example:7777"
    assert len(session.requests) == 2
    clock[0] += 60
    assert await client.status() is not first
    await client.close()
    assert session.closed


@pytest.mark.asyncio
async def test_retries_429_network_and_recovers(monkeypatch, status_payload):
    session = Session(
        Response(429, headers={"Retry-After": "3"}),
        aiohttp.ClientConnectionError(), Response(200, status_payload),
    )
    client = AgYClient({})
    monkeypatch.setattr(client, "session", lambda: session)
    slept = []
    clock = [100]
    monkeypatch.setattr(client_module, "monotonic", lambda: clock[0])

    async def sleep(delay):
        slept.append(delay)
        clock[0] += delay

    monkeypatch.setattr(client_module.asyncio, "sleep", sleep)
    assert (await client.status()).latest_reset.id == "100"
    assert slept == [3, 2]


@pytest.mark.asyncio
async def test_long_retry_after_throttles_other_endpoints(monkeypatch):
    session = Session(Response(429, headers={"Retry-After": "90"}))
    client = AgYClient({})
    monkeypatch.setattr(client, "session", lambda: session)
    with pytest.raises(UpstreamError, match="受限"):
        await client.status()
    with pytest.raises(UpstreamError, match="退避"):
        await client.history()
    assert len(session.requests) == 1


@pytest.mark.asyncio
async def test_invalid_payload_is_reported_without_caching(monkeypatch):
    session = Session(Response(200, {"data": {}}))
    client = AgYClient({})
    monkeypatch.setattr(client, "session", lambda: session)
    with pytest.raises(UpstreamError, match="数据格式"):
        await client.status()
    assert not client._cache


def test_retry_after_http_date(monkeypatch, now):
    monkeypatch.setattr(client_module, "utc_now", lambda: now)
    assert AgYClient._retry_delay(format_datetime(now + timedelta(seconds=12))) == 12
    assert AgYClient._retry_delay("garbled") == 0
