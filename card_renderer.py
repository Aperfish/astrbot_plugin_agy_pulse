"""Template escaping, image caching and circuit breaker for AstrBot rendering."""
import asyncio
from collections import OrderedDict
from hashlib import sha256
from html import escape
from pathlib import Path
from time import monotonic
import json

try:
    from astrbot.api import logger
except ImportError:
    import logging
    logger = logging.getLogger(__name__)

from .models import http_url

TEMPLATE_PATH = Path(__file__).with_name("templates") / "agy_card.html"
RENDER_OPTIONS = {
    "viewport_width": 760, "type": "jpeg", "quality": 95, "full_page": True,
    "animations": "disabled", "timeout": 20000,
}


def escape_data(value):
    if isinstance(value, str):
        return escape(value, quote=True)
    if isinstance(value, dict):
        return {key: escape_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [escape_data(item) for item in value]
    return value


class CardRenderer:
    TTL = 60
    CAPACITY = 32
    TIMEOUT = 30

    def __init__(self, render):
        self.render = render
        self.template = TEMPLATE_PATH.read_text(encoding="utf-8")
        self._cache = OrderedDict()
        self._lock = asyncio.Lock()
        self._blocked_until = 0.0

    async def image(self, data):
        safe = escape_data(data)
        key = sha256(json.dumps(safe, sort_keys=True, ensure_ascii=False).encode()).digest()
        async with self._lock:
            now = monotonic()
            cached = self._cache.pop(key, None)
            if cached is not None and now < cached[0]:
                self._cache[key] = cached
                return cached[1]
            if now < self._blocked_until:
                return None
            try:
                url = await asyncio.wait_for(
                    self.render(self.template, safe, return_url=True, options=RENDER_OPTIONS.copy()),
                    timeout=self.TIMEOUT,
                )
                if not http_url(url):
                    raise ValueError("render did not return a valid HTTP(S) URL")
            except Exception as exc:
                self._blocked_until = monotonic() + self.TTL
                logger.warning(
                    "AGY Pulse card render failed (%s); falling back to text for %ss",
                    type(exc).__name__,
                    self.TTL,
                )
                return None
            self._cache[key] = (monotonic() + self.TTL, url)
            if len(self._cache) > self.CAPACITY:
                self._cache.popitem(last=False)
            return url
