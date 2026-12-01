"""Build shared content for image cards and complete text responses."""
import asyncio
from dataclasses import dataclass
from datetime import timedelta, timezone

from .settings import bounded_number

ATTRIBUTION = "Data from agyresets.com · https://agyresets.com/"
SITE = "https://agyresets.com/"
TITLES = {
    "status": "重置状态", "last": "上次重置详情", "history": "近期重置时间线",
    "watch_query": "预定与观察", "reset": "已确认重置",
    "scheduled": "预定重置承诺", "watch": "重置预警观察",
}
KINDS = {"weekly": "每周额度", "rate_limit": "速率限制", "unspecified": "类型未说明"}
MODELS = {"gemini": "Gemini", "argon": "Argon", "all": "全部模型", "unspecified": "未说明"}
PLANS = {"all": "所有用户", "paid": "付费用户", "free": "免费用户", "unspecified": "未说明"}
REASONS = {
    "model_launch": "模型上线", "load": "负载变化", "incident": "服务事件",
    "backlash": "用户反馈", "product_release": "产品发布", "none": "未说明", "promise": "团队承诺",
}
LEVEL_LABELS = {"elevated": "升温观察", "strong": "强预警"}
ROLES = {"primary": "原公告", "echo": "转述", "follow_up": "后续说明", "promise": "早期承诺"}


@dataclass(frozen=True)
class View:
    data: dict
    links: tuple[tuple[str, str], ...]

    def link_text(self):
        return "\n".join([ATTRIBUTION, *(f"{label} · {url}" for label, url in self.links)])

    def text(self):
        d = self.data
        heading = f"AGY Pulse｜{d['title']}"
        lines = [f"【{d['banner']}】"] if d["banner"] else []
        lines.extend([heading, d["stamp"]])
        if d["warning"]:
            lines.append(f"⚠ {d['warning']}")
        if d["group"]:
            lines.append(d["group"])
        if d["empty"]:
            lines.append(d["empty"])
        for entry in d["entries"]:
            lines.extend(["", f"【{entry['label']}】{entry['when']} · {entry['author']}"])
            lines.extend(entry["tags"])
            if entry["quote"]:
                lines.append(entry["quote"])
            if entry["original"]:
                lines.append(f"原文\n{entry['original']}")
            lines.extend(f"{label}｜{text}" for label, text in entry["facts"])
            lines.extend(f"{label} · {value}" for label, value in entry["related"])
        if d["stats"]:
            lines.append("")
            lines.extend(f"{label}｜{value}" for label, value in d["stats"])
        if d["summary"]:
            lines.append(d["summary"])
        lines.extend(["", self.link_text()])
        return "\n".join(line for line in lines if line is not None)


class Presentation:
    def __init__(self, config, translator):
        self.config = config
        self.translator = translator

    def format_time(self, date):
        hours = bounded_number(self.config, "utc_offset", 8, -12, 14)
        tz = timezone(timedelta(minutes=round(hours * 60)))
        return date.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")

    async def _translated(self, text, translate):
        if not text:
            return "", ""
        result = await self.translator.translate(text) if translate else text
        original = text if result != text and self.config.get("show_original_with_translation", True) else ""
        return result, original

    async def _entry(self, kind, event, translate, expired=False):
        (quote, original), (note, note_original) = await asyncio.gather(
            self._translated(event.text, translate),
            self._translated(event.note if kind == "reset" else None, translate),
        )
        label, tone = TITLES[kind], kind
        tags, facts, related = [], [], []
        date = event.observed_at if kind == "watch" else event.announced_at
        if kind == "reset":
            tags.extend([
                "模型池 · " + " / ".join(MODELS.get(item, item) for item in event.models or ("unspecified",)),
                "覆盖套餐 · " + " / ".join(PLANS.get(item, item) for item in event.plans or ("unspecified",)),
                f"类型 · {KINDS.get(event.kind, event.kind)}",
                f"触发原因 · {REASONS.get(event.trigger, event.trigger)}",
            ])
            if event.limit_change:
                tags.append(f"额度变化 · {event.limit_change}")
            if note:
                facts.append(("说明", note))
            if note_original:
                facts.append(("说明原文", note_original))
            related = [
                (ROLES.get(item.role, item.role), "@" + item.source.author.lstrip("@"))
                for item in event.sources if item.source.url != event.source.url
            ]
        elif kind == "scheduled":
            tags.append("团队已宣布承诺")
            facts.append(("进度", "等待执行确认"))
        else:
            label = LEVEL_LABELS.get(event.level, event.level) + (" · 已到期" if expired else "")
            tone = event.level
            tags.append(f"观察原因 · {REASONS.get(event.reason, event.reason)}")
            facts.extend([
                ("观察截至", self.format_time(event.expires_at)),
                ("触发规则", event.rule), ("历史记录", event.track_record),
            ])
        return {
            "label": label, "tone": tone, "when": self.format_time(date),
            "author": "@" + event.source.author.lstrip("@"),
            "tags": tags, "quote": quote, "original": original,
            "facts": facts, "related": related,
        }

    def _view(self, kind, meta, now, entries, *, tests=False, group="", empty="", stats=None):
        warnings = []
        if not tests:
            if meta.cached_after_error:
                warnings.append("上游暂时不可用，以下为缓存数据")
            if freshness := meta.freshness(now):
                warnings.append(f"{freshness}，仅供查询")
        data = {
            "title": TITLES[kind],
            "tone": entries[0][0]["tone"] if kind in {"reset", "scheduled", "watch"} and entries else "status",
            "stamp": "快照 · " + self.format_time(meta.generated_at),
            "warning": " · ".join(warnings),
            "banner": "测试示例 · 非实时数据" if tests else "",
            "group": group, "empty": empty, "entries": [entry for entry, _ in entries],
            "stats": [], "summary": "", "site": SITE,
        }
        if stats is not None:
            def days(value):
                return f"{value:g} 天" if value is not None else "暂无"

            data["stats"] = [
                ("累计次数", f"{stats.total} 次"),
                ("中位间隔", days(stats.median_interval_days)),
                ("平均 / 最长间隔", f"{days(stats.avg_interval_days)} / {days(stats.longest_gap_days)}"),
            ]
            if stats.days_since_last is not None:
                data["summary"] = f"距上次重置 {days(stats.days_since_last)}"

        links = {}
        if self.config.get("send_source_links", True):
            for entry, event in entries:
                links.setdefault(event.source.url, f"{entry['label']}原帖 · {entry['author']}")
                for related in getattr(event, "sources", ()):
                    source = related.source
                    role = ROLES.get(related.role, related.role)
                    links.setdefault(source.url, f"{role} · @{source.author.lstrip('@')}")
        return View(data, tuple((label, url) for url, label in links.items()))

    async def event(self, kind, event, meta, now, *, tests=False):
        entry = await self._entry(kind, event, not tests)
        return self._view(kind, meta, now, [(entry, event)], tests=tests)

    async def status(self, kind, status, now, *, group="", tests=False):
        show_reset = kind in {"status", "last"}
        show_signals = kind in {"status", "watch_query"}
        pairs = []
        absent = []
        if show_reset:
            if status.latest_reset:
                pairs.append(("reset", status.latest_reset))
            else:
                absent.append("暂无已确认重置")
        if show_signals:
            if status.scheduled_reset:
                pairs.append(("scheduled", status.scheduled_reset))
            else:
                absent.append("暂无预定重置")
            if status.active_watch:
                pairs.append(("watch", status.active_watch))
            else:
                absent.append("当前没有观察信号")

        entries = await asyncio.gather(*(
            self._entry(item, event, not tests, item == "watch" and event.expires_at <= now)
            for item, event in pairs
        ))
        return self._view(
            kind, status.meta, now, list(zip(entries, (event for _, event in pairs))),
            tests=tests, group=group, empty=" · ".join(absent),
            stats=status.stats if show_signals else None,
        )

    async def history(self, history, now, *, tests=False):
        entries = await asyncio.gather(*(
            self._entry("reset", reset, not tests) for reset in history.resets
        ))
        return self._view(
            "history", history.meta, now, list(zip(entries, history.resets)),
            tests=tests, empty="" if entries else "暂无历史记录",
        )
