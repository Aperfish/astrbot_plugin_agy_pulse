"""AstrBot entry point for AGY Pulse."""
import asyncio
from contextlib import suppress
from dataclasses import asdict
from time import monotonic

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star

from .card_renderer import CardRenderer
from .client import AgYClient, UpstreamError
from .models import utc_now
from .presentation import Presentation
from .samples import sample_data
from .settings import (
    bounded_number, group_allowed, group_entries, group_session, matches_group, wants_group_entry,
)
from .state import GroupCursor, minimum_watch
from .translator import Translator

STATE_KEY = "agy_pulse_state_v1"
DISCOVERY_INTERVAL = 600
SEND_TIMEOUT = 30
COMMAND_ALIASES = {"agy重置", "antigravity"}
COMMAND_NAMES = {"agy", *COMMAND_ALIASES}
COMMANDS = {
    "状态": "status", "上次": "last", "历史": "history", "预警": "watch",
    "预告": "watch", "订阅": "subscribe", "取消": "unsubscribe", "测试": "test", "帮助": "help",
}
TEST_TYPES = {
    "全部": "all", "重置": "reset", "预定": "scheduled", "预告": "watch",
    "all": "all", "reset": "reset", "scheduled": "scheduled", "watch": "watch",
}
ADMIN_COMMANDS = {"subscribe", "unsubscribe", "test"}
QUERY_COMMANDS = {"status", "last", "history", "watch"}
HELP = (
    "AGY Pulse｜Antigravity 重置脉搏\n"
    "/agy [状态] · 查看重置、预定、观察和统计\n"
    "/agy 上次 · 最新已确认重置\n"
    "/agy 历史 · 最近 5 条公告\n"
    "/agy 预警（预告）· 查看承诺与观察规则\n"
    "/agy 订阅 / 取消 · 群聊管理员管理通知\n"
    "/agy 测试 [全部|重置|预定|预告] · 群聊管理员查看示例图卡\n"
    "/agy 帮助 · 查看命令\n"
    "英文子命令：status / last / history / watch / subscribe / unsubscribe / test / help"
)


class AgYPulse(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.client = AgYClient(config)
        self.translator = Translator(context, config, self.client)
        self.presentation = Presentation(config, self.translator)
        self.renderer = CardRenderer(self.html_render)
        self._state_lock = asyncio.Lock()
        self._poll_lock = asyncio.Lock()
        self._known_groups = set()
        self._cursors = {}
        self._loaded = False
        self._dirty = False
        self._discovery_after = None
        self._task = None

    async def initialize(self):
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._poll_loop(), name="agy-pulse-poll")

    async def terminate(self):
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        try:
            async with self._state_lock:
                await self._flush_locked()
        finally:
            await self.translator.close()
            await self.client.close()

    async def _load_locked(self):
        if self._loaded:
            return
        state = await self.get_kv_data(STATE_KEY, {})
        if isinstance(state, dict):
            groups = state.get("known_groups")
            cursors = state.get("cursors")
            if isinstance(groups, list):
                self._known_groups = {origin for origin in groups if group_session(origin)}
            if isinstance(cursors, dict):
                self._cursors = {
                    origin: GroupCursor.load(cursor)
                    for origin, cursor in cursors.items() if group_session(origin)
                }
        self._loaded = True

    async def _flush_locked(self):
        if self._dirty:
            await self.put_kv_data(STATE_KEY, {
                "known_groups": sorted(self._known_groups),
                "cursors": {origin: asdict(cursor) for origin, cursor in self._cursors.items()},
            })
            self._dirty = False

    async def _remember(self, origins):
        async with self._state_lock:
            await self._load_locked()
            new = set(origins) - self._known_groups
            if new:
                self._known_groups.update(new)
                self._dirty = True
            await self._flush_locked()

    @staticmethod
    def _event_origin(event):
        origin = event.unified_msg_origin
        group_id = event.get_group_id()
        if group_id:
            session = group_session(origin)
            get_platform_id = getattr(event, "get_platform_id", None)
            platform_id = session[0] if session else None
            if platform_id is None and callable(get_platform_id):
                platform_id = get_platform_id()
            if platform_id:
                canonical = f"{platform_id}:GroupMessage:{group_id}"
                if group_session(canonical):
                    return canonical
        return origin

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    async def remember_group(self, event: AstrMessageEvent):
        origin = self._event_origin(event)
        if group_session(origin):
            await self._remember((origin,))

    async def _discover_groups(self):
        now = monotonic()
        if self._discovery_after is not None and now < self._discovery_after:
            return
        manager = getattr(self.context, "platform_manager", None)
        platforms = getattr(manager, "platform_insts", ())
        origins = set()
        found = failed = False
        for platform in tuple(platforms):
            try:
                meta = platform.meta()
                if meta.name != "aiocqhttp":
                    continue
                found = True
                bot = platform.get_client()
                call_action = getattr(bot, "call_action", None)
                request = call_action("get_group_list") if callable(call_action) else bot.get_group_list()
                rows = await asyncio.wait_for(request, timeout=10)
                if isinstance(rows, dict):
                    rows = rows.get("data") if rows.get("retcode", 0) == 0 else None
                if not isinstance(rows, list):
                    failed = True
                    logger.warning("AGY Pulse OneBot get_group_list returned an invalid group list")
                    continue
                for row in rows:
                    group_id = row.get("group_id") if isinstance(row, dict) else None
                    if (
                        (isinstance(group_id, str) or type(group_id) is int)
                        and str(group_id).isascii() and str(group_id).isdigit()
                    ):
                        origin = f"{meta.id}:GroupMessage:{group_id}"
                        if group_session(origin):
                            origins.add(origin)
            except Exception as exc:
                failed = True
                logger.warning("AGY Pulse OneBot get_group_list failed (%s)", type(exc).__name__)
        if not found and self._discovery_after is None:
            logger.warning("AGY Pulse OneBot discovery is waiting for an aiocqhttp instance")
        interval = DISCOVERY_INTERVAL if found and not failed else self._poll_interval()
        self._discovery_after = monotonic() + interval
        if origins:
            await self._remember(origins)

    def _targets(self):
        origins = self._known_groups.union(
            entry for entry in group_entries(self.config) if group_session(entry)
        )
        return sorted(origin for origin in origins if group_allowed(self.config, origin))

    def _poll_interval(self):
        return bounded_number(self.config, "poll_interval", 120, 60)

    async def _poll_loop(self):
        while True:
            try:
                await self.poll_once()
            except UpstreamError as exc:
                logger.warning("AGY Pulse polling: %s", exc)
            except Exception:
                logger.exception("AGY Pulse polling failed")
            await asyncio.sleep(self._poll_interval())

    async def poll_once(self):
        async with self._poll_lock:
            if not self.config.get("enabled", True):
                return
            await self._discover_groups()
            async with self._state_lock:
                await self._load_locked()
                targets = self._targets()
                for origin, cursor in self._cursors.items():
                    if cursor.reset_initialized and not group_allowed(self.config, origin):
                        cursor.reset_initialized = False
                        self._dirty = True
                await self._flush_locked()
            if not targets or not self.config.get("enabled", True):
                return
            status = await self.client.status(allow_stale=False)
            if status.meta.cached_after_error:
                return
            for kind, event in (
                ("reset", status.latest_reset), ("scheduled", status.scheduled_reset),
                ("watch", status.active_watch),
            ):
                now = utc_now()
                if status.meta.freshness(now) or not self.config.get("enabled", True):
                    return
                candidates = await self._advance_baselines(kind, event, targets, now)
                if candidates:
                    view = await self.presentation.event(kind, event, status.meta, now)
                    output = self.config.get("notification_output", "image")
                    url = await self.renderer.image(view.data) if output == "image" else None
                    await self._notify_groups(kind, event, status.meta, view, url, candidates)

    def _decision(self, cursor, kind, event, now):
        """True sends, False records a silent baseline, None leaves the cursor as-is."""
        if kind == "reset":
            if not cursor.reset_initialized:
                return False
            unseen = cursor.needs_reset(event)
        elif kind == "scheduled":
            unseen = cursor.needs_scheduled(event)
        else:
            unseen = cursor.needs_watch(event)
        if not unseen:
            return None
        if not self.config.get(f"notify_{kind}", True):
            return False
        if kind == "watch" and (event.expires_at <= now or not minimum_watch(self.config, event)):
            return None
        return True

    async def _advance_baselines(self, kind, event, targets, now):
        candidates = []
        async with self._state_lock:
            for origin in targets:
                if not group_allowed(self.config, origin):
                    continue
                cursor = self._cursors.setdefault(origin, GroupCursor())
                decision = self._decision(cursor, kind, event, now)
                if decision is True:
                    candidates.append(origin)
                elif decision is False:
                    cursor.record(kind, event)
                    self._dirty = True
            await self._flush_locked()
        return candidates

    async def _notify_groups(self, kind, event, meta, view, url, targets):
        concurrency = 8
        for start in range(0, len(targets), concurrency):
            await asyncio.gather(*(
                self._deliver(origin, kind, event, meta, view, url)
                for origin in targets[start:start + concurrency]
            ))

    async def _deliver(self, origin, kind, event, meta, view, url):
        async with self._state_lock:
            now = utc_now()
            if (
                meta.freshness(now) or not self.config.get("enabled", True)
                or not group_allowed(self.config, origin)
            ):
                return
            cursor = self._cursors[origin]
            decision = self._decision(cursor, kind, event, now)
            if decision is False:
                cursor.record(kind, event)
                self._dirty = True
                await self._flush_locked()
            if decision is not True:
                return
        if url:
            result = MessageChain().url_image(url).message(view.link_text()).use_t2i(False)
        else:
            result = MessageChain().message(view.text()).use_t2i(False)
        try:
            delivered = await asyncio.wait_for(self.context.send_message(origin, result), timeout=SEND_TIMEOUT)
        except Exception as exc:
            logger.warning("AGY Pulse group delivery failed (%s)", type(exc).__name__)
            return
        if delivered:
            async with self._state_lock:
                initialized = cursor.reset_initialized
                cursor.record(kind, event)
                # A subscription may have requested a fresh reset baseline during delivery.
                cursor.reset_initialized = initialized
                self._dirty = True
                try:
                    await self._flush_locked()
                except Exception:
                    logger.exception("AGY Pulse could not persist a delivered cursor")

    async def _subscription(self, origin, subscribe):
        async with self._state_lock:
            await self._load_locked()
            was_allowed = group_allowed(self.config, origin)
            if was_allowed != subscribe:
                old = self.config.get("group_ids", [])
                entries = group_entries(self.config)
                if wants_group_entry(self.config, subscribe):
                    entries.append(origin)
                else:
                    entries = [entry for entry in entries if not matches_group(origin, entry)]
                self.config["group_ids"] = entries
                try:
                    self.config.save_config()
                except Exception:
                    self.config["group_ids"] = old
                    logger.exception("AGY Pulse could not save the subscription")
                    return "订阅配置保存失败，请稍后重试。"
                if origin in self._cursors:
                    self._cursors[origin].reset_initialized = False
                    self._dirty = True
            if origin not in self._known_groups:
                self._known_groups.add(origin)
                self._dirty = True
            await self._flush_locked()
        if subscribe:
            hint = "（总开关当前关闭）" if not self.config.get("enabled", True) else ""
            return f"本群已订阅 AGY 重置通知{hint}。"
        return "本群已取消 AGY 重置通知。"

    def _group_label(self, origin):
        if not group_session(origin):
            return "本会话为私聊 · 群通知请在群内管理"
        if not self.config.get("enabled", True):
            return "本群通知：总开关已关闭"
        if not group_allowed(self.config, origin):
            return "本群通知：未订阅"
        categories = " · ".join(
            f"{label}{'开' if self.config.get(f'notify_{kind}', True) else '关'}"
            for kind, label in (("reset", "重置"), ("scheduled", "预定"), ("watch", "观察"))
        )
        return f"本群通知：已订阅 · {categories}"

    async def _query(self, query, origin):
        if query == "history":
            history = await self.client.history(allow_stale=True)
            return await self.presentation.history(history, utc_now())
        status = await self.client.status(allow_stale=True)
        kind = "watch_query" if query == "watch" else query
        group = self._group_label(origin) if query == "status" else ""
        return await self.presentation.status(kind, status, utc_now(), group=group)

    async def _test_views(self, kind):
        now = utc_now()
        status, _ = sample_data(now)
        events = {"reset": status.latest_reset, "scheduled": status.scheduled_reset, "watch": status.active_watch}
        kinds = events if kind == "all" else (kind,)
        for event_kind in kinds:
            yield await self.presentation.event(event_kind, events[event_kind], status.meta, now, tests=True)

    async def _respond(self, event, view, output):
        if output == "image":
            url = await self.renderer.image(view.data)
            if url:
                return event.chain_result(
                    MessageChain().url_image(url).message(view.link_text()).chain
                ).use_t2i(False)
        return event.plain_result(view.text()).use_t2i(False)

    @filter.command("agy", alias=COMMAND_ALIASES)
    async def agy(self, event: AstrMessageEvent):
        """查询 Google Antigravity 重置或管理本群通知。"""
        parts = event.get_message_str().split()
        start = next(
            (index + 1 for index, token in enumerate(parts)
             if token.lstrip("/／!！.。、").lower() in COMMAND_NAMES),
            1,
        )
        args = parts[start:]
        sub = args[0].lower() if args else "status"
        sub = COMMANDS.get(sub, sub)
        origin = self._event_origin(event)

        if sub in ADMIN_COMMANDS:
            if not event.is_admin():
                yield event.plain_result("此指令仅限 AstrBot 管理员。")
                return
            if not group_session(origin):
                yield event.plain_result("请在群聊中使用此指令。")
                return

        if sub == "test":
            kind = TEST_TYPES.get(args[1].lower() if len(args) > 1 else "all")
            if kind is None or len(args) > 2:
                yield event.plain_result("用法：/agy 测试 [全部|重置|预定|预告]")
                return
            async for view in self._test_views(kind):
                yield await self._respond(event, view, "image")
        elif len(args) > 1:
            yield event.plain_result("参数过多。发送 /agy 帮助 查看用法。")
        elif sub in {"subscribe", "unsubscribe"}:
            yield event.plain_result(await self._subscription(origin, sub == "subscribe"))
        elif sub in QUERY_COMMANDS:
            try:
                view = await self._query(sub, origin)
            except UpstreamError as exc:
                yield event.plain_result(f"AGY Resets 暂时不可用（{exc}），请稍后重试。")
                return
            yield await self._respond(event, view, self.config.get("query_output", "image"))
        elif sub == "help":
            yield event.plain_result(HELP)
        else:
            yield event.plain_result("未知子命令。发送 /agy 帮助 查看用法。")
