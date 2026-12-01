from dataclasses import replace
from datetime import timedelta

import pytest

from astrbot_plugin_agy_pulse import main


@pytest.mark.asyncio
async def test_interleaved_signal_snapshots_keep_their_own_delivery_keys(plugin, origin, now):
    original = plugin.client.status.return_value
    plugin.config["watch_min_level"] = "elevated"
    mild = replace(original, active_watch=replace(original.active_watch, level="elevated"))
    plugin.client.status.return_value = mild
    await plugin.poll_once()
    newer = replace(original, scheduled_reset=replace(original.scheduled_reset, id="103"))
    plugin.client.status.return_value = newer
    await plugin.poll_once()
    assert plugin.context.send_message.await_count == 4

    restarted = main.AgYPulse(plugin.context, plugin.config)
    restarted.client.status = plugin.client.status
    plugin.client.status.return_value = mild
    await restarted.poll_once()
    plugin.client.status.return_value = newer
    await restarted.poll_once()
    assert plugin.context.send_message.await_count == 4
    cursor = plugin.context.kv[main.STATE_KEY]["cursors"][origin]
    assert cursor["scheduled_id"] == "103"
    assert cursor["watch_key"].startswith("strong|")


@pytest.mark.asyncio
async def test_list_edit_readding_group_silently_baselines_reset(plugin, origin, now):
    original = replace(plugin.client.status.return_value, scheduled_reset=None, active_watch=None)
    plugin.client.status.return_value = original
    await plugin.poll_once()

    plugin.config["group_ids"] = []
    await plugin.poll_once()
    assert plugin.client.status.await_count == 1
    plugin.config["group_ids"] = [origin]
    new = replace(original, latest_reset=replace(original.latest_reset, id="102", announced_at=now))
    plugin.client.status.return_value = new
    await plugin.poll_once()
    plugin.context.send_message.assert_not_called()
    assert plugin.context.kv[main.STATE_KEY]["cursors"][origin]["reset_id"] == "102"


@pytest.mark.asyncio
async def test_watch_expiring_during_render_is_not_sent(plugin, now, monkeypatch):
    status = plugin.client.status.return_value
    watch = replace(status.active_watch, expires_at=now + timedelta(seconds=1))
    plugin.client.status.return_value = replace(status, scheduled_reset=None, active_watch=watch)
    plugin.config["notification_output"] = "image"

    async def delayed_render(_):
        monkeypatch.setattr(main, "utc_now", lambda: now + timedelta(seconds=1))
        return "https://images.example/agy.jpg"

    monkeypatch.setattr(plugin.renderer, "image", delayed_render)
    await plugin.poll_once()
    plugin.context.send_message.assert_not_called()
