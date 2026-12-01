import asyncio
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_agy_pulse import main
from astrbot_plugin_agy_pulse.settings import group_allowed
from conftest import AstrMessageEvent


def persisted(plugin):
    return plugin.context.kv[main.STATE_KEY]["cursors"]


def messages(plugin):
    return [call.args[1].text for call in plugin.context.send_message.await_args_list]


def next_snapshot(status, now, *, watch="strong"):
    return replace(
        status,
        latest_reset=replace(status.latest_reset, id="102", announced_at=now),
        scheduled_reset=replace(status.scheduled_reset, id="103", announced_at=now),
        active_watch=replace(status.active_watch, level=watch),
    )


@pytest.mark.asyncio
async def test_first_poll_baselines_reset_but_sends_signals_and_persists(plugin, origin, now):
    await plugin.poll_once()
    cursor = persisted(plugin)[origin]
    assert cursor["reset_initialized"]
    assert cursor["reset_id"] == "100"
    assert cursor["reset_at"] == (now - timedelta(days=2)).isoformat()
    assert cursor["scheduled_id"] == "101"
    assert cursor["watch_key"].startswith("strong|")
    assert len(messages(plugin)) == 2
    assert "预定重置承诺" in messages(plugin)[0]
    assert "强预警" in messages(plugin)[1]
    assert all("https://agyresets.com/" in text for text in messages(plugin))

    restarted = main.AgYPulse(plugin.context, plugin.config)
    restarted.client.status = plugin.client.status
    await restarted.poll_once()
    assert len(messages(plugin)) == 2

    original = plugin.client.status.return_value
    plugin.client.status.return_value = next_snapshot(original, now)
    await restarted.poll_once()
    assert len(messages(plugin)) == 4
    assert "已确认重置" in messages(plugin)[2]
    assert persisted(plugin)[origin]["reset_id"] == "102"

    plugin.client.status.return_value = replace(
        original, scheduled_reset=None, active_watch=None,
    )
    await restarted.poll_once()
    assert len(messages(plugin)) == 4
    assert persisted(plugin)[origin]["reset_id"] == "102"


@pytest.mark.asyncio
async def test_empty_first_reset_baselines_then_delivers_first_announcement(plugin, origin):
    original = plugin.client.status.return_value
    plugin.client.status.return_value = replace(
        original, latest_reset=None, scheduled_reset=None, active_watch=None,
    )
    await plugin.poll_once()
    assert persisted(plugin)[origin]["reset_initialized"]
    assert persisted(plugin)[origin]["reset_id"] is None
    assert not messages(plugin)
    plugin.client.status.return_value = replace(original, scheduled_reset=None, active_watch=None)
    await plugin.poll_once()
    assert len(messages(plugin)) == 1


@pytest.mark.asyncio
async def test_disabled_categories_advance_independently_with_no_replay(plugin, origin, now):
    plugin.config.update(notify_reset=False, notify_scheduled=False, notify_watch=False)
    await plugin.poll_once()
    newer = next_snapshot(plugin.client.status.return_value, now, watch="elevated")
    plugin.client.status.return_value = replace(
        newer, active_watch=replace(newer.active_watch, observed_at=now),
    )
    await plugin.poll_once()
    cursor = persisted(plugin)[origin]
    assert cursor["reset_id"] == "102"
    assert cursor["scheduled_id"] == "103"
    assert cursor["watch_key"].startswith("elevated|")
    assert not messages(plugin)
    plugin.config.update(notify_reset=True, notify_scheduled=True, notify_watch=True, watch_min_level="elevated")
    await plugin.poll_once()
    assert not messages(plugin)
    status = plugin.client.status.return_value
    plugin.client.status.return_value = replace(status, active_watch=replace(status.active_watch, level="strong"))
    await plugin.poll_once()
    assert len(messages(plugin)) == 1 and "强预警" in messages(plugin)[0]


@pytest.mark.asyncio
async def test_watch_threshold_expiry_and_upgrade(plugin, origin, now):
    original = plugin.client.status.return_value
    mild = replace(original.active_watch, level="elevated")
    plugin.client.status.return_value = replace(original, scheduled_reset=None, active_watch=mild)
    await plugin.poll_once()
    assert not messages(plugin)
    assert persisted(plugin)[origin]["watch_key"] is None
    plugin.config["watch_min_level"] = "elevated"
    await plugin.poll_once()
    assert len(messages(plugin)) == 1
    plugin.client.status.return_value = replace(original, scheduled_reset=None)
    await plugin.poll_once()
    assert len(messages(plugin)) == 2
    plugin.client.status.return_value = replace(
        original, scheduled_reset=None,
        active_watch=replace(original.active_watch, observed_at=now - timedelta(minutes=1), expires_at=now),
    )
    await plugin.poll_once()
    assert len(messages(plugin)) == 2


@pytest.mark.asyncio
async def test_false_exception_and_timeout_retry_only_unsent_group(plugin, origin, now, monkeypatch):
    other = "onebot:GroupMessage:456"
    plugin.config["group_ids"].append(other)
    original = replace(plugin.client.status.return_value, scheduled_reset=None, active_watch=None)
    plugin.client.status.return_value = original
    await plugin.poll_once()
    plugin.client.status.return_value = replace(
        original, latest_reset=replace(original.latest_reset, id="102", announced_at=now),
    )
    outcomes = iter([False, RuntimeError("adapter failure"), "timeout", True])

    async def send(group, message):
        if group == other:
            return True
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome == "timeout":
            await asyncio.Event().wait()
        return outcome

    monkeypatch.setattr(main, "SEND_TIMEOUT", 0.01)
    plugin.context.send_message.side_effect = send
    for _ in range(3):
        await plugin.poll_once()
        assert persisted(plugin)[origin]["reset_id"] == "100"
        assert persisted(plugin)[other]["reset_id"] == "102"
    await plugin.poll_once()
    assert persisted(plugin)[origin]["reset_id"] == "102"
    assert [call.args[0] for call in plugin.context.send_message.await_args_list].count(other) == 1


@pytest.mark.asyncio
async def test_scheduled_and_watch_failed_send_cursors_stay_separate(plugin, origin):
    plugin.context.send_message.side_effect = [False, True, True]
    await plugin.poll_once()
    first = persisted(plugin)[origin].copy()
    assert first["scheduled_id"] is None
    assert first["watch_key"]
    await plugin.poll_once()
    assert persisted(plugin)[origin]["scheduled_id"] == "101"
    assert persisted(plugin)[origin]["watch_key"] == first["watch_key"]
    assert len(messages(plugin)) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes", [31, -6])
async def test_stale_snapshots_neither_send_nor_advance(plugin, now, minutes):
    good = plugin.client.status.return_value
    plugin.client.status.return_value = replace(good, meta=replace(good.meta, generated_at=now - timedelta(minutes=minutes)))
    await plugin.poll_once()
    assert not plugin.context.kv
    plugin.context.send_message.assert_not_called()
    plugin.client.status.return_value = good
    await plugin.poll_once()
    assert len(messages(plugin)) == 2


@pytest.mark.asyncio
async def test_no_targets_or_disabled_skips_api(plugin):
    plugin.config.update(group_ids=["123", "bogus:FriendMessage:123"])
    await plugin.poll_once()
    plugin.config.update(group_ids=["onebot:GroupMessage:123"], enabled=False)
    await plugin.poll_once()
    plugin.client.status.assert_not_called()


@pytest.mark.parametrize(("mode", "entries", "expected"), [
    ("whitelist", ["123"], True),
    ("whitelist", [123], True),
    ("whitelist", ["onebot:GroupMessage:123"], True),
    ("whitelist", ["another:GroupMessage:123"], False),
    ("whitelist", ["1234"], False),
    ("whitelist", [], False),
    ("blacklist", ["123"], False),
    ("blacklist", ["another:GroupMessage:123"], True),
    ("blacklist", [], True),
])
def test_group_modes_and_entry_matching(mode, entries, expected, origin):
    assert group_allowed(dict(group_mode=mode, group_ids=entries), origin) is expected
    assert not group_allowed(dict(group_mode=mode, group_ids=entries), "onebot:FriendMessage:123")


@pytest.mark.asyncio
async def test_onebot_discovery_throttle_and_group_event_persistence(plugin, origin, monkeypatch):
    list_groups = AsyncMock(return_value={"data": [{"group_id": 123}, {"group_id": "bad"}]})
    client = SimpleNamespace(get_group_list=list_groups)
    onebot = SimpleNamespace(
        meta=lambda: SimpleNamespace(name="aiocqhttp", id="onebot"), get_client=lambda: client,
    )
    discord = SimpleNamespace(meta=lambda: SimpleNamespace(name="discord", id="discord"))
    plugin.context.platform_manager.platform_insts = [discord, onebot]
    plugin.config["group_ids"] = ["123"]
    ticks = [100]
    monkeypatch.setattr(main, "monotonic", lambda: ticks[0])
    await plugin.poll_once()
    await plugin.poll_once()
    list_groups.assert_awaited_once()
    assert plugin.context.kv[main.STATE_KEY]["known_groups"] == [origin]
    assert plugin.client.status.await_count == 2
    ticks[0] += 600
    await plugin.poll_once()
    assert list_groups.await_count == 2
    await plugin.remember_group(AstrMessageEvent(
        "message", "onebot:GroupMessage:user_123", group_id="123", platform="aiocqhttp",
    ))
    assert plugin.context.kv[main.STATE_KEY]["known_groups"] == [origin]
    await plugin.remember_group(AstrMessageEvent("message", "discord:GroupMessage:456"))
    assert plugin.context.kv[main.STATE_KEY]["known_groups"] == ["discord:GroupMessage:456", origin]


@pytest.mark.asyncio
async def test_new_subscription_baselines_reset_without_resetting_signal_cursors(plugin, origin, now):
    await plugin.poll_once()
    old = dict(persisted(plugin)[origin])
    await plugin._subscription(origin, False)
    plugin.client.status.return_value = next_snapshot(plugin.client.status.return_value, now)
    await plugin._subscription(origin, True)
    await plugin.poll_once()
    new = persisted(plugin)[origin]
    assert new["reset_id"] == "102"
    assert new["scheduled_id"] == "103"
    assert new["watch_key"] == old["watch_key"]
    assert len(messages(plugin)) == 3 and "预定重置承诺" in messages(plugin)[-1]


@pytest.mark.asyncio
async def test_snapshot_and_watch_rechecked_after_rendering(plugin, now, monkeypatch):
    original = replace(plugin.client.status.return_value, scheduled_reset=None)
    plugin.client.status.return_value = original
    plugin.config["notification_output"] = "image"
    monkeypatch.setattr(main, "utc_now", lambda: now)

    async def delayed_render(_data):
        monkeypatch.setattr(main, "utc_now", lambda: now + timedelta(minutes=31))
        return "https://images.example/agy.jpg"

    monkeypatch.setattr(plugin.renderer, "image", delayed_render)
    await plugin.poll_once()
    assert not messages(plugin)


@pytest.mark.asyncio
async def test_lifecycle_starts_and_cancels_polling(plugin):
    plugin.config["enabled"] = False
    await plugin.initialize()
    task = plugin._task
    await plugin.initialize()
    assert plugin._task is task
    await plugin.terminate()
    assert task.cancelled()
    assert plugin._task is None
