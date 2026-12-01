import asyncio
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from jinja2 import Environment
import pytest

from astrbot_plugin_agy_pulse import card_renderer, translator
from astrbot_plugin_agy_pulse.card_renderer import CardRenderer, RENDER_OPTIONS
from astrbot_plugin_agy_pulse.translator import Translator
from conftest import AstrMessageEvent


@pytest.mark.asyncio
async def test_html_escapes_data_exactly_once_and_uses_correct_options(plugin, now):
    status = plugin.client.status.return_value
    reset = replace(status.latest_reset, text='<img src="evil" onerror="alert(1)"> & <b>bold</b>')
    view = await plugin.presentation.event("reset", reset, status.meta, now)
    result = await plugin.renderer.image(view.data)
    assert result == "https://images.example/agy.jpg"
    template, escaped = plugin.context.html.await_args.args
    assert plugin.context.html.await_args.kwargs == {"return_url": True, "options": RENDER_OPTIONS}
    assert RENDER_OPTIONS == {
        "viewport_width": 760, "type": "jpeg", "quality": 95, "full_page": True,
        "animations": "disabled", "timeout": 10000,
    }
    assert escaped["entries"][0]["quote"].startswith("&lt;img src=&quot;evil&quot;")
    for autoescape in (True, False):
        html = Environment(autoescape=autoescape).from_string(template).render(**escaped)
        assert "<img" not in html and "&amp;lt;" not in html
        assert "&amp; &lt;b&gt;bold&lt;/b&gt;" in html
        assert '<a href="https://agyresets.com/">agyresets.com</a>' in html
        assert "<script" not in html and "<link" not in html and "@import" not in html


@pytest.mark.asyncio
async def test_card_cache_coalesces_expires_and_evicts_lru(monkeypatch):
    render = AsyncMock(return_value="https://images.example/agy.jpg")
    renderer = CardRenderer(render)
    monkeypatch.setattr(renderer, "CAPACITY", 2)
    clock = [20]
    monkeypatch.setattr(card_renderer, "monotonic", lambda: clock[0])
    await asyncio.gather(renderer.image({"title": "a"}), renderer.image({"title": "a"}))
    assert render.await_count == 1
    await renderer.image({"title": "b"})
    await renderer.image({"title": "a"})
    await renderer.image({"title": "c"})
    await renderer.image({"title": "b"})
    assert render.await_count == 4
    clock[0] += 60
    await renderer.image({"title": "b"})
    assert render.await_count == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["exception", "timeout", "invalid_url"])
async def test_image_failures_fallback_to_full_text_and_open_circuit(plugin, origin, monkeypatch, failure):
    clock = [20]
    monkeypatch.setattr(card_renderer, "monotonic", lambda: clock[0])
    monkeypatch.setattr(plugin.renderer, "TIMEOUT", 0.01)
    plugin.config["query_output"] = "image"
    if failure == "exception":
        plugin.context.html.side_effect = OSError("offline")
    elif failure == "timeout":
        async def timeout(*args, **kwargs):
            await asyncio.Event().wait()
        plugin.context.html.side_effect = timeout
    else:
        plugin.context.html.return_value = "file:///tmp/invalid.jpg"
    event = AstrMessageEvent("agy last", origin)
    first = [item async for item in plugin.agy(event)][0]
    assert "Sample announcement" in first.text
    assert "说明" in first.text and "Data from agyresets.com" in first.text

    plugin.context.html.side_effect = None
    plugin.context.html.return_value = "https://images.example/response.jpg"
    clock[0] += 59
    assert [item async for item in plugin.agy(event)][0].chain[0][0] == "text"
    plugin.context.html.assert_awaited_once()
    clock[0] += 1
    assert [item async for item in plugin.agy(event)][0].chain[0][0] == "image"
    assert plugin.context.html.await_count == 2


@pytest.mark.asyncio
async def test_translation_off_and_fractional_timezone(plugin, now):
    assert await plugin.translator.translate("original") == "original"
    plugin.config["utc_offset"] = 5.5
    assert plugin.presentation.format_time(now) == "2026-12-01 12:50 UTC+05:30"
    plugin.config["utc_offset"] = 18
    assert "UTC+14:00" in plugin.presentation.format_time(now)


@pytest.mark.asyncio
async def test_legacy_astrbot_provider_translation_coalesces_and_expires(monkeypatch):
    calls = []

    async def text_chat(prompt, session_id, contexts, image_urls, func_tool, system_prompt):
        assert session_id is None and contexts == [] and image_urls == [] and func_tool is None
        assert "Simplified Chinese" in system_prompt
        calls.append(prompt)
        return SimpleNamespace(completion_text="译文")

    context = SimpleNamespace(get_using_provider=lambda: SimpleNamespace(text_chat=text_chat))
    service = Translator(context, {"translation_mode": "astrbot_llm"}, None)
    ticks = [30]
    monkeypatch.setattr(translator, "monotonic", lambda: ticks[0])
    assert await asyncio.gather(service.translate("source"), service.translate("source")) == ["译文", "译文"]
    assert await service.translate("source") == "译文"
    assert calls == ["source"]
    ticks[0] += 24 * 60 * 60
    await service.translate("source")
    assert calls == ["source", "source"]


@pytest.mark.asyncio
async def test_async_provider_signature_and_original_toggle(plugin, now):
    async def chat(prompt, /):
        assert 'Return only the translation.' in prompt
        return "简体中文"

    plugin.context.get_using_provider_async = AsyncMock(return_value=SimpleNamespace(text_chat=chat))
    plugin.config["translation_mode"] = "astrbot_llm"
    status = plugin.client.status.return_value
    view = await plugin.presentation.event("reset", status.latest_reset, status.meta, now)
    assert "简体中文" in view.text() and "说明原文" in view.text() and "Sample announcement" in view.text()
    plugin.config["show_original_with_translation"] = False
    updated = await plugin.presentation.event("reset", status.latest_reset, status.meta, now)
    assert "简体中文" in updated.text() and "Sample announcement" not in updated.text()
    assert plugin.context.get_using_provider_async.await_count == 2


class CompatibleResponse:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def json(self):
        return {"choices": [{"message": {"content": "测试译文"}}]}


@pytest.mark.asyncio
@pytest.mark.parametrize("base", ["https://llm.example/v1/", "https://llm.example/v1/chat/completions"])
async def test_openai_compatible_uses_shared_session_proxy_and_cache(base):
    calls = []

    def post(url, **kwargs):
        calls.append((str(url), kwargs))
        return CompatibleResponse()

    shared_session = SimpleNamespace(post=post)
    client = SimpleNamespace(proxy="http://proxy.example", session=lambda: shared_session)
    config = {
        "translation_mode": "openai_compatible", "translate_api_base": base,
        "translate_model": "test-model", "translate_api_key": "fake-key",
    }
    service = Translator(None, config, client)
    assert await service.translate("source") == "测试译文"
    assert await service.translate("source") == "测试译文"
    (url, options), = calls
    assert url == "https://llm.example/v1/chat/completions"
    assert options["headers"] == {"Authorization": "Bearer fake-key"}
    assert options["proxy"] == client.proxy
    assert not options["allow_redirects"]
    assert options["json"]["model"] == "test-model"
    assert options["json"]["messages"][1] == {"role": "user", "content": "source"}


@pytest.mark.asyncio
async def test_translation_missing_provider_failures_and_timeout_return_original(plugin):
    plugin.config.update(translation_mode="astrbot_llm", translate_timeout=0.01)
    assert await plugin.translator.translate("source") == "source"

    async def timeout(prompt):
        await asyncio.Event().wait()

    async def failed(prompt):
        raise RuntimeError("provider error")

    plugin.context.get_using_provider = lambda: SimpleNamespace(text_chat=timeout)
    assert await plugin.translator.translate("source") == "source"
    plugin.context.get_using_provider = lambda: SimpleNamespace(text_chat=failed)
    assert await plugin.translator.translate("source") == "source"
    assert not plugin.translator._cache
    await plugin.translator.close()


@pytest.mark.asyncio
async def test_empty_status_and_expired_watch_are_explicit(plugin, now):
    status = plugin.client.status.return_value
    empty = replace(status, latest_reset=None, scheduled_reset=None, active_watch=None)
    empty_view = await plugin.presentation.status("status", empty, now)
    assert "暂无已确认重置" in empty_view.text() and "当前没有观察信号" in empty_view.text()
    expired = replace(status, active_watch=replace(status.active_watch, expires_at=now - timedelta(seconds=1)))
    watch = await plugin.presentation.status("watch_query", expired, now)
    assert "已到期" in watch.text() and "历史记录" in watch.text()
