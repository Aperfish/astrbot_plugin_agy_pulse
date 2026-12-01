"""Render synthetic examples with the same template and escaping as AstrBot."""
import argparse
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
import sys

from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_agy_pulse.card_renderer import TEMPLATE_PATH, escape_data
from astrbot_plugin_agy_pulse.presentation import Presentation
from astrbot_plugin_agy_pulse.samples import sample_data
from astrbot_plugin_agy_pulse.translator import Translator


async def render():
    now = datetime(2026, 12, 1, 7, 20, tzinfo=timezone.utc)
    status, history = sample_data(now)
    config = {}
    presentation = Presentation(config, Translator(None, config, None))
    cards = [
        await presentation.status("status", status, now, group="本群通知：已订阅 · 重置开 · 预定开 · 观察开", tests=True),
        await presentation.event("reset", status.latest_reset, status.meta, now, tests=True),
        await presentation.event("scheduled", status.scheduled_reset, status.meta, now, tests=True),
        await presentation.event("watch", status.active_watch, status.meta, now, tests=True),
        await presentation.event("watch", replace(status.active_watch, level="elevated"), status.meta, now, tests=True),
        await presentation.history(history, now, tests=True),
        await presentation.status("watch_query", status, now, tests=True),
        await presentation.status("last", status, now, tests=True),
    ]
    old = replace(status, meta=replace(status.meta, generated_at=now - timedelta(minutes=45)))
    preview = await presentation.status("status", old, now)
    preview.data["banner"] = "测试示例 · 过期快照"
    cards.append(preview)
    cached = replace(history, meta=replace(history.meta, cached_after_error=True))
    preview = await presentation.history(cached, now)
    preview.data["banner"] = "测试示例 · 缓存降级"
    cards.append(preview)
    template = Environment(autoescape=True).from_string(TEMPLATE_PATH.read_text(encoding="utf-8"))
    rendered = [template.render(**escape_data(card.data)) for card in cards]
    _, _, style_tail = rendered[0].partition("<style>")
    css, _, _ = style_tail.partition("</style>")
    sections = []
    for html in rendered:
        _, _, body = html.partition("<body>")
        section, _, _ = body.partition("</body>")
        sections.append(section.replace('<main class="card">', '<section class="card">', 1)
                        .replace("</main>", "</section>", 1))
    links = " · ".join(
        f'<a href="#example-{index}">{escape(card.data["title"])}</a>'
        for index, card in enumerate(cards, 1)
    )
    examples = "\n".join(
        f'<div id="example-{index}">{section}</div>' for index, section in enumerate(sections, 1)
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AGY Pulse 卡片预览</title>
<style>{css}
.preview {{ max-width:760px; margin:auto; padding:24px 26px 0; }}
.preview a {{ color:var(--ink); }}
.gallery > div + div {{ border-top:1px dashed var(--muted); }}
</style>
</head>
<body>
<header class="preview">
<h1>AGY Pulse 卡片预览</h1>
<nav aria-label="卡片样式">{links}</nav>
</header>
<main class="gallery">
{examples}
</main>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, default=ROOT / "preview.html")
    args = parser.parse_args()
    args.output.write_text(asyncio.run(render()), encoding="utf-8")
    print(args.output.resolve())


if __name__ == "__main__":
    main()
