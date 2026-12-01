from dataclasses import replace
from datetime import timedelta

import pytest

from astrbot_plugin_agy_pulse.client import UpstreamError
from conftest import AstrMessageEvent


async def run(plugin, text, origin, admin=False):
    replies = [result async for result in plugin.agy(AstrMessageEvent(text, origin, admin))]
    assert len(replies) == 1
    return replies[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("command", "expected"), [
    ("/agy", "本群通知：已订阅"),
    ("agy 状态", "重置状态"),
    ("agy重置 status", "累计次数"),
    ("antigravity 上次", "上次重置详情"),
    ("agy last", "已确认重置"),
    ("agy 历史", "时间线"),
    ("agy history", "付费用户"),
    ("agy 预警", "触发规则"),
    ("agy 预告", "观察截至"),
    ("agy watch", "预定重置承诺"),
    ("agy 帮助", "/agy 订阅"),
    ("agy help", "英文子命令"),
    ("agy unexpected", "未知子命令"),
    ("agy status extra", "参数过多"),
])
async def test_public_commands(plugin, origin, command, expected):
    result = await run(plugin, command, origin)
    assert expected in result.text


@pytest.mark.asyncio
async def test_decorators_are_registered_as_specified(plugin):
    assert plugin.agy.filter_meta == ("agy", {"agy重置", "antigravity"})
    assert plugin.remember_group.filter_meta == "group"


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["订阅", "取消", "测试", "subscribe", "unsubscribe", "test"])
async def test_admin_command_permissions(plugin, origin, command):
    assert "仅限 AstrBot 管理员" in (await run(plugin, f"agy {command}", origin)).text
    private = "onebot:FriendMessage:123"
    assert "请在群聊" in (await run(plugin, f"agy {command}", private, admin=True)).text
    assert plugin.config.saves == 0 and not plugin.context.kv


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["whitelist", "blacklist"])
async def test_subscribe_unsubscribe_update_config_in_both_modes(plugin, origin, mode):
    plugin.config.update(group_mode=mode, group_ids=[] if mode == "whitelist" else ["123"])
    assert "已订阅" in (await run(plugin, "agy 订阅", origin, True)).text
    assert plugin.config["group_ids"] == ([origin] if mode == "whitelist" else [])
    assert "已取消" in (await run(plugin, "agy unsubscribe", origin, True)).text
    assert plugin.config["group_ids"] == ([] if mode == "whitelist" else [origin])
    assert plugin.config.saves == 2
    await run(plugin, "agy 取消", origin, True)
    assert plugin.config.saves == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("variant", "expected"), [
    ("测试 重置", "已确认重置"),
    ("test reset", "已确认重置"),
    ("测试 预定", "预定重置承诺"),
    ("test scheduled", "预定重置承诺"),
    ("测试 预告", "重置预警观察"),
    ("test watch", "重置预警观察"),
])
async def test_test_commands_force_card_without_fetching_or_writing(plugin, origin, variant, expected):
    plugin.config["send_source_links"] = False
    result = await run(plugin, "agy " + variant, origin, True)
    assert result.chain[0] == ("image", "https://images.example/agy.jpg")
    assert result.text == "Data from agyresets.com · https://agyresets.com/"
    args = plugin.context.html.await_args.args
    assert args[1]["banner"].startswith("测试示例")
    assert args[1]["title"] == expected
    plugin.client.status.assert_not_awaited()
    plugin.client.history.assert_not_awaited()
    plugin.put_kv_data.assert_not_awaited()
    plugin.context.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["agy test wrong", "agy 测试 重置 多余"])
async def test_bad_test_types(plugin, origin, command):
    assert "用法" in (await run(plugin, command, origin, True)).text
    plugin.context.html.assert_not_awaited()


@pytest.mark.asyncio
async def test_query_only_stale_warning_and_status_when_disabled(plugin, origin, now):
    plugin.config["enabled"] = False
    status = plugin.client.status.return_value
    plugin.client.status.return_value = replace(status, meta=replace(status.meta, generated_at=now - timedelta(minutes=31)))
    assert "仅供查询" in (await run(plugin, "agy", origin)).text
    assert "总开关已关闭" in (await run(plugin, "agy", origin)).text
    assert "本会话为私聊" in (await run(plugin, "agy", "onebot:FriendMessage:123")).text
    plugin.client.history.side_effect = UpstreamError("upstream timeout")
    assert "暂时不可用" in (await run(plugin, "agy history", origin)).text


@pytest.mark.asyncio
async def test_attribution_stays_when_post_links_hidden(plugin, origin, now):
    status = plugin.client.status.return_value
    reset = replace(status.latest_reset, source=replace(status.latest_reset.source, url="https://x.com/team/status/100"))
    plugin.client.status.return_value = replace(status, latest_reset=reset)
    assert "https://x.com/team/status/100" in (await run(plugin, "agy last", origin)).text
    plugin.config["send_source_links"] = False
    result = await run(plugin, "agy last", origin)
    assert "https://x.com/" not in result.text
    assert "https://agyresets.com/" in result.text
