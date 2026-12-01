"""Shared HTTP session, validated snapshots and bounded upstream retries."""
import asyncio
from dataclasses import replace
from datetime import timezone
from email.utils import parsedate_to_datetime
from time import monotonic

import aiohttp

from .models import History, Status, utc_now

API_ROOT = "https://agyresets.com/api/v1"


class UpstreamError(RuntimeError):
    """AGY Resets is currently unavailable."""


class AgYClient:
    CACHE_TTL = 60
    RETRY_ATTEMPTS = 3
    MAX_INLINE_RETRY = 10

    def __init__(self, config):
        self.config = config
        self._session = None
        self._locks = {endpoint: asyncio.Lock() for endpoint in ("status", "resets")}
        self._cache = {}
        self._failures = {}
        self._retry_after = 0.0

    @property
    def proxy(self):
        return str(self.config.get("proxy") or "").strip() or None

    def session(self):
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                trust_env=True, timeout=aiohttp.ClientTimeout(total=10),
            )
        return self._session

    async def close(self):
        if self._session is not None:
            await self._session.close()

    async def status(self, allow_stale=False):
        return await self._get("status", Status.parse, allow_stale=allow_stale)

    async def history(self, allow_stale=False):
        return await self._get("resets", History.parse, {"limit": 5}, allow_stale=allow_stale)

    def _fresh_cache(self, endpoint):
        cached_at, cached = self._cache.get(endpoint, (0, None))
        return cached if monotonic() - cached_at < self.CACHE_TTL else None

    async def _get(self, endpoint, parse, params=None, *, allow_stale):
        cached = self._fresh_cache(endpoint)
        if cached is not None:
            return cached
        async with self._locks[endpoint]:
            cached = self._fresh_cache(endpoint)
            if cached is not None:
                return cached
            try:
                if monotonic() < max(self._retry_after, self._failures.get(endpoint, 0)):
                    raise UpstreamError("正在等待上游退避")
                payload = await self._request(endpoint, parse, params)
            except UpstreamError:
                old = self._cache.get(endpoint)
                if not allow_stale or old is None:
                    raise
                snapshot = old[1]
                return replace(snapshot, meta=replace(snapshot.meta, cached_after_error=True))
            self._cache[endpoint] = (monotonic(), payload)
            self._failures.pop(endpoint, None)
            return payload

    async def _request(self, endpoint, parse, params):
        for attempt in range(self.RETRY_ATTEMPTS):
            delay = float(2 ** attempt)
            try:
                async with self.session().get(
                    f"{API_ROOT}/{endpoint}", params=params, proxy=self.proxy,
                ) as response:
                    if response.status == 429:
                        delay = max(delay, self._retry_delay(response.headers.get("Retry-After")))
                        self._retry_after = max(self._retry_after, monotonic() + delay)
                    elif response.status < 500:
                        response.raise_for_status()
                        return parse(await response.json())
            except aiohttp.ClientResponseError as exc:
                if exc.status >= 400:
                    self._failures[endpoint] = monotonic() + 5
                    raise UpstreamError(f"上游 HTTP {exc.status}") from exc
            except (aiohttp.ClientError, asyncio.TimeoutError):
                pass
            except ValueError as exc:
                self._failures[endpoint] = monotonic() + 5
                raise UpstreamError("上游返回的数据格式无效") from exc

            retry_at = monotonic() + delay
            if self._retry_after > retry_at:
                raise UpstreamError("正在等待上游退避")
            if delay > self.MAX_INLINE_RETRY or attempt == self.RETRY_ATTEMPTS - 1:
                self._failures[endpoint] = retry_at
                raise UpstreamError("上游网络异常或请求受限")
            await asyncio.sleep(delay)
            if self._retry_after > retry_at and monotonic() < self._retry_after:
                raise UpstreamError("正在等待上游退避")

    @staticmethod
    def _retry_delay(header):
        if not header:
            return 0.0
        if header.isascii() and header.isdigit():
            try:
                return float(header)
            except ValueError:
                return 0.0
        try:
            date = parsedate_to_datetime(header)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0.0, (date - utc_now()).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return 0.0
