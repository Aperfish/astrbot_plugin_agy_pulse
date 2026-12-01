import asyncio
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from astrbot_plugin_agy_pulse import client as client_module
from astrbot_plugin_agy_pulse import main
from astrbot_plugin_agy_pulse.client import AgYClient, UpstreamError
from astrbot_plugin_agy_pulse.models import Status
from conftest import AstrMessageEvent
from test_models_client import Response, Session


@pytest.mark.asyncio
async def test_upstream_extensions_survive_into_query_and_poll(plugin, status_payload, now, origin):
    reset = status_payload["data"]["latest_reset"]
    reset.update(kind="campaign", trigger="holiday", announced_at="2026-12-01T14:19:52+08:00")
    reset["source"]["type"] = "federated_post"
    reset["sources"][0].update(role="cross_post", url="https://x.com/team/status/102")
    watch = status_payload["data"]["active_watch"]
    watch.update(reason="future_reason", reset_chance_percent=97)
    status_payload["meta"]["generated_at"] = "2026-12-01T02:20:00-05:00"
    status = Status.parse(status_payload)
    assert status.meta.generated_at == now
    assert status.latest_reset.announced_at.isoformat() == "2026-12-01T06:19:52+00:00"
    plugin.client.status.return_value = status
    replies = [reply async for reply in plugin.agy(AstrMessageEvent("agy", origin))]
    for label in ("campaign", "holiday", "cross_post", "future_reason"):
        assert label in replies[0].text
    assert "97%" not in replies[0].text

    await plugin.poll_once()
    sent = [call.args[1].text for call in plugin.context.send_message.await_args_list]
    assert len(sent) == 2
    assert "future_reason" in sent[-1] and "97%" not in sent[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["bot /agy 历史", "@Bot !AGY 历史", "bot ！agy重置 历史",
                                 "bot .antigravity 历史", "bot 、agy 历史"])
async def test_wake_prefix_does_not_shift_subcommand(plugin, origin, raw):
    replies = [reply async for reply in plugin.agy(AstrMessageEvent(raw, origin))]
    assert "近期重置时间线" in replies[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_origin", ["discord:GroupMessage:person_123", "discord:OtherMessage:person_123"])
async def test_subscription_and_discovery_canonicalize_non_onebot_groups(plugin, raw_origin):
    plugin.config["group_ids"] = []
    event = AstrMessageEvent("@Bot agy 订阅", raw_origin, admin=True, group_id="123", platform="discord")
    event.get_platform_id = lambda: "discord"
    replies = [reply async for reply in plugin.agy(event)]
    expected = "discord:GroupMessage:123"
    assert "已订阅" in replies[0].text
    assert plugin.config["group_ids"] == [expected]
    await plugin.remember_group(event)
    assert plugin.context.kv[main.STATE_KEY]["known_groups"] == [expected]


@pytest.mark.asyncio
async def test_discovery_recovers_when_platform_registers_late(plugin, monkeypatch):
    clock = [100]
    monkeypatch.setattr(main, "monotonic", lambda: clock[0])
    plugin.config.update(group_ids=["123"], poll_interval=75)
    await plugin.poll_once()
    plugin.client.status.assert_not_awaited()
    bot = SimpleNamespace(
        call_action=AsyncMock(return_value=[{"group_id": 123}]),
        get_group_list=AsyncMock(side_effect=AssertionError("must prefer call_action")),
    )
    plugin.context.platform_manager.platform_insts = [
        SimpleNamespace(meta=lambda: SimpleNamespace(name="aiocqhttp", id="onebot"), get_client=lambda: bot),
    ]
    clock[0] += 74
    await plugin.poll_once()
    bot.call_action.assert_not_awaited()
    clock[0] += 1
    await plugin.poll_once()
    bot.call_action.assert_awaited_once_with("get_group_list")
    bot.get_group_list.assert_not_awaited()
    plugin.client.status.assert_awaited_once()


@pytest.mark.asyncio
async def test_discovery_retries_partial_failure_and_logs_warning(plugin, monkeypatch, caplog):
    clock = [100]
    monkeypatch.setattr(main, "monotonic", lambda: clock[0])
    plugin.config.update(group_ids=["123", "456"], poll_interval=60)
    stable = AsyncMock(return_value=[{"group_id": 123}])
    recovering = AsyncMock(side_effect=[RuntimeError("not connected"), {"data": [{"group_id": 456}]}])
    plugin.context.platform_manager.platform_insts = [
        SimpleNamespace(
            meta=lambda: SimpleNamespace(name="aiocqhttp", id="onebot"),
            get_client=lambda: SimpleNamespace(get_group_list=stable),
        ),
        SimpleNamespace(
            meta=lambda: SimpleNamespace(name="aiocqhttp", id="secondary"),
            get_client=lambda: SimpleNamespace(call_action=recovering),
        ),
    ]
    await plugin.poll_once()
    assert any(record.levelname == "WARNING" and "RuntimeError" in record.message for record in caplog.records)
    assert plugin.context.kv[main.STATE_KEY]["known_groups"] == ["onebot:GroupMessage:123"]
    clock[0] += 60
    await plugin.poll_once()
    assert recovering.await_count == stable.await_count == 2
    assert plugin.context.kv[main.STATE_KEY]["known_groups"] == [
        "onebot:GroupMessage:123", "secondary:GroupMessage:456",
    ]
    clock[0] += 599
    await plugin.poll_once()
    assert recovering.await_count == 2


@pytest.mark.asyncio
async def test_endpoints_run_independently_while_status_is_backing_off(monkeypatch, status_payload):
    history = {"data": [], "pagination": {"has_more": False, "next_cursor": None}, "meta": status_payload["meta"]}
    retry_started = asyncio.Event()
    release_retry = asyncio.Event()
    statuses = iter([Response(503), Response(200, status_payload)])

    async def pause(_):
        retry_started.set()
        await release_retry.wait()

    fake_session = SimpleNamespace(
        get=lambda url, **kwargs: Response(200, history) if url.endswith("/resets") else next(statuses),
    )
    client = AgYClient({})
    monkeypatch.setattr(client, "session", lambda: fake_session)
    monkeypatch.setattr(client_module.asyncio, "sleep", pause)
    status = asyncio.create_task(client.status())
    try:
        await asyncio.wait_for(retry_started.wait(), 0.5)
        records = await asyncio.wait_for(client.history(), 0.5)
        assert not records.resets
        assert not status.done()
    finally:
        release_retry.set()
        await status


@pytest.mark.asyncio
@pytest.mark.parametrize(("method_name", "failure"), [
    ("status", 503), ("status", 429), ("history", aiohttp.ClientConnectionError),
])
async def test_cached_fallback_is_marked_and_only_available_to_queries(
    monkeypatch, status_payload, method_name, failure,
):
    now = [100]
    monkeypatch.setattr(client_module, "monotonic", lambda: now[0])
    payload = status_payload if method_name == "status" else {
        "data": [status_payload["data"]["latest_reset"]],
        "pagination": {"has_more": False, "next_cursor": None}, "meta": status_payload["meta"],
    }
    response = failure() if isinstance(failure, type) else Response(failure, headers={"Retry-After": "90"})
    session = Session(Response(200, payload), response, Response(200, payload))
    client = AgYClient({})
    monkeypatch.setattr(client, "session", lambda: session)
    monkeypatch.setattr(client, "RETRY_ATTEMPTS", 1)
    fetch = getattr(client, method_name)

    fresh = await fetch()
    now[0] += 60
    cached = await fetch(allow_stale=True)
    assert cached.meta.generated_at == fresh.meta.generated_at
    assert cached.meta.cached_after_error and not fresh.meta.cached_after_error
    assert (await fetch(allow_stale=True)).meta.cached_after_error
    with pytest.raises(UpstreamError, match="退避"):
        await fetch()
    assert len(session.requests) == 2
    now[0] += 91
    assert not (await fetch()).meta.cached_after_error
    assert len(session.requests) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(("query", "output"), [("status", "text"), ("history", "image")])
async def test_query_surfaces_fallback_but_poll_never_pushes_it(
    plugin, origin, now, monkeypatch, status_payload, query, output,
):
    clock = [100]
    monkeypatch.setattr(client_module, "monotonic", lambda: clock[0])
    history = {"data": [status_payload["data"]["latest_reset"]],
               "pagination": {"has_more": False, "next_cursor": None}, "meta": status_payload["meta"]}
    payload = status_payload if query == "status" else history
    session = Session(Response(200, payload), Response(503))
    plugin.client = AgYClient(plugin.config)
    plugin.client.RETRY_ATTEMPTS = 1
    monkeypatch.setattr(plugin.client, "session", lambda: session)
    await getattr(plugin.client, query)()
    clock[0] += 60
    plugin.config["query_output"] = output
    replies = [reply async for reply in plugin.agy(AstrMessageEvent(f"agy {query}", origin))]
    warning = "上游暂时不可用，以下为缓存数据"
    if output == "image":
        assert warning in plugin.context.html.await_args.args[1]["warning"]
    else:
        assert warning in replies[0].text
        with pytest.raises(UpstreamError):
            await plugin.poll_once()
        plugin.context.send_message.assert_not_called()
        assert not plugin.context.kv


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["agy 测试", "agy 测试 全部", "agy test all"])
@pytest.mark.parametrize("source_links", [True, False])
async def test_all_sends_three_in_order_with_actual_hero_tones(plugin, origin, command, source_links):
    plugin.config["send_source_links"] = source_links
    replies = [reply async for reply in plugin.agy(AstrMessageEvent(command, origin, admin=True))]
    cards = [call.args[1] for call in plugin.context.html.await_args_list]
    assert len(replies) == 3
    assert [card["tone"] for card in cards] == ["reset", "scheduled", "strong"]
    assert all("测试示例" in card["banner"] for card in cards)
    for reply, kind in zip(replies, ("reset", "scheduled", "watch")):
        assert reply.chain[0][0] == "image" and "https://agyresets.com/" in reply.text
        assert (f"https://example.com/agy-pulse-demo/{kind}" in reply.text) is source_links
    plugin.client.status.assert_not_awaited()
    plugin.client.history.assert_not_awaited()
    plugin.put_kv_data.assert_not_awaited()
