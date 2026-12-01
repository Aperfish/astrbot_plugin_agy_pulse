import logging
import sys
from copy import deepcopy
from datetime import datetime, timezone
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest


class MessageChain:
    def __init__(self, chain=None):
        self.chain = list(chain or [])
        self.use_t2i_ = None

    def url_image(self, url):
        self.chain.append(("image", url))
        return self

    def message(self, text):
        self.chain.append(("text", text))
        return self

    def use_t2i(self, enabled):
        self.use_t2i_ = enabled
        return self

    @property
    def text(self):
        return "\n".join(value for kind, value in self.chain if kind == "text")


class AstrMessageEvent:
    def __init__(self, text, origin, admin=False, group_id="", platform=""):
        self.message_str = text
        self.unified_msg_origin = origin
        self.admin = admin
        self.group_id = group_id
        self.platform = platform

    def get_message_str(self):
        return self.message_str

    def is_admin(self):
        return self.admin

    def get_group_id(self):
        return self.group_id

    def get_platform_name(self):
        return self.platform

    def plain_result(self, text):
        return MessageChain().message(text)

    def chain_result(self, chain):
        return MessageChain(chain)


class Context:
    def __init__(self):
        self.kv = {}
        self.platform_manager = SimpleNamespace(platform_insts=[])
        self.send_message = AsyncMock(return_value=True)
        self.html = AsyncMock(return_value="https://images.example/agy.jpg")
        self.get_using_provider = lambda: None


class Star:
    def __init__(self, context):
        self.context = context
        self.put_kv_data = AsyncMock(side_effect=self._put_kv_data)

    async def get_kv_data(self, key, default=None):
        return deepcopy(self.context.kv.get(key, default))

    async def _put_kv_data(self, key, value):
        self.context.kv[key] = deepcopy(value)

    async def html_render(self, *args, **kwargs):
        return await self.context.html(*args, **kwargs)


class Config(dict):
    def __init__(self, **values):
        super().__init__(values)
        self.saves = 0

    def save_config(self):
        self.saves += 1


def _register(meta):
    def decorator(function):
        function.filter_meta = meta
        return function
    return decorator


def _install_stubs():
    modules = {key: ModuleType(key) for key in (
        "astrbot", "astrbot.api", "astrbot.api.event", "astrbot.api.star",
    )}
    for key, module in modules.items():
        module.__dict__["__path__"] = []
        parent, _, name = key.rpartition(".")
        if parent:
            setattr(modules[parent], name, module)
    api, event, star = (modules[f"astrbot.api{suffix}"] for suffix in ("", ".event", ".star"))
    api.AstrBotConfig = Config
    api.logger = logging.getLogger("astrbot.tests")
    event.AstrMessageEvent = AstrMessageEvent
    event.MessageChain = MessageChain
    event.filter = SimpleNamespace(
        command=lambda name, alias: _register((name, alias)),
        event_message_type=_register,
        EventMessageType=SimpleNamespace(GROUP_MESSAGE="group"),
    )
    star.Context = Context
    star.Star = Star
    sys.modules.update(modules)


_install_stubs()


@pytest.fixture
def now():
    return datetime(2026, 12, 1, 7, 20, tzinfo=timezone.utc)


@pytest.fixture
def origin():
    return "onebot:GroupMessage:123"


@pytest.fixture
def status_payload():
    source = {"type": "x_post", "author": "team", "url": "https://x.com/team/status/100"}
    date = "2026-12-01T06:19:52Z"
    return {
        "data": {
            "latest_reset": {
                "id": "100", "announced_at": date, "kind": "weekly", "models": ["gemini", "argon"],
                "plans": ["paid"], "trigger": "model_launch", "limit_change": None, "note": "More capacity.",
                "text": "Reset complete!", "source": deepcopy(source),
                "sources": [{
                    "id": "100", "author": "team", "url": source["url"],
                    "posted_at": date, "role": "primary",
                }],
            },
            "scheduled_reset": {
                "id": "101", "status": "scheduled", "announced_at": date, "text": "We plan to reset.",
                "source": deepcopy(source),
            },
            "active_watch": {
                "level": "strong", "reason": "model_launch", "reset_chance_percent": None,
                "observed_at": date, "expires_at": "2026-12-01T23:19:52Z",
                "rule": "Watch the rollout.", "track_record": "The signal matched prior events.",
                "text": "Launch underway.", "source": deepcopy(source),
            },
            "stats": {
                "total": 18, "last_reset_at": date, "days_since_last": 0,
                "avg_interval_days": 11.4, "median_interval_days": 7, "longest_gap_days": 44,
            },
        },
        "meta": {"api_version": "v1", "generated_at": "2026-12-01T07:20:00Z"},
    }


@pytest.fixture
def plugin(monkeypatch, now, origin):
    from astrbot_plugin_agy_pulse import main
    from astrbot_plugin_agy_pulse.samples import sample_data

    monkeypatch.setattr(main, "utc_now", lambda: now)
    plugin = main.AgYPulse(
        Context(), Config(group_ids=[origin], query_output="text", notification_output="text"),
    )
    status, history = sample_data(now)
    plugin.client.status = AsyncMock(return_value=status)
    plugin.client.history = AsyncMock(return_value=history)
    return plugin
