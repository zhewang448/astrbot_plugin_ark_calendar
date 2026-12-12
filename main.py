from __future__ import annotations

import asyncio
import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import astrbot.api.message_components as Comp
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

from .core.bulletin import (
    announcement_links,
    pool_roster,
    schedule_text,
    update_schedule,
)
from .core.command_args import split_name_and_time, strip_command_prefix
from .core.config import config_int, config_strings, config_value, migrate_report_sections, sync_builtin_message_previews
from .core.help_manager import HelpManager, command_rows, generate_help_text
from .core.image_cache_manager import CalendarImageManager
from .core.messages import MessageCatalog
from .core.models import parse_iso
from .core.notification_manager import NotificationManager
from .core.platform_utils import mention_parts, send_proactive
from .core.render_cache import CalendarImageCache, HelpImageCache
from .core.renderer import CalendarRenderer
from .core.scheduler_utils import normalize_weekdays, parse_schedule_times
from .core.service import CalendarService
from .core.status_formatter import (
    birthday_details,
    data_quality_notice,
    format_operator_profile,
    format_status,
    parse_historical_day,
)
from .core.subscription import (
    OperatorWatchManager,
    Subscription,
    SubscriptionManager,
    drop_paired_shops,
    match_by_name,
    shop_timeline_item,
)
from .core.bilibili_manager import BilibiliDynamicManager
from .core.ai_tools import TOOL_NAMES, build_ai_tools
from .core.recruitment_calculator import (
    RECRUITMENT_EASTER_EGG_MESSAGE,
    RecruitmentCalculator,
    format_result,
    is_recruitment_easter_egg_query,
    recruitment_help_groups,
    recruitment_help_text,
)
from .sources.bilibili_dynamic import BilibiliDynamicSource
from .sources.recruitment import RecruitmentSource

CN_TZ = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True)
class CommandSpec:
    """命令名称、别名与帮助条目的唯一来源。"""

    name: str
    aliases: tuple[str, ...] = ()
    summary: str = ""
    argument_hint: str = ""
    example: str = ""
    help_note: str = ""

    @property
    def alias_set(self) -> set[str]:
        return set(self.aliases)

    @property
    def invocations(self) -> tuple[str, ...]:
        """命令名与全部别名，用于从消息原文里剥掉触发词。"""
        return (self.name, *self.aliases)

    def help_entry(self) -> str:
        invocation = f"/{self.name}"
        if self.argument_hint:
            invocation = f"{invocation} {self.argument_hint}"
        if self.aliases:
            alias_text = "、".join(f"/{alias}" for alias in self.aliases)
            invocation = f"{invocation}（别名：{alias_text}）"
        return f"{invocation}\n{self.summary}"


# 指令定义顺序与 README 的“指令与别称”表保持一致：普通指令在前，管理员指令在后。
CALENDAR_COMMAND = CommandSpec(
    "方舟日历",
    ("方舟日报", "明日方舟日历", "舟日历"),
    "生成活动、寻访、生日和今日作战信息长图；命中图片缓存时会直接发送。",
    example="/方舟日历",
)
BIRTHDAY_COMMAND = CommandSpec(
    "方舟生日",
    ("方舟生日查询", "明日方舟生日", "舟生日"),
    "以文字查询干员生日，例如：/方舟生日 卡缇。",
    argument_hint="<干员名称>",
    example="/方舟生日 卡缇",
)
OPERATOR_COMMAND = CommandSpec(
    "方舟干员",
    ("干员档案", "方舟干员档案"),
    "查看干员档案：星级职业、生日、公招词条、最近 UP 与黄票商店记录、当前和即将开放的 UP 卡池。",
    argument_hint="<干员名称>",
    example="/方舟干员 玫兰莎",
)
STATUS_COMMAND = CommandSpec(
    "方舟日历状态",
    ("方舟状态", "明日方舟日历状态"),
    "查看最近快照、数据源、降级状态和最终图片缓存。",
    example="/方舟日历状态",
)
SUBSCRIBE_COMMAND = CommandSpec(
    "方舟订阅",
    ("订阅方舟活动", "订阅卡池"),
    "分次添加开始时、结束前3天、结束前2小时或商店关闭前提醒。只给时间时在结束前一天提醒。",
    argument_hint="<活动/卡池名称> [提醒时间]",
    example="/方舟订阅 危机合约 · 熔火行动 20:30",
)
UNSUBSCRIBE_COMMAND = CommandSpec(
    "方舟取消订阅",
    ("取消订阅方舟", "取消订阅卡池"),
    "不填阶段时移除整个活动及配套商店提醒，也可指定单个阶段。",
    argument_hint="<活动/卡池名称> [提醒阶段]",
    example="/方舟取消订阅 危机合约 · 熔火行动",
)
SUBSCRIPTION_LIST_COMMAND = CommandSpec(
    "方舟订阅列表",
    ("我的方舟订阅", "查看订阅"),
    "查看当前会话中的活动、卡池、蹲池与进店提醒。",
    example="/方舟订阅列表",
)
WATCH_COMMAND = CommandSpec(
    "方舟蹲池",
    ("蹲池", "订阅干员UP"),
    "蹲指定干员；卡池 UP 名单出现该干员时提醒，每个卡池只提醒一次。",
    argument_hint="<干员名称>",
    example="/方舟蹲池 玫兰莎",
)
UNWATCH_COMMAND = CommandSpec(
    "方舟取消蹲池",
    ("取消蹲池", "取消订阅干员UP"),
    "取消蹲池。",
    argument_hint="<干员名称>",
    example="/方舟取消蹲池 玫兰莎",
)
BILIBILI_DYNAMIC_COMMAND = CommandSpec(
    "方舟动态",
    ("B站动态", "官方动态", "方舟B站"),
    "查看明日方舟官方B站最新动态；列表和详情均以终端图片返回，可指定编号查看详情。",
    argument_hint="[编号]",
    example="/方舟动态 3",
)
BILIBILI_DYNAMIC_TEST_COMMAND = CommandSpec(
    "方舟动态推送测试",
    ("测试动态推送",),
    "模拟检测到新动态并推送（管理员测试用）。",
    example="/方舟动态推送测试",
)
RECRUIT_COMMAND = CommandSpec(
    "方舟公招",
    ("公招计算", "明日方舟公招", "舟公招"),
    "输入标签计算可能招募的干员及保底星级，并以招募终端图片返回结果；标签数上限可在配置中调整（默认 5 个）。",
    help_note="如果参数是 all 或 *，会触发阿米娅的小彩蛋。",
    argument_hint="<标签1> [标签2] [标签3] …",
    example="/方舟公招 近卫干员 输出 生存",
)
RECURRENCE_COMMAND = CommandSpec(
    "方舟未复刻",
    ("未复刻排行", "方舟未复刻排行", "方舟复刻排行"),
    "按最近一次出率提升结束时间排行；可指定范围与显示数量。",
    argument_hint="[六星/五星/标准/中坚/全部] [数量/all]",
    example="/方舟未复刻 六星 20",
)
HELP_COMMAND = CommandSpec(
    "方舟日历帮助",
    ("方舟日报帮助", "明日方舟日报帮助", "方舟终端帮助", "明日方舟终端帮助"),
    "查看本帮助。",
    example="/方舟日历帮助",
)
REFRESH_COMMAND = CommandSpec(
    "方舟日历刷新",
    ("方舟日历更新", "方舟日报刷新"),
    "强制刷新数据源并重新生成日历图片。",
    example="/方舟日历刷新",
)
HISTORICAL_COMMAND = CommandSpec(
    "方舟历史日程测试",
    ("方舟回溯测试", "方舟日历历史测试"),
    "按指定日期生成与正常日报相同布局的历史测试图片，时间轴长度跟随配置；例如：/方舟历史日程测试 2026-07-01。",
    argument_hint="<日期>",
    example="/方舟历史日程测试 2026-07-01",
)

SHOP_WATCH_COMMAND = CommandSpec(
    "方舟蹲进店",
    ("蹲进店",),
    "指定干员进入凭证兑换时提醒。",
    "<干员名称>",
    "/方舟蹲进店 史尔特尔",
)
SHOP_UNWATCH_COMMAND = CommandSpec(
    "方舟取消蹲进店",
    ("取消蹲进店",),
    "停止跟踪干员进店。",
    "<干员名称>",
    "/方舟取消蹲进店 史尔特尔",
)
DEADLINES_COMMAND = CommandSpec(
    "方舟临期", (), "未来三天的活动、卡池和商店截止时间。", example="/方舟临期"
)
WEEKLY_COMMAND = CommandSpec(
    "方舟周报", (), "未来七天的日程、生日和凭证兑换。", example="/方舟周报"
)
CHANGES_COMMAND = CommandSpec(
    "方舟卡池变更", (), "最近观察到的卡池变更。", example="/方舟卡池变更"
)
ROSTER_COMMAND = CommandSpec(
    "方舟卡池名单",
    (),
    "查看各星级 UP、特殊加权和可选干员。",
    "[卡池名称]",
    "/方舟卡池名单",
)
POSTS_COMMAND = CommandSpec(
    "方舟公告", (), "按活动名关联官方动态。", example="/方舟公告"
)
SUBSCRIPTION_COMMANDS = (
    SUBSCRIBE_COMMAND,
    UNSUBSCRIBE_COMMAND,
    SUBSCRIPTION_LIST_COMMAND,
    WATCH_COMMAND,
    UNWATCH_COMMAND,
    SHOP_WATCH_COMMAND,
    SHOP_UNWATCH_COMMAND,
)
USER_COMMANDS = (
    CALENDAR_COMMAND,
    BIRTHDAY_COMMAND,
    OPERATOR_COMMAND,
    STATUS_COMMAND,
    *SUBSCRIPTION_COMMANDS,
    BILIBILI_DYNAMIC_COMMAND,
    RECRUIT_COMMAND,
    RECURRENCE_COMMAND,
    DEADLINES_COMMAND,
    WEEKLY_COMMAND,
    CHANGES_COMMAND,
    ROSTER_COMMAND,
    POSTS_COMMAND,
    HELP_COMMAND,
)
ADMIN_COMMANDS = (REFRESH_COMMAND, HISTORICAL_COMMAND, BILIBILI_DYNAMIC_TEST_COMMAND)


class ArkCalendarPlugin(Star):
    # 明日方舟服务器日切时间，活动与卡池基本都在此刻结束。
    GAME_DAILY_RESET = (4, 0)
    # 预缓存与定时日报撞车时的顺延步长与最大尝试次数。
    PRECACHE_SHIFT_MINUTES = 10
    PRECACHE_SHIFT_ATTEMPTS = 6

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.plugin_dir = Path(__file__).resolve().parent
        if sync_builtin_message_previews(config, self.plugin_dir / "_conf_schema.json"):
            self.config.save_config()
            logger.info("已同步内置文案预览到当前插件配置。")
        if migrate_report_sections(config):
            self.config.save_config()
            logger.info("已把旧版显示开关迁移到日报栏目配置。")
        self.data_dir = Path(get_astrbot_plugin_data_path()) / "astrbot_plugin_ark_calendar"
        self.service = CalendarService(self.plugin_dir, self.data_dir, config, logger)
        self.renderer = CalendarRenderer(self, self.service)
        self.messages = MessageCatalog(config, logger)
        self.render_cache = CalendarImageCache(self.data_dir / "render")
        self.help_cache = HelpImageCache(self.data_dir / "render", self._help_signature())
        self.subscription_manager = SubscriptionManager(self.data_dir, logger)
        self.operator_watch_manager = OperatorWatchManager(self.data_dir, logger)
        self.shop_watch_manager = OperatorWatchManager(self.data_dir, logger)
        self.shop_watch_manager.FILE_NAME = "shop_watches.json"
        self._watch_task: asyncio.Task | None = None
        self._pending_watch_snapshot = None
        self._delivery_lock = asyncio.Lock()
        self.bilibili_manager: BilibiliDynamicManager | None = None
        self.recruitment_source: RecruitmentSource | None = None
        self.image_manager = CalendarImageManager(
            self.render_cache, self.renderer, self.service, config, logger
        )
        self.help_manager = HelpManager(self.help_cache, self.renderer, self.service, logger)
        self.notification_manager = NotificationManager(config, self.service.cache, context, logger)
        # 定时任务相关
        self.scheduler: AsyncIOScheduler | None = None
        self._scheduled_report_lock = asyncio.Lock()
        self._scheduled_birthday_greeting_lock = asyncio.Lock()
        self._scheduled_subscription_reminder_lock = asyncio.Lock()
        self._daily_precache_lock = asyncio.Lock()
        self._daily_precache_time = "04:00"
        self._startup_precache_task: asyncio.Task[None] | None = None
        self._bilibili_baseline_task: asyncio.Task[None] | None = None
        self._ai_tools_registered = False

    async def initialize(self) -> None:
        await self.service.initialize()
        if hasattr(self.context, "register_web_api"):
            from .core.calendar_page import CalendarPage

            self._calendar_page = CalendarPage(self)
        self.service.on_snapshot = self._queue_watch_check
        # service.initialize() 之后 http 和 assets 才就绪，所以在这里创建 bilibili 相关对象。
        bilibili_source = BilibiliDynamicSource(
            http=self.service.http,
            cache=self.service.cache,
            asset_cache=self.service.assets,
        )
        custom_rsshub = self._value("bilibili_dynamic", "rsshub_base_url", "")
        if custom_rsshub:
            bilibili_source.set_custom_rsshub_url(custom_rsshub)
        self.bilibili_manager = BilibiliDynamicManager(
            source=bilibili_source,
            context=self.context,
            config=self.config,
            renderer=self.renderer,
            require_baseline=True,
            notification_manager=self.notification_manager,
            banner_callback=self.service.cache_bilibili_gacha_banners,
        )
        # 建立动态历史基线依赖外部 RSSHub，不能阻塞插件加载。
        self._bilibili_baseline_task = asyncio.create_task(
            self.bilibili_manager.initialize_state(),
            name="ark_calendar_bilibili_baseline",
        )
        # 创建公招数据源
        self.recruitment_source = RecruitmentSource(self.service.http, game_data=self.service.game_data)
        self._register_ai_tools()
        self._initialize_scheduler()
        # 重载后的图片预热：默认开启，让首次帮助命令直接命中缓存。
        # v0.8.2 起帮助图请求体已降到 1.35 MB，预热不再明显影响 AstrBot 前端；
        # 需要彻底避免重载时的后台渲染可手动关闭。
        if self.service.value("cache_and_render", "reload_precache_enabled", True):
            self._startup_precache_task = asyncio.create_task(
                self._precache_help_images_after_reload(),
                name="ark_calendar_startup_help_precache",
            )
        logger.info(f"罗德岛行动终端插件 v{self.service.plugin_version} 已初始化。")

    async def terminate(self) -> None:
        self._unregister_ai_tools()
        self.service.on_snapshot = None
        if self._watch_task and not self._watch_task.done():
            self._watch_task.cancel()
            await asyncio.gather(self._watch_task, return_exceptions=True)
        if self._bilibili_baseline_task and not self._bilibili_baseline_task.done():
            self._bilibili_baseline_task.cancel()
            await asyncio.gather(self._bilibili_baseline_task, return_exceptions=True)
        self._bilibili_baseline_task = None
        if self._startup_precache_task and not self._startup_precache_task.done():
            self._startup_precache_task.cancel()
            await asyncio.gather(self._startup_precache_task, return_exceptions=True)
            self._startup_precache_task = None
        if self.scheduler and self.scheduler.running:
            self.scheduler.shutdown(wait=False)
            logger.info("方舟日历定时任务调度器已关闭。")
        await self.service.close()

    def _register_ai_tools(self) -> None:
        """按配置注册结构化只读 AI 工具；重载时同步撤销旧工具。"""
        self._unregister_ai_tools()
        enabled = bool(self._value("ai", "enabled", False))
        if not enabled:
            logger.info("方舟日历 AI 工具未启用。")
            self._ai_tools_registered = False
            return
        add_tools = getattr(self.context, "add_llm_tools", None)
        if not callable(add_tools):
            logger.warning("当前 AstrBot 版本缺少 add_llm_tools，AI 工具未注册。")
            self._ai_tools_registered = False
            return
        toolset = build_ai_tools(self)
        add_tools(*toolset.tools)
        self._ai_tools_registered = True
        logger.info("方舟日历 AI 工具已注册：%s", ", ".join(toolset.names()))

    def _unregister_ai_tools(self) -> None:
        """移除本插件注册的工具，避免重载后保留旧实例引用。"""
        manager_getter = getattr(self.context, "get_llm_tool_manager", None)
        manager = manager_getter() if callable(manager_getter) else None
        if manager is not None:
            remove = getattr(manager, "remove_tool", None) or getattr(manager, "remove_func", None)
            for name in TOOL_NAMES:
                if callable(remove):
                    remove(name)
        self._ai_tools_registered = False

    def _ensure_subscription_scheduler(self) -> None:
        """订阅首次建立时启动仅包含一次性提醒任务的调度器。"""
        if self.scheduler is None:
            self.scheduler = AsyncIOScheduler(timezone=CN_TZ)
            self.scheduler.start()
        elif not self.scheduler.running:
            self.scheduler.start()
        self._schedule_next_subscription_reminder()

    async def _precache_help_images_after_reload(self) -> None:
        """重载后后台补齐当天缺失或已失效的两张帮助图。"""
        try:
            missing_modes = [mode for mode in HelpImageCache.MODES if not self.help_cache.lookup(mode)]
            if not missing_modes:
                logger.info("重载后帮助长图预热跳过：两个当日缓存均有效。")
                return

            snapshot = await self.service.snapshot()
            for mode in missing_modes:
                await self.help_manager._render_help_image(
                    mode,
                    snapshot=snapshot,
                    user_commands=USER_COMMANDS,
                    admin_commands=ADMIN_COMMANDS,
                    subscription_commands=SUBSCRIPTION_COMMANDS,
                )
            logger.info(f"重载后帮助长图预热完成：{', '.join(missing_modes)}。")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("重载后帮助长图预热失败，将在收到对应命令时按需重试。", exc_info=True)

    def _help_signature(self) -> str:
        """帮助图内容签名：版本、模板或命令定义变化时，当天旧帮助图不再命中。"""
        payload = repr((
            self.service.plugin_version,
            self.renderer.help_template,
            command_rows(USER_COMMANDS),
            command_rows(ADMIN_COMMANDS),
            command_rows(SUBSCRIPTION_COMMANDS),
        ))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]

    @staticmethod
    def _rendered_result(event: AstrMessageEvent, rendered: Path | str | bytes):
        """Send an in-memory render directly when disk caching is unavailable.

        Args:
            event: Calling chat event.
            rendered: Validated T2I output.

        Returns:
            An image response for the current event.
        """
        if isinstance(rendered, bytes):
            return event.chain_result([Comp.Image.fromBytes(rendered)])
        return event.image_result(str(rendered))

    @filter.command(CALENDAR_COMMAND.name, alias=CALENDAR_COMMAND.alias_set)
    async def calendar_command(self, event: AstrMessageEvent):
        """生成明日方舟活动、寻访、生日和今日信息长图。"""
        display_config = self.image_manager._display_config()
        cached = self.image_manager.current_cached_image(display_config)
        if cached:
            logger.info("手动方舟日历命令命中最终图片缓存。")
            quality = self.service.last_refresh_outcome.quality
            quality_notice = data_quality_notice(quality, self.messages)
            if quality_notice:
                yield event.plain_result(quality_notice)
            yield event.image_result(str(cached))
            return
        if self.image_manager.send_rendering_notice():
            yield event.plain_result(self.messages.text("rendering_started"))
        try:
            snapshot, outcome = await self.service.snapshot_with_outcome()
            quality_notice = data_quality_notice(outcome.quality, self.messages)
            if quality_notice:
                yield event.plain_result(quality_notice)
            image, image_state, fallback_manifest = await self.image_manager.get_calendar_image(snapshot, display_config)
            if image_state == "fallback":
                yield event.plain_result(self.image_manager.fallback_notice(fallback_manifest, self.messages))
            yield self._rendered_result(event, image)
            await self.notification_manager.observe_health(outcome, "手动日历")
        except Exception:
            logger.error("生成方舟日历失败。", exc_info=True)
            await self.notification_manager.notify(
                "【方舟日历异常告警】\n手动日历生成失败，详情请查看 AstrBot 日志。",
                "render_failed",
            )
            yield event.plain_result(self.messages.text("render_failed"))

    @filter.command(BIRTHDAY_COMMAND.name, alias=BIRTHDAY_COMMAND.alias_set)
    async def birthday_command(self, event: AstrMessageEvent, operator_name: str = ""):
        """查询指定干员的生日，例如：/方舟生日 卡缇。"""
        if not operator_name.strip():
            yield event.plain_result(self.messages.text("birthday_missing_query"))
            return
        try:
            operator, candidates = await self.service.find_operator(operator_name)
            if not operator:
                if candidates:
                    candidate_text = "\n".join(f"- {name}" for name in candidates)
                    yield event.plain_result(self.messages.text("birthday_candidates", candidates=candidate_text))
                else:
                    yield event.plain_result(self.messages.text("birthday_not_found", name=operator_name.strip()))
                return
            details = birthday_details(operator.profession, operator.rarity)
            if operator.birthday_month and operator.birthday_day:
                birthday = f"{operator.birthday_month} 月 {operator.birthday_day} 日"
                text = self.messages.text(
                    "birthday_found",
                    name=operator.name,
                    birthday=birthday,
                    details=details,
                )
                if self._is_birthday_today(operator):
                    text += "\n\n" + self.messages.text(
                        "birthday_today_greeting",
                        name=operator.name,
                        birthday=birthday,
                        details=details,
                    )
                yield event.plain_result(text)
            else:
                yield event.plain_result(
                    self.messages.text("birthday_unknown", name=operator.name, details=details)
                )
        except Exception:
            logger.error("查询干员生日失败。", exc_info=True)
            yield event.plain_result(self.messages.text("birthday_lookup_failed"))

    @filter.command(STATUS_COMMAND.name, alias=STATUS_COMMAND.alias_set)
    async def status_command(self, event: AstrMessageEvent):
        """查看最近一次快照、数据源和最终图片缓存状态。"""
        try:
            snapshot, outcome = await self.service.snapshot_with_outcome()
            logger.info("已响应方舟日历状态查询。")
            cache_status = (
                self.render_cache.status(snapshot, self.image_manager._display_config())
                if self.image_manager.cache_enabled() else {"state": "disabled"}
            )
            yield event.plain_result(format_status(snapshot, outcome, cache_status))
            await self.notification_manager.observe_health(outcome, "状态查询")
        except Exception:
            logger.error("读取方舟日历状态失败。", exc_info=True)
            yield event.plain_result(self.messages.text("status_failed"))

    @filter.command(SUBSCRIBE_COMMAND.name, alias=SUBSCRIBE_COMMAND.alias_set)
    async def subscribe_command(
        self,
        event: AstrMessageEvent,
        item_name: str = "",
        remind_time: str = "",
    ):
        """Subscribe to one milestone for a selected activity or pool.

        Args:
            event: Current sender and chat.
            item_name: Activity or pool name.
            remind_time: Previous-day time or a named reminder stage.

        Yields:
            A confirmation, a list of matches or an explanation.
        """
        # 优先从原文剥命令名后整段解析，避免名称里的空格被框架切碎。
        arg_text = self._argument_text(event, SUBSCRIBE_COMMAND, item_name, remind_time)
        name, parsed_time, invalid_time = split_name_and_time(arg_text)

        if invalid_time:
            yield event.plain_result(self.messages.text("subscription_invalid_time"))
            return

        if not name:
            yield event.plain_result(self.messages.text("image_rendering_started"))
            image = await self.help_manager.get_help_image(
                "subscribe",
                subscription_commands=SUBSCRIPTION_COMMANDS,
            )
            if image:
                yield self._rendered_result(event, image)
            else:
                yield event.plain_result(self.messages.text("subscription_missing_name"))
            return

        stage = parsed_time if parsed_time and ":" not in parsed_time else ""
        time_to_use = "12:00" if stage else parsed_time or "12:00"

        try:
            snapshot = await self.service.snapshot()
            matches = self._find_timeline_items(snapshot, name)
            if not matches:
                yield event.plain_result(
                    self.messages.text("subscription_item_not_found", name=name)
                )
                return
            if len(matches) > 1:
                candidates = "\n".join(f"- {item.name}" for item in matches)
                yield event.plain_result(self.messages.text("subscription_candidates", candidates=candidates))
                return
            item = matches[0]

            user_id = str(event.message_obj.sender.user_id)
            # 必须存完整 SID（platform_id:message_type:session_id），
            # message_obj.session_id 只是裸会话号，Context.send_message() 无法解析。
            session_id = event.unified_msg_origin

            try:
                record = self.subscription_manager.add_subscription(
                    item, user_id, session_id, time_to_use, stage
                )
            except ValueError as exc:
                if stage and str(exc).startswith(("该", "使用")):
                    yield event.plain_result(str(exc))
                    return
                raise
            text = self.messages.text(
                "subscription_added", name=item.name, time=time_to_use
            )
            if stage:
                at = parse_iso(record.remind_at).astimezone(CN_TZ)
                text = f"已订阅「{item.name}」{stage}提醒，时间 {at:%m-%d %H:%M}。"
            shop_item = shop_timeline_item(item)
            if shop_item and not stage:
                shop_end = parse_iso(shop_item.end).astimezone(CN_TZ).strftime("%m-%d %H:%M")
                text += "\n" + self.messages.text("subscription_shop_added", shop_end=shop_end, time=time_to_use)
            self._ensure_subscription_scheduler()
            yield event.plain_result(text)
        except Exception:
            logger.error("添加订阅失败。", exc_info=True)
            yield event.plain_result(self.messages.text("subscription_failed"))

    @filter.command(UNSUBSCRIBE_COMMAND.name, alias=UNSUBSCRIBE_COMMAND.alias_set)
    async def unsubscribe_command(self, event: AstrMessageEvent, item_name: str = ""):
        """取消订阅活动或卡池。"""
        raw = self._argument_text(event, UNSUBSCRIBE_COMMAND, item_name).strip()
        name, stage, invalid = split_name_and_time(raw)
        if invalid or (stage and ":" in stage):
            name, stage = raw, None

        if not name:
            yield event.plain_result(self.messages.text("unsubscribe_missing_name"))
            return

        try:
            user_id = str(event.message_obj.sender.user_id)
            session_id = event.unified_msg_origin
            subscriptions = self.subscription_manager.get_user_subscriptions(user_id, session_id)
            if stage:
                subscriptions = [sub for sub in subscriptions if sub.stage == stage]
            matches = drop_paired_shops(match_by_name(subscriptions, name, lambda sub: sub.item_name))
            if not matches:
                yield event.plain_result(self.messages.text("subscription_not_found", name=name))
                return
            if len(matches) > 1:
                candidates = "\n".join(f"- {sub.item_name}" for sub in matches)
                yield event.plain_result(self.messages.text("unsubscribe_candidates", candidates=candidates))
                return
            sub = matches[0]

            if self.subscription_manager.remove_subscription(
                sub.item_id, user_id, session_id, stage
            ):
                self._schedule_next_subscription_reminder()
                yield event.plain_result(
                    f"已取消「{sub.item_name}」{stage}提醒。"
                    if stage
                    else self.messages.text("subscription_removed", name=sub.item_name)
                )
            else:
                yield event.plain_result(self.messages.text("subscription_not_found", name=sub.item_name))
        except Exception:
            logger.error("取消订阅失败。", exc_info=True)
            yield event.plain_result(self.messages.text("unsubscribe_failed"))

    @filter.command(SUBSCRIPTION_LIST_COMMAND.name, alias=SUBSCRIPTION_LIST_COMMAND.alias_set)
    async def subscription_list_command(self, event: AstrMessageEvent):
        """查看当前订阅的所有活动和卡池。"""
        try:
            user_id = str(event.message_obj.sender.user_id)
            session_id = event.unified_msg_origin
            subscriptions = self.subscription_manager.get_user_subscriptions(user_id, session_id)
            watched = self.operator_watch_manager.user_operators(user_id, session_id)
            shopping = self.shop_watch_manager.user_operators(user_id, session_id)

            if not subscriptions and not watched and not shopping:
                yield event.plain_result(self.messages.text("subscription_list_empty"))
                return

            lines = [self.messages.text("subscription_list_header")]
            for i, sub in enumerate(subscriptions, 1):
                type_label = "活动" if sub.item_type == "event" else "卡池"
                try:
                    end_time = parse_iso(sub.end_time).astimezone(CN_TZ)
                    end_str = end_time.strftime("%Y-%m-%d %H:%M")
                except (TypeError, ValueError):
                    end_str = "时间未知"
                label = sub.stage or "结束前一天"
                at = parse_iso(sub.remind_at).astimezone(CN_TZ)
                status = f"{label} · {at:%m-%d %H:%M}" + (
                    " ✓ 已提醒" if sub.notified else " 待提醒"
                )
                lines.append(
                    f"{i}. [{type_label}] {sub.item_name}\n   结束时间：{end_str}\n   提醒设置：{status}"
                )
            if shopping:
                lines.append(f"蹲进店干员：{'、'.join(shopping)}")
            if watched:
                lines.append(f"蹲池干员：{'、'.join(watched)}")

            yield event.plain_result("\n\n".join(lines))
        except Exception:
            logger.error("查询订阅列表失败。", exc_info=True)
            yield event.plain_result(self.messages.text("subscription_list_failed"))

    @filter.command(WATCH_COMMAND.name, alias=WATCH_COMMAND.alias_set)
    async def watch_command(self, event: AstrMessageEvent, operator_name: str = ""):
        """蹲指定干员的 UP 卡池。"""
        name = self._argument_text(event, WATCH_COMMAND, operator_name).strip()
        if not name:
            yield event.plain_result(self.messages.text("watch_missing_name"))
            return
        try:
            operator, candidates = await self.service.find_operator(name)
            if not operator:
                yield event.plain_result(self._operator_miss_text(name, candidates))
                return
            user_id = str(event.message_obj.sender.user_id)
            session_id = event.unified_msg_origin
            # 当前快照里已经 UP 的卡池直接在回复里告知，并记为已提醒，避免次日重复推送。
            snapshot = await self.service.snapshot()
            self.operator_watch_manager.add(operator.name, user_id, session_id)
            hits = [
                (watch, pool) for watch, pool in self.operator_watch_manager.pending_hits(snapshot.gacha_pools)
                if watch["operator"] == operator.name and watch["user_id"] == user_id and watch["session_id"] == session_id
            ]
            text = self.messages.text("watch_added", operator=operator.name)
            for watch, pool in hits:
                self.operator_watch_manager.mark_notified(watch, pool.id)
                text += "\n" + self.messages.text("watch_hit", user="", operator=operator.name, **self._pool_window(pool))
            yield event.plain_result(text)
        except Exception:
            logger.error("添加蹲池失败。", exc_info=True)
            yield event.plain_result(self.messages.text("watch_failed"))

    @filter.command(UNWATCH_COMMAND.name, alias=UNWATCH_COMMAND.alias_set)
    async def unwatch_command(self, event: AstrMessageEvent, operator_name: str = ""):
        """取消蹲池。"""
        name = self._argument_text(event, UNWATCH_COMMAND, operator_name).strip()
        if not name:
            yield event.plain_result(self.messages.text("watch_missing_name"))
            return
        user_id = str(event.message_obj.sender.user_id)
        session_id = event.unified_msg_origin
        try:
            watched = self.operator_watch_manager.user_operators(user_id, session_id)
            target = name if name in watched else None
            if target is None:
                operator, _ = await self.service.find_operator(name)
                target = operator.name if operator else name
            if self.operator_watch_manager.remove(target, user_id, session_id):
                yield event.plain_result(self.messages.text("watch_removed", operator=target))
            else:
                yield event.plain_result(self.messages.text("watch_not_found", operator=target))
        except Exception:
            logger.error("取消蹲池失败。", exc_info=True)
            yield event.plain_result(self.messages.text("watch_failed"))

    @filter.command(OPERATOR_COMMAND.name, alias=OPERATOR_COMMAND.alias_set)
    async def operator_command(self, event: AstrMessageEvent, operator_name: str = ""):
        """汇总干员生日、公招、复刻历史与当前 UP 卡池。"""
        name = self._argument_text(event, OPERATOR_COMMAND, operator_name).strip()
        if not name:
            yield event.plain_result(self.messages.text("operator_missing_query"))
            return
        try:
            operator, candidates = await self.service.find_operator(name)
            if not operator:
                yield event.plain_result(self._operator_miss_text(name, candidates))
                return
            # 公招池、复刻历史、快照互不依赖，并发读取；前两项失败只影响对应栏目。
            async def recruit_info() -> tuple[bool, list[str] | None]:
                try:
                    pool_data = await self.recruitment_source.get_recruitment_pool() if self.recruitment_source else None
                except Exception:
                    logger.warning("干员档案：读取公招池失败。", exc_info=True)
                    return False, None
                characters = pool_data["characters"] if pool_data else []
                return bool(characters), next((c["tags"] for c in characters if c["name"] == operator.name), None)

            async def recurrence_info() -> dict | None:
                try:
                    report = await self.service.recurrence_report("全部 all")
                except Exception:
                    logger.warning("干员档案：读取复刻历史失败。", exc_info=True)
                    return None
                return next((row for row in report["rows"] if row["name"] == operator.name), None)

            (recruit_available, recruit_tags), recurrence_row, snapshot = await asyncio.gather(
                recruit_info(), recurrence_info(), self.service.snapshot(),
            )
            now = datetime.now(CN_TZ)
            current_pools = [
                pool
                for pool in snapshot.gacha_pools
                if operator.name in pool.up_names
                and parse_iso(pool.start) <= now < parse_iso(pool.end)
            ]
            yield event.plain_result(
                format_operator_profile(
                    operator,
                    recruit_tags,
                    recurrence_row,
                    current_pools,
                    recruit_available=recruit_available,
                    upcoming_pools=[
                        pool
                        for pool in snapshot.gacha_pools
                        if operator.name in pool.up_names
                        and now < parse_iso(pool.start)
                    ],
                )
            )
        except Exception:
            logger.error("查询干员档案失败。", exc_info=True)
            yield event.plain_result(self.messages.text("operator_lookup_failed"))

    @filter.command(BILIBILI_DYNAMIC_COMMAND.name, alias=BILIBILI_DYNAMIC_COMMAND.alias_set)
    async def bilibili_dynamic_command(self, event: AstrMessageEvent, index: str = ""):
        """查看明日方舟官方B站最新动态。

        不带参数时显示列表，带编号时显示该动态详情。
        """
        if not self.bilibili_manager:
            yield event.plain_result(self.messages.text("bilibili_uninitialized"))
            return

        try:
            default_count = self.bilibili_manager._list_default_count()

            if not index.strip():
                # 显示列表
                dynamics = await self.bilibili_manager.query_list(default_count)

                if not dynamics:
                    yield event.plain_result(self.messages.text("bilibili_list_empty"))
                    return
                yield event.plain_result(self.messages.text("image_rendering_started"))
                yield event.chain_result(await self.bilibili_manager.build_list_components(dynamics))

            else:
                # 显示指定动态的详情
                try:
                    idx = int(index)
                    if idx < 1:
                        yield event.plain_result(self.messages.text("bilibili_index_invalid"))
                        return
                except ValueError:
                    yield event.plain_result(self.messages.text("bilibili_index_invalid"))
                    return

                dynamic = await self.bilibili_manager.query_detail(idx, default_count)
                if not dynamic:
                    yield event.plain_result(self.messages.text("bilibili_not_found", index=idx))
                    return

                # 格式化并发送
                yield event.plain_result(self.messages.text("image_rendering_started"))
                components = await self.bilibili_manager.build_message_components(
                    dynamic, event.unified_msg_origin
                )
                yield event.chain_result(components)
                forward_components = await self.bilibili_manager.build_forward_components(
                    dynamic, event.unified_msg_origin
                )
                if forward_components:
                    yield event.chain_result(forward_components)
                video_components = await self.bilibili_manager.build_parser_video_components(
                    dynamic, event.unified_msg_origin
                )
                if video_components:
                    yield event.chain_result(video_components)

        except Exception:
            logger.error("查询B站动态失败。", exc_info=True)
            yield event.plain_result(self.messages.text("bilibili_query_failed"))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command(BILIBILI_DYNAMIC_TEST_COMMAND.name, alias=BILIBILI_DYNAMIC_TEST_COMMAND.alias_set)
    async def bilibili_dynamic_test_command(self, event: AstrMessageEvent):
        """管理员测试：模拟检测到新动态并推送。"""
        if not self.bilibili_manager:
            yield event.plain_result(self.messages.text("bilibili_uninitialized"))
            return

        try:
            yield event.plain_result(self.messages.text("push_test_started"))

            targets = self.bilibili_manager._push_targets()
            if not targets:
                yield event.plain_result(self.messages.text("push_test_no_target"))
                return

            sent, failed = await self.bilibili_manager.force_push_recent(targets)
            yield event.plain_result(self.messages.text("push_test_done", sent=sent, failed=failed))

        except Exception:
            logger.error("B站动态推送测试失败。", exc_info=True)
            yield event.plain_result(self.messages.text("push_test_failed"))

    @filter.command(RECRUIT_COMMAND.name, alias=RECRUIT_COMMAND.alias_set)
    async def recruit_command(self, event: AstrMessageEvent):
        """根据标签计算明日方舟公开招募可能出现的干员及保底星级。"""
        # 从原文剥离命令名后取全部参数，支持空格/顿号/斜线分隔。
        raw_text = self._argument_text(event, RECRUIT_COMMAND)

        if is_recruitment_easter_egg_query(raw_text):
            yield event.plain_result(RECRUITMENT_EASTER_EGG_MESSAGE)
            return

        if not self.recruitment_source:
            yield event.plain_result(self.messages.text("recruit_uninitialized"))
            return

        if not raw_text.strip():
            try:
                yield event.plain_result(self.messages.text("image_rendering_started"))
                rendered_help = await self.renderer.recruitment_help(recruitment_help_groups())
                if (
                    isinstance(rendered_help, bytes)
                    or isinstance(rendered_help, (str, Path))
                    and Path(rendered_help).is_file()
                ):
                    yield self._rendered_result(event, rendered_help)
                    return
            except Exception:
                logger.warning("公招帮助图片渲染失败，回退文字版。", exc_info=True)
            yield event.plain_result(recruitment_help_text())
            return

        # 解析标签：支持空格、顿号、斜线、逗号分隔
        raw_tags = [t.strip() for t in re.split(r"[,，、/／\s]+", raw_text) if t.strip()]

        try:
            pool_data = await self.recruitment_source.get_recruitment_pool()
            if not pool_data["characters"]:
                yield event.plain_result(self.messages.text("recruit_data_failed"))
                return

            calculator = RecruitmentCalculator(pool_data["characters"])
            valid_tags, invalid_tags = calculator.normalize_tags(raw_tags)

            if invalid_tags:
                unknown = "、".join(invalid_tags)
                yield event.plain_result(self.messages.text("recruit_unknown_tags", tags=unknown))
                return

            if not valid_tags:
                yield event.plain_result(self.messages.text("recruit_empty_tags"))
                return

            max_tags = self.service.recruit_max_tags()
            if max_tags is not None and len(valid_tags) > max_tags:
                yield event.plain_result(
                    self.messages.text("recruit_too_many_tags", count=len(valid_tags), max=max_tags)
                )
                return

            results = calculator.calculate(valid_tags)
            try:
                yield event.plain_result(self.messages.text("image_rendering_started"))
                rendered = await self.renderer.recruitment_result(results, valid_tags)
                if (
                    isinstance(rendered, bytes)
                    or isinstance(rendered, (str, Path))
                    and Path(rendered).is_file()
                ):
                    yield self._rendered_result(event, rendered)
                    return
            except Exception:
                logger.warning("公招结果图片渲染失败，回退文字版。", exc_info=True)
            yield event.plain_result(format_result(results, selected_tags=valid_tags))

        except Exception:
            logger.error("公招计算失败。", exc_info=True)
            yield event.plain_result(self.messages.text("recruit_failed"))

    @filter.command(RECURRENCE_COMMAND.name, alias=RECURRENCE_COMMAND.alias_set)
    async def recurrence_command(self, event: AstrMessageEvent, scope: str = ""):
        """按最近一次出率提升结束时间查询干员未复刻排行榜。"""
        raw_arguments = self._argument_text(event, RECURRENCE_COMMAND, scope).strip()
        try:
            report = await self.service.recurrence_report(raw_arguments)
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return
        except Exception:
            logger.error("生成未复刻排行榜失败。", exc_info=True)
            yield event.plain_result("未复刻排行榜暂时不可用，请稍后重试。")
            return
        if not report["rows"]:
            yield event.plain_result("当前筛选条件下没有可排行的干员记录。")
            return
        try:
            yield event.plain_result(self.messages.text("image_rendering_started"))
            image = await self.renderer.recurrence_report(report)
            yield self._rendered_result(event, image)
        except Exception:
            logger.error("渲染未复刻排行榜失败。", exc_info=True)
            yield event.plain_result("未复刻排行榜渲染失败，请稍后重试。")

    @filter.command(HELP_COMMAND.name, alias=HELP_COMMAND.alias_set)
    async def help_command(self, event: AstrMessageEvent):
        """查看方舟日历的指令、别称与配置说明。"""
        yield event.plain_result(self.messages.text("image_rendering_started"))
        image = await self.help_manager.get_help_image(
            "full",
            user_commands=USER_COMMANDS,
            admin_commands=ADMIN_COMMANDS,
        )
        if image:
            yield self._rendered_result(event, image)
        else:
            yield event.plain_result(generate_help_text(USER_COMMANDS, ADMIN_COMMANDS, HELP_COMMAND.name))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command(REFRESH_COMMAND.name, alias=REFRESH_COMMAND.alias_set)
    async def refresh_command(self, event: AstrMessageEvent):
        """管理员强制刷新数据并重新生成日历。"""
        yield event.plain_result(self.messages.text("force_refresh_started"))
        try:
            # 先让角色表与公招名单失效，接下来的强制刷新会顺带重新获取，公招计算直接复用。
            if self.recruitment_source:
                self.recruitment_source.clear_cache()
            snapshot, outcome = await self.service.snapshot_with_outcome(force=True)
            # 帮助页会展示可订阅日程；强制刷新后不能继续复用旧帮助图。
            self.help_cache.invalidate()
            display_config = self.image_manager._display_config()
            quality_notice = data_quality_notice(outcome.quality, self.messages)
            if quality_notice:
                yield event.plain_result(quality_notice)
            image, _, _ = await self.image_manager.get_calendar_image(
                snapshot, display_config, use_cache=False
            )
            yield self._rendered_result(event, image)
            await self.notification_manager.observe_health(outcome, "管理员强制刷新")
        except Exception:
            logger.error("强制刷新方舟日历失败。", exc_info=True)
            await self.notification_manager.notify(
                "【方舟日历异常告警】\n管理员强制刷新失败，详情请查看 AstrBot 日志。",
                "refresh_failed",
            )
            yield event.plain_result(self.messages.text("render_failed"))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command(HISTORICAL_COMMAND.name, alias=HISTORICAL_COMMAND.alias_set)
    async def historical_schedule_command(
        self,
        event: AstrMessageEvent,
        date_text: str = "",
    ):
        """管理员按指定日期渲染与正常日报相同布局的历史测试图片。"""
        try:
            target_day = parse_historical_day(self._argument_text(event, HISTORICAL_COMMAND, date_text))
        except ValueError as exc:
            yield event.plain_result(self.messages.text("historical_range_invalid", error=exc))
            return
        try:
            yield event.plain_result(self.messages.text("image_rendering_started"))
            snapshot = await self.service.historical_snapshot(target_day)
            image = await self.renderer.historical_calendar(snapshot)
            yield self._rendered_result(event, image)
        except Exception:
            logger.error("历史日程测试图片生成失败。", exc_info=True)
            yield event.plain_result(self.messages.text("historical_render_failed"))

    # ── 辅助方法 ─────────────────────────────────────────────

    @staticmethod
    def _argument_text(event: AstrMessageEvent, spec: CommandSpec, *fallback: str) -> str:
        """取命令后面的参数原文。

        框架按空白切分位置参数，名称里带空格（如「危机合约 · 熔火行动」）会被切碎，
        因此优先从消息原文里剥掉命令名自己解析；拿不到原文时退回拼接位置参数。
        """
        raw = getattr(event, "message_str", "") or ""
        argument_text = strip_command_prefix(raw, spec.invocations)
        if argument_text:
            return argument_text
        return " ".join(part for part in fallback if part).strip()

    def _operator_miss_text(self, name: str, candidates: list[str]) -> str:
        if candidates:
            return self.messages.text("operator_candidates", candidates="\n".join(f"- {c}" for c in candidates))
        return self.messages.text("operator_not_found", name=name)

    @staticmethod
    def _pool_window(pool) -> dict[str, str]:
        """卡池名与开放/结束时间文案，供蹲池提醒模板使用。"""
        try:
            start = parse_iso(pool.start).astimezone(CN_TZ).strftime("%m-%d %H:%M")
            end = parse_iso(pool.end).astimezone(CN_TZ).strftime("%m-%d %H:%M")
        except (TypeError, ValueError):
            start = end = "时间未知"
        return {"pool": pool.name, "start": start, "end": end}

    @staticmethod
    def _is_birthday_today(operator) -> bool:
        now = datetime.now(CN_TZ)
        return operator.birthday_month == now.month and operator.birthday_day == now.day

    def _find_timeline_items(self, snapshot, name: str) -> list:
        """根据名称查找可订阅（尚未结束）的活动或卡池。

        时间轴从昨天开始，已结束的项目仍在快照里；订阅它们会立刻被当作过期清理，
        因此与帮助页的可订阅日程保持同一口径，只匹配未结束项。
        """
        now = datetime.now(CN_TZ)
        open_items = []
        for item in [*snapshot.events, *snapshot.gacha_pools, *snapshot.long_term_events]:
            try:
                if parse_iso(item.end) > now:
                    open_items.append(item)
            except (TypeError, ValueError):
                continue
        return match_by_name(open_items, name, lambda item: item.name)

    # ── 配置读取（简化包装） ───────────────────────────────────

    def _value(self, section: str, key: str, default: Any, legacy_key: str | None = None) -> Any:
        return config_value(self.config, section, key, default, legacy_key)

    def _int_value(
        self,
        section: str,
        key: str,
        default: int,
        *,
        minimum: int | None = None,
        maximum: int | None = None,
        legacy_key: str | None = None,
    ) -> int:
        return config_int(
            self.config, section, key, default,
            minimum=minimum, maximum=maximum, legacy_key=legacy_key,
        )

    # ── 定时任务注册与执行 ────────────────────────────────────


    def _initialize_scheduler(self) -> None:
        self.scheduler = AsyncIOScheduler(timezone=CN_TZ)
        self.scheduler.add_job(
            self._scheduled_watch_check,
            "interval",
            minutes=self._int_value(
                "cache_and_render",
                "watch_interval_minutes",
                60,
                minimum=5,
                maximum=1440,
            ),
            id="ark_calendar_watches",
            max_instances=1,
            coalesce=True,
        )
        if self._value("scheduled_report", "weekly_enabled", False):
            times, _ = parse_schedule_times(
                [self._value("scheduled_report", "weekly_time", "08:00")]
            )
            day = self._value("scheduled_report", "weekly_day", "mon")
            if times and day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun"):
                hour, minute = map(int, times[0].split(":"))
                self.scheduler.add_job(
                    self._scheduled_weekly,
                    "cron",
                    day_of_week=day,
                    hour=hour,
                    minute=minute,
                    id="ark_calendar_weekly",
                    max_instances=1,
                    coalesce=True,
                    misfire_grace_time=600,
                )
        self.scheduler.add_job(
            self._retry_reports,
            "interval",
            minutes=1,
            id="ark_calendar_retries",
            max_instances=1,
            coalesce=True,
        )
        self._add_scheduled_report_jobs()
        self._add_scheduled_birthday_greeting_job()
        self._add_scheduled_subscription_reminder_job()
        self._add_daily_precache_job()
        self._add_bilibili_dynamic_job()
        self.scheduler.start()

    def _add_scheduled_report_jobs(self) -> int:
        enabled = bool(self._value("scheduled_report", "enabled", False))
        targets = config_strings(self._value("scheduled_report", "target_sid_list", []))
        if not enabled:
            logger.info("定时方舟日报未启用。")
            return 0
        if not targets:
            logger.warning("定时方舟日报已启用，但未配置目标 SID，本次不创建任务。")
            return 0
        weekdays, invalid_weekdays = normalize_weekdays(
            self._value("scheduled_report", "weekdays", ["mon", "tue", "wed", "thu", "fri", "sat", "sun"])
        )
        times, invalid_times = parse_schedule_times(self._value("scheduled_report", "times", ["08:00"]))
        if invalid_weekdays:
            logger.warning(f"已忽略无效日报星期值：{invalid_weekdays}")
        if invalid_times:
            logger.warning(f"已忽略无效日报时间：{invalid_times}，请使用 HH:MM 格式。")
        if not weekdays or not times:
            logger.warning("定时方舟日报未配置有效的星期和时间，本次不创建任务。")
            return 0
        assert self.scheduler
        day_of_week = ",".join(weekdays)
        for scheduled_time in times:
            hour, minute = (int(value) for value in scheduled_time.split(":"))
            self.scheduler.add_job(
                self._scheduled_report,
                "cron",
                day_of_week=day_of_week,
                hour=hour,
                minute=minute,
                id=f"ark_calendar_report_{hour:02d}{minute:02d}",
                name=f"Ark Calendar Report {scheduled_time}",
                coalesce=True,
                max_instances=1,
                misfire_grace_time=60,
            )
        logger.info(f"已启用定时方舟日报：每周 {day_of_week}，在 {times} 发送至 {len(targets)} 个会话。")
        return len(times)

    def _add_scheduled_birthday_greeting_job(self) -> int:
        enabled = bool(self._value("scheduled_birthday_greeting", "enabled", False))
        targets = config_strings(self._value("scheduled_birthday_greeting", "target_sid_list", []))
        if not enabled:
            logger.info("自动生日祝贺未启用。")
            return 0
        if not targets:
            logger.warning("自动生日祝贺已启用，但未配置目标 SID，本次不创建任务。")
            return 0
        times, invalid_times = parse_schedule_times([
            self._value("scheduled_birthday_greeting", "time", "09:00")
        ])
        if invalid_times:
            logger.warning(f"自动生日祝贺时间无效：{invalid_times}，请使用 HH:MM 格式。")
        if not times:
            logger.warning("自动生日祝贺未配置有效发送时间，本次不创建任务。")
            return 0
        scheduled_time = times[0]
        hour, minute = (int(value) for value in scheduled_time.split(":"))
        assert self.scheduler
        self.scheduler.add_job(
            self._scheduled_birthday_greeting,
            "cron",
            hour=hour,
            minute=minute,
            id=f"ark_calendar_birthday_greeting_{hour:02d}{minute:02d}",
            name=f"Ark Calendar Birthday Greeting {scheduled_time}",
            coalesce=True,
            max_instances=1,
            misfire_grace_time=60,
        )
        logger.info(f"已启用自动生日祝贺：每日 {scheduled_time} 发送至 {len(targets)} 个会话。")
        return 1

    def _add_scheduled_subscription_reminder_job(self) -> int:
        """恢复最近一条订阅提醒；活动时间按订阅时记录，之后不再轮询快照。"""
        if self._schedule_next_subscription_reminder():
            return 1
        logger.info("订阅提醒任务：没有待调度的订阅。")
        return 0

    def _schedule_next_subscription_reminder(self) -> bool:
        """只注册最近一次提醒，发送完成或取消订阅后再滚动到下一次。"""
        if not self.scheduler:
            return False
        job_id = "ark_calendar_subscription_reminder"
        if self.scheduler.get_job(job_id):
            self.scheduler.remove_job(job_id)
        try:
            run_at = self.subscription_manager.get_next_reminder_at()
        except (OSError, ValueError):
            logger.exception(
                "Cannot read subscription state. Retrying in five minutes."
            )
            run_at = datetime.now(CN_TZ) + timedelta(minutes=5)
        if run_at is None:
            return False
        # 已到期的提醒至少间隔 30 秒再跑，避免重试状态写不进去时同一批提醒被立即反复执行。
        run_at = max(run_at, datetime.now(CN_TZ) + timedelta(seconds=30))
        self.scheduler.add_job(
            self._scheduled_subscription_reminder,
            "date",
            run_date=run_at,
            id=job_id,
            name="Ark Calendar Subscription Reminder",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=86400,
        )
        logger.info(f"订阅提醒任务：下一次执行时间为 {run_at.astimezone(CN_TZ):%Y-%m-%d %H:%M}。")
        return True

    def _scheduled_report_times(self) -> list[str]:
        """返回已生效的日报时间，用于与预缓存任务做撞车检查。"""
        if not bool(self._value("scheduled_report", "enabled", False)):
            return []
        if not config_strings(self._value("scheduled_report", "target_sid_list", [])):
            return []
        times, _ = parse_schedule_times(self._value("scheduled_report", "times", ["08:00"]))
        return times

    def _avoid_report_collision(self, scheduled_time: str) -> str | None:
        """撞上定时日报时把预缓存往后顺延，返回可用时间；无解时返回 None。

        不能简单地不建预缓存任务：它是帮助长图当天唯一的重渲染点
        （help_cache.invalidate() + 按新快照重建），缺了它，00:00-04:00
        之间生成的帮助图会带着"还没结束"的活动留一整天。
        撞车必须避开，因为两个任务用的是各自独立的锁，同一分钟起跑会各自
        强制刷新并并发渲染，既拖慢日报，也会让预缓存的失败排在日报之前发出。
        """
        report_times = self._scheduled_report_times()
        if scheduled_time not in report_times:
            return scheduled_time
        hour, minute = (int(value) for value in scheduled_time.split(":"))
        total = hour * 60 + minute
        for _ in range(self.PRECACHE_SHIFT_ATTEMPTS):
            total = (total + self.PRECACHE_SHIFT_MINUTES) % (24 * 60)
            candidate = "%02d:%02d" % divmod(total, 60)
            if candidate not in report_times:
                logger.warning(
                    f"每日预缓存时间 {scheduled_time} 与定时日报冲突，已顺延到 {candidate} 执行。"
                    "两个任务撞在同一分钟会并发强制刷新并抢渲染，且预缓存的失败会先于日报发出。"
                    "建议直接把 cache_and_render.daily_precache_time 改成日报之后的时间。"
                )
                return candidate
        return None

    def _add_daily_precache_job(self) -> int:
        """添加每日预缓存任务：刷新数据并预渲染日历、帮助图。"""
        assert self.scheduler
        if not bool(self._value("cache_and_render", "daily_precache_enabled", True)):
            logger.info("每日预缓存未启用。")
            return 0
        times, invalid_times = parse_schedule_times([
            self._value("cache_and_render", "daily_precache_time", "04:00")
        ])
        if invalid_times:
            logger.warning(f"已忽略无效预缓存时间：{invalid_times}，请使用 HH:MM 格式。")
        configured_time = times[0] if times else "04:00"
        scheduled_time = self._avoid_report_collision(configured_time)
        if scheduled_time is None:
            logger.warning(
                f"每日预缓存时间 {configured_time} 及其后续顺延时段都与定时日报冲突，"
                "本次不创建预缓存任务。请把 cache_and_render.daily_precache_time "
                "调整到日报时间之外。"
            )
            return 0
        hour, minute = (int(value) for value in scheduled_time.split(":"))
        if (hour, minute) < self.GAME_DAILY_RESET:
            # 帮助长图按自然日缓存、当天不再重渲染，图里的倒计时与可订阅日程都按
            # 快照生成时刻计算。在游戏日切前预缓存，04:00 结束的活动此刻还没结束，
            # 会被当成可订阅项写进图里留一整天。任务照建，只是提醒改时间。
            reset_text = "%02d:%02d" % self.GAME_DAILY_RESET
            logger.warning(
                f"每日预缓存时间 {scheduled_time} 早于游戏日切时间 {reset_text}，"
                f"当天帮助长图与订阅列表会留下 {reset_text} 结束的活动。"
                "建议把 cache_and_render.daily_precache_time 调整到日切之后。"
            )
        self._daily_precache_time = scheduled_time
        self.scheduler.add_job(
            self._daily_precache,
            "cron",
            hour=hour,
            minute=minute,
            id="ark_calendar_daily_precache",
            name="Ark Calendar Daily Precache",
            coalesce=True,
            max_instances=1,
            misfire_grace_time=600,
        )
        logger.info(f"已启用每日预缓存任务：每天 {scheduled_time} 刷新数据并预渲染日历、帮助图。")
        return 1

    def _add_bilibili_dynamic_job(self) -> int:
        """添加B站动态定时检查推送任务。"""
        if not self.bilibili_manager:
            return 0
        enabled = bool(self._value("bilibili_dynamic", "push_enabled", False))
        if not enabled:
            logger.info("B站动态定时推送未启用。")
            return 0
        targets = config_strings(self._value("bilibili_dynamic", "target_sid_list", []))
        if not targets:
            logger.warning("B站动态定时推送已启用，但未配置目标 SID，本次不创建任务。")
            return 0
        interval_minutes = config_int(
            self.config,
            "bilibili_dynamic",
            "check_interval_minutes",
            5,
            minimum=1,
            maximum=60,
        )
        self.scheduler.add_job(
            self._scheduled_bilibili_dynamic_check,
            trigger="interval",
            minutes=interval_minutes,
            id="bilibili_dynamic_check",
            name="Bilibili Dynamic Check",
            coalesce=True,
            max_instances=1,
            misfire_grace_time=300,
        )
        logger.info(f"已启用B站动态定时推送任务：每 {interval_minutes} 分钟检查一次，目标 {len(targets)} 个会话。")
        return 1

    async def _scheduled_bilibili_dynamic_check(self) -> None:
        """定时任务：检查并推送B站新动态。"""
        try:
            await self.bilibili_manager.check_and_push()
        except Exception:
            logger.error("B站动态定时检查失败。", exc_info=True)

    async def _daily_precache(self) -> None:
        """刷新当天数据，并预渲染日历与两种帮助长图。"""
        if self._daily_precache_lock.locked():
            logger.warning("每日预缓存：已有任务正在执行，本次跳过。")
            return
        async with self._daily_precache_lock:
            logger.info("每日预缓存开始：强制刷新数据并生成当天图片缓存。")
            try:
                snapshot, outcome = await self.service.snapshot_with_outcome(force=True)
                calendar_image, image_state, _ = await self.image_manager.get_calendar_image(snapshot, self.image_manager._display_config())

                # 任务补跑或凌晨前曾生成帮助图时，先清除当天旧版本，确保使用新快照重渲染。
                self.help_cache.invalidate()
                help_cache_paths: dict[str, Path] = {}
                uncached_modes: list[str] = []
                failed_modes: list[str] = []
                for mode in HelpImageCache.MODES:
                    rendered = await self.help_manager._render_help_image(
                        mode,
                        snapshot=snapshot,
                        user_commands=USER_COMMANDS,
                        admin_commands=ADMIN_COMMANDS,
                        subscription_commands=SUBSCRIPTION_COMMANDS,
                    )
                    cached = self.help_cache.lookup(mode)
                    if cached:
                        help_cache_paths[mode] = cached
                    elif rendered:
                        uncached_modes.append(mode)
                    else:
                        # 一个帮助图失败时仍继续生成另一种，避免一次局部故障放大为整天无缓存。
                        failed_modes.append(mode)

                logger.info(
                    "每日预缓存完成："
                    f"日历={calendar_image}（来源={image_state}），"
                    f"帮助图={', '.join(f'{mode}={path}' for mode, path in help_cache_paths.items()) or '无'}。"
                )
                if uncached_modes:
                    logger.warning(
                        "每日预缓存：以下帮助图本次已生成但未写入缓存，将由后续调用重试："
                        f"{', '.join(uncached_modes)}。"
                    )
                if failed_modes:
                    # 帮助图只是缓存预热，失败时收到命令会按需重渲染，不影响日报投递，
                    # 因此只记日志、不惊动管理员。
                    logger.error(
                        f"每日预缓存：帮助长图生成失败：{', '.join(failed_modes)}，"
                        "将在收到对应命令时按需重试。"
                    )
                await self.notification_manager.observe_health(outcome, "每日预缓存")
            except Exception:
                logger.error("每日预缓存执行失败。", exc_info=True)
                await self.notification_manager.notify(
                    f"【方舟日历异常告警】\n每日 {self._daily_precache_time} 预缓存未能完成，"
                    "详情请查看 AstrBot 日志。",
                    "daily_precache_failed",
                )

    async def _notify_operator_watches(self, snapshot) -> None:
        """Send new rate-up alerts and keep failures for the next refresh.

        Args:
            snapshot: Newly refreshed calendar.
        """
        try:
            hits = self.operator_watch_manager.pending_hits(snapshot.gacha_pools)
        except Exception:
            logger.exception("Operator watch check failed")
            await self.notification_manager.notify(
                "蹲池状态无法读取，请检查订阅记录及日志。", "watch_state_failed"
            )
            return
        grouped: dict[tuple[str, str], list] = defaultdict(list)
        for watch, pool in hits:
            grouped[(watch["session_id"], watch["user_id"])].append((watch, pool))
        for (session_id, user_id), items in grouped.items():
            try:
                components, mention = mention_parts(session_id, user_id, self.context)
                lines = [
                    self.messages.text(
                        "watch_hit",
                        user=mention if index == 0 else "",
                        operator=watch["operator"],
                        **self._pool_window(pool),
                    )
                    for index, (watch, pool) in enumerate(items)
                ]
                components.append(Comp.Plain(text="\n\n".join(lines)))
                if not await send_proactive(self.context, session_id, components, logger, f"蹲池提醒（订阅者 {user_id}）"):
                    continue
                self.operator_watch_manager.mark_notified_many([(watch, pool.id) for watch, pool in items])
                logger.info(f"蹲池提醒已投递至 {session_id}（订阅者 {user_id}，{len(items)} 条）。")
            except Exception:
                logger.error(f"向 {session_id} 发送蹲池提醒失败（订阅者 {user_id}）。", exc_info=True)

    async def _scheduled_report(self) -> None:
        if self._scheduled_report_lock.locked():
            logger.warning("定时方舟日报：已有任务正在执行，本次跳过。")
            return
        async with self._scheduled_report_lock:
            targets = list(dict.fromkeys(config_strings(self._value("scheduled_report", "target_sid_list", []))))
            refresh = bool(self._value("scheduled_report", "refresh_data_before_send", True))
            if not targets:
                logger.warning("定时方舟日报：目标 SID 为空，本次跳过。")
                return
            logger.info(f"定时方舟日报开始：目标 {len(targets)} 个会话，强制刷新={refresh}。")
            try:
                snapshot, outcome = await self.service.snapshot_with_outcome(force=refresh)
                (
                    image,
                    image_state,
                    manifest,
                ) = await self.image_manager.get_calendar_image(
                    snapshot, self.image_manager._display_config()
                )
                caption = self.messages.text("scheduled_report_caption")
                if image_state == "fallback":
                    caption += "\n" + self.image_manager.fallback_notice(
                        manifest, self.messages
                    )
                quality_notice = data_quality_notice(outcome.quality, self.messages)
                if quality_notice:
                    caption = f"{caption}\n{quality_notice}"
                async with self._delivery_lock:
                    sent, failed = await self._dispatch_reports(
                        "daily", targets, caption, image
                    )
                logger.info(f"定时方舟日报完成：成功 {sent}/{len(targets)}，图片来源={image_state}。")
                if failed:
                    await self.notification_manager.notify(
                        "【方舟日历异常告警】\n"
                        f"定时日报发送失败：{', '.join(failed)}\n"
                        f"成功发送：{sent}/{len(targets)}",
                        "scheduled_send_failed",
                    )
                await self.notification_manager.notify_refresh_status(snapshot, refresh, sent, len(targets), image_state, outcome)
                await self.notification_manager.observe_health(outcome, "定时日报")
            except Exception:
                logger.error("定时方舟日报执行失败。", exc_info=True)
                await self.notification_manager.notify(
                    "【方舟日历异常告警】\n定时日报未能完成，详情请查看 AstrBot 日志。",
                    "scheduled_report_failed",
                )

    async def _scheduled_birthday_greeting(self) -> None:
        if self._scheduled_birthday_greeting_lock.locked():
            logger.warning("自动生日祝贺：已有任务正在执行，本次跳过。")
            return
        async with self._scheduled_birthday_greeting_lock:
            targets = list(dict.fromkeys(config_strings(
                self._value("scheduled_birthday_greeting", "target_sid_list", [])
            )))
            if not targets:
                logger.warning("自动生日祝贺：目标 SID 为空，本次跳过。")
                return
            try:
                snapshot, outcome = await self.service.snapshot_with_outcome()
                birthdays = snapshot.today_birthdays
                if not birthdays:
                    logger.info("自动生日祝贺：今天没有干员生日，本次不发送。")
                    return
                date_key = datetime.now(CN_TZ).date().isoformat()
                pending_targets = self._birthday_greeting_pending_targets(targets, date_key)
                if not pending_targets:
                    logger.info("自动生日祝贺：目标会话今日均已发送，本次跳过。")
                    return
                names = "、".join(operator.name for operator in birthdays)
                text = self.messages.text(
                    "scheduled_birthday_greeting",
                    names=names,
                    count=len(birthdays),
                )
                quality_notice = data_quality_notice(outcome.quality, self.messages)
                if quality_notice:
                    text = f"{quality_notice}\n{text}"
                sent, failed = await self._send_scheduled_text(pending_targets, text)
                self._record_birthday_greeting_targets(sent, date_key)
                logger.info(
                    f"自动生日祝贺完成：寿星 {names}，成功 {len(sent)}/{len(pending_targets)}。"
                )
                if failed:
                    await self.notification_manager.notify(
                        "【方舟日历异常告警】\n"
                        f"自动生日祝贺发送失败：{', '.join(failed)}\n"
                        f"成功发送：{len(sent)}/{len(pending_targets)}",
                        "scheduled_birthday_greeting_failed",
                    )
                await self.notification_manager.observe_health(outcome, "自动生日祝贺")
            except Exception:
                logger.error("自动生日祝贺执行失败。", exc_info=True)
                await self.notification_manager.notify(
                    "【方舟日历异常告警】\n自动生日祝贺未能完成，详情请查看 AstrBot 日志。",
                    "scheduled_birthday_greeting_failed",
                )

    async def _scheduled_subscription_reminder(self) -> None:
        """发送已到期订阅；结束时间和提醒时间均来自订阅记录。"""
        if self._scheduled_subscription_reminder_lock.locked():
            logger.warning("订阅提醒任务：已有任务正在执行，本次跳过。")
            return
        async with self._scheduled_subscription_reminder_lock:
            try:
                pending = self.subscription_manager.get_due_reminders()
                if not pending:
                    logger.debug("订阅提醒任务：没有需要发送的提醒。")
                    return

                logger.info(f"订阅提醒任务：找到 {len(pending)} 个待提醒订阅。")

                # 按 (会话, 订阅者) 分组：同一人在同一会话的多条提醒合并成一条消息，
                # 但不同订阅者各发一条，避免一条消息里出现多个 At 组件。
                grouped: dict[tuple[str, str], list[Subscription]] = defaultdict(list)
                today = datetime.now(CN_TZ).date()
                for sub in pending:
                    grouped[(sub.session_id, sub.user_id)].append(sub)

                success_count = 0
                for (session_id, user_id), subs in grouped.items():
                    try:
                        components, mention = mention_parts(session_id, user_id, self.context)
                        lines = []
                        for index, sub in enumerate(subs):
                            end = parse_iso(sub.end_time).astimezone(CN_TZ)
                            days = (end.date() - today).days
                            end_day = {0: "今天", 1: "明天"}.get(days, f"{end:%m-%d}")
                            who = mention if index == 0 else ""
                            if sub.stage == "开始时":
                                lines.append(
                                    f"{who}「{sub.item_name}」已开始，{end_day} {end:%H:%M} 结束。"
                                )
                            else:
                                lines.append(
                                    self.messages.text(
                                        "subscription_reminder",
                                        user=who,
                                        name=sub.item_name,
                                        end_day=end_day,
                                        end_time=end.strftime("%H:%M"),
                                    )
                                )

                        use_at = bool(components)
                        components.append(Comp.Plain(text="\n\n".join(lines)))
                        if not await send_proactive(
                            self.context, session_id, components, logger, f"订阅提醒（订阅者 {user_id}）"
                        ):
                            self.subscription_manager.defer_reminders(
                                subs, datetime.now(CN_TZ) + timedelta(minutes=5)
                            )
                            continue

                        # 只标记本次确实发出去的订阅，失败的留到下一轮重试。
                        self.subscription_manager.mark_notified_many(subs)

                        success_count += len(subs)
                        logger.info(
                            f"订阅提醒已提交投递至 {session_id}（订阅者 {user_id}，"
                            f"{len(subs)} 个提醒，At={'是' if use_at else '否'}）。"
                        )
                    except Exception:
                        self.subscription_manager.defer_reminders(
                            subs, datetime.now(CN_TZ) + timedelta(minutes=5)
                        )
                        logger.error(
                            f"向 {session_id} 发送订阅提醒失败（订阅者 {user_id}）。", exc_info=True
                        )

                logger.info(f"订阅提醒任务完成：成功发送 {success_count} 个提醒。")
            except Exception:
                logger.exception("Subscription reminder failed")
                await self.notification_manager.notify(
                    "订阅提醒任务未完成，请检查订阅记录及日志。",
                    "subscription_state_failed",
                )
            finally:
                self._schedule_next_subscription_reminder()

    def _birthday_greeting_pending_targets(self, targets: list[str], date_key: str) -> list[str]:
        stored = self.service.cache.load_state("birthday_greeting_state.json")
        sent = stored.get("sent", {})
        if not isinstance(sent, dict) or not all(
            isinstance(day, str) for day in sent.values()
        ):
            raise ValueError("Invalid birthday greeting state")
        return [sid for sid in targets if sent.get(sid) != date_key]

    def _record_birthday_greeting_targets(self, targets: list[str], date_key: str) -> None:
        stored = self.service.cache.load_state("birthday_greeting_state.json")
        sent = stored.get("sent", {})
        if not isinstance(sent, dict) or not all(
            isinstance(day, str) for day in sent.values()
        ):
            raise ValueError("Invalid birthday greeting state")
        sent.update({sid: date_key for sid in targets})
        self.service.cache.save_state("birthday_greeting_state.json", {"sent": sent})

    async def _send_scheduled_text(self, targets: list[str], text: str) -> tuple[list[str], list[str]]:
        sent: list[str] = []
        failed: list[str] = []
        for sid in targets:
            if await send_proactive(self.context, sid, [Comp.Plain(text=text)], logger, "自动生日祝贺"):
                sent.append(sid)
            else:
                failed.append(sid)
        return sent, failed

    async def _scheduled_weekly(self) -> None:
        """Send the weekly digest to the configured report recipients."""
        targets = list(
            dict.fromkeys(
                config_strings(self._value("scheduled_report", "target_sid_list", []))
            )
        )
        if not targets:
            return
        try:
            text = await self._bulletin(WEEKLY_COMMAND.name, scheduled=True)
            async with self._delivery_lock:
                _, failed = await self._dispatch_reports("weekly", targets, text)
            if failed:
                await self.notification_manager.notify(
                    f"方舟周报发送失败，目标会话数 {len(failed)}。",
                    "weekly_send_failed",
                )
        except Exception:
            logger.exception("Weekly report failed")
            await self.notification_manager.notify(
                "方舟周报未能完成，请检查数据源及投递记录。", "weekly_failed"
            )

    async def _dispatch_reports(
        self,
        kind: str,
        targets: list[str],
        caption: str,
        image: Path | str | bytes | None = None,
        retry_id: str = "",
    ) -> tuple[int, list[str]]:
        """Record each recipient independently under the delivery lock.

        Args:
            kind: Daily or weekly report.
            targets: Current delivery targets.
            caption: Report body or image caption.
            image: Rendered daily calendar.
            retry_id: Pending delivery when retrying one recipient.

        Returns:
            Number of accepted deliveries and failed session IDs.
        """
        state = self.service.cache.load_state("report_delivery.json")
        pending = state.setdefault("pending", {})
        history = state.setdefault("history", [])
        if (
            not isinstance(history, list)
            or not isinstance(pending, dict)
            or any(
                not isinstance(row, dict)
                or not row.get("sid")
                or row.get("kind") not in ("daily", "weekly")
                for row in pending.values()
            )
        ):
            raise ValueError("Invalid report delivery state")
        retries = self._int_value(
            "scheduled_report", "retry_count", 2, minimum=0, maximum=6
        )
        failed = []
        for sid in targets:
            delivery_id = retry_id or uuid4().hex
            attempts = pending.get(delivery_id, {}).get("attempts", 0) + 1
            try:
                components = [Comp.Plain(text=caption)]
                if isinstance(image, bytes):
                    components.append(Comp.Image.fromBytes(image))
                elif image is not None:
                    components.append(Comp.Image.fromFileSystem(str(image)))
                ok = await send_proactive(
                    self.context, sid, components, logger, "Scheduled calendar"
                )
            except Exception:
                logger.exception("Report assembly failed")
                ok = False
            now = datetime.now(CN_TZ)
            retry_at = now + timedelta(minutes=min(30, 5 * attempts))
            row = {
                "id": delivery_id,
                "kind": kind,
                "sid": sid,
                "time": now.isoformat(),
                "success": ok,
                "attempts": attempts,
                "retry_at": "",
                "error": "" if ok else "投递失败，请检查平台连接和会话标识",
            }
            # A newer report supersedes older failures for the same session.
            for key, old in list(pending.items()):
                if old["sid"] == sid and old["kind"] == kind:
                    del pending[key]
            if not ok:
                failed.append(sid)
                if attempts <= retries and retry_at.date() == now.date():
                    row["retry_at"] = retry_at.isoformat()
                pending[delivery_id] = row
            history.append(row)
            del history[:-200]
            self.service.cache.save_state("report_delivery.json", state)
        return len(targets) - len(failed), failed

    async def retry_delivery(self, delivery_id: str) -> bool:
        """Rebuild a failed same-day report for a still-enabled recipient.

        Args:
            delivery_id: Opaque ID from the pending report list.

        Returns:
            Whether this retry was submitted successfully.
        """
        async with self._delivery_lock:
            state = self.service.cache.load_state("report_delivery.json")
            row = state.get("pending", {}).get(delivery_id)
            if not row:
                return False
            if (
                not isinstance(row, dict)
                or row.get("kind") not in ("weekly", "daily")
                or not isinstance(row.get("sid"), str)
            ):
                raise ValueError("Invalid pending delivery")
            kind, sid = row["kind"], row["sid"]
            flag = "enabled" if kind == "daily" else "weekly_enabled"
            if (
                parse_iso(row["time"]).date() != datetime.now(CN_TZ).date()
                or not self._value("scheduled_report", flag, False)
                or sid
                not in config_strings(
                    self._value("scheduled_report", "target_sid_list", [])
                )
            ):
                del state["pending"][delivery_id]
                self.service.cache.save_state("report_delivery.json", state)
                return False
            image = None
            try:
                if kind == "weekly":
                    caption = await self._bulletin(WEEKLY_COMMAND.name, scheduled=True)
                else:
                    snapshot, outcome = await self.service.snapshot_with_outcome()
                    (
                        image,
                        image_state,
                        manifest,
                    ) = await self.image_manager.get_calendar_image(
                        snapshot, self.image_manager._display_config()
                    )
                    caption = "\n".join(
                        filter(
                            None,
                            [
                                self.messages.text("scheduled_report_caption"),
                                data_quality_notice(outcome.quality, self.messages),
                                self.image_manager.fallback_notice(
                                    manifest, self.messages
                                )
                                if image_state == "fallback"
                                else "",
                            ],
                        )
                    )
            except Exception as exc:
                logger.exception("Report retry preparation failed")
                attempts = row["attempts"] + 1
                now = datetime.now(CN_TZ)
                next_at = now + timedelta(minutes=min(30, 5 * attempts))
                retries = self._int_value(
                    "scheduled_report", "retry_count", 2, minimum=0, maximum=6
                )
                retry = (
                    next_at.isoformat()
                    if attempts <= retries and next_at.date() == now.date()
                    else ""
                )
                row.update(
                    retry_at=retry,
                    error=type(exc).__name__,
                    attempts=attempts,
                    time=now.isoformat(),
                )
                history = state.setdefault("history", [])
                history.append(row)
                del history[:-200]
                self.service.cache.save_state("report_delivery.json", state)
                return False
            sent, _ = await self._dispatch_reports(
                kind, [sid], caption, image, retry_id=delivery_id
            )
            return sent == 1

    async def _retry_reports(self) -> None:
        """Retry only failed recipients, preserving successes across restarts."""
        try:
            now = datetime.now(CN_TZ)
            state = self.service.cache.load_state("report_delivery.json")
            pending = state.get("pending", {})
            if not isinstance(pending, dict) or not all(
                isinstance(row, dict) for row in pending.values()
            ):
                raise ValueError("Invalid report pending queue")
            for key, row in pending.items():
                if parse_iso(row["time"]).date() != now.date() or (
                    row.get("retry_at") and parse_iso(row["retry_at"]) <= now
                ):
                    await self.retry_delivery(key)
        except (ValueError, OSError, KeyError, TypeError):
            logger.exception("Report history unavailable, automatic retry paused")
            await self.notification_manager.notify(
                "推送记录暂时无法读取，已暂停本次自动重试。", "report_retry_failed"
            )

    @filter.command(SHOP_WATCH_COMMAND.name, alias=SHOP_WATCH_COMMAND.alias_set)
    async def shop_watch_command(
        self, event: AstrMessageEvent, operator_name: str = ""
    ):
        name = self._argument_text(event, SHOP_WATCH_COMMAND, operator_name).strip()
        if not name:
            yield event.plain_result("用法：/方舟蹲进店 干员名")
            return
        try:
            operator, candidates = await self.service.find_operator(name)
            if not operator:
                yield event.plain_result(self._operator_miss_text(name, candidates))
                return
            snapshot = await self.service.snapshot()
            user_id = str(event.message_obj.sender.user_id)
            session_id = event.unified_msg_origin
            watch = self.shop_watch_manager.add(operator.name, user_id, session_id)
            text = f"已关注「{operator.name}」的凭证兑换，每次进店提醒一次。"
            if any(
                row.get("name") == operator.name
                for row in snapshot.today_info.voucher_exchange
            ):
                text += "\n最近的凭证兑换名单中已有该干员。"
                self.shop_watch_manager.mark_notified(watch, "listed")
            yield event.plain_result(text)
        except Exception:
            logger.exception("Failed to register shop watch")
            yield event.plain_result("进店提醒设置失败，请稍后重试。")

    @filter.command(SHOP_UNWATCH_COMMAND.name, alias=SHOP_UNWATCH_COMMAND.alias_set)
    async def shop_unwatch_command(
        self, event: AstrMessageEvent, operator_name: str = ""
    ):
        name = self._argument_text(event, SHOP_UNWATCH_COMMAND, operator_name).strip()
        if not name:
            yield event.plain_result("用法：/方舟取消蹲进店 干员名")
            return
        try:
            user_id = str(event.message_obj.sender.user_id)
            sid = event.unified_msg_origin
            if name not in self.shop_watch_manager.user_operators(user_id, sid):
                operator, _ = await self.service.find_operator(name)
                name = operator.name if operator else name
            removed = self.shop_watch_manager.remove(name, user_id, sid)
            yield event.plain_result(
                f"已取消「{name}」的进店提醒。"
                if removed
                else "没有找到对应的进店提醒。"
            )
        except (OSError, ValueError):
            logger.exception("Shop watch storage unavailable")
            yield event.plain_result("进店提醒数据暂时无法读取，未更改任何记录。")

    @filter.command(DEADLINES_COMMAND.name)
    async def deadline_command(self, event: AstrMessageEvent):
        yield event.plain_result(await self._bulletin(DEADLINES_COMMAND.name))

    @filter.command(WEEKLY_COMMAND.name)
    async def weekly_command(self, event: AstrMessageEvent):
        yield event.plain_result(await self._bulletin(WEEKLY_COMMAND.name))

    @filter.command(CHANGES_COMMAND.name)
    async def changes_command(self, event: AstrMessageEvent):
        yield event.plain_result(await self._bulletin(CHANGES_COMMAND.name))

    @filter.command(ROSTER_COMMAND.name)
    async def roster_command(self, event: AstrMessageEvent, name: str = ""):
        query = self._argument_text(event, ROSTER_COMMAND, name).strip()
        yield event.plain_result(await self._bulletin(ROSTER_COMMAND.name, query))

    @filter.command(POSTS_COMMAND.name)
    async def official_posts_command(self, event: AstrMessageEvent):
        yield event.plain_result(await self._bulletin(POSTS_COMMAND.name))

    async def _bulletin(
        self, mode: str, query: str = "", *, scheduled: bool = False
    ) -> str:
        """Read one consistent snapshot for a summary or roster.

        Args:
            mode: Requested bulletin command.
            query: Optional pool name.
            scheduled: Propagate failures to the retry queue for scheduled reports.

        Returns:
            A plain text result including a fallback warning when necessary.
        """
        try:
            snapshot, outcome = await self.service.snapshot_with_outcome()
            now = datetime.now(CN_TZ)
            if outcome.quality == "failed":
                raise ValueError("No usable calendar snapshot")
            if mode == POSTS_COMMAND.name and self.bilibili_manager:
                posts = await self.bilibili_manager.source.recent_dynamics(
                    limit=20, download_images=False
                )
                await self.service.cache_bilibili_gacha_banners(posts)
            state = self.service.cache.load_state("calendar_changes.json")
            if mode == CHANGES_COMMAND.name:
                if outcome.quality != "fallback":
                    update_schedule(
                        state,
                        snapshot,
                        self.service.cache.load("official_posts.json") or [],
                    )
                rows = [
                    f"{parse_iso(item['time']):%m-%d %H:%M}　{item['text']}"
                    for item in reversed(state.get("changes", [])[-10:])
                ]
                text = "\n\n".join(rows) or "暂无卡池变更。首次检查将建立基线。"
            elif mode == POSTS_COMMAND.name:
                links = announcement_links(
                    snapshot, self.service.cache.load("official_posts.json") or []
                )
                rows = [
                    f"{item.name}\n{links[item.id]}"
                    for item in (
                        *snapshot.events,
                        *snapshot.long_term_events,
                        *snapshot.gacha_pools,
                    )
                    if item.id in links
                ]
                text = "\n\n".join(rows) or "近期官方动态中没有匹配到完整活动名。"
            elif mode == ROSTER_COMMAND.name:
                rows = []
                for pool in snapshot.gacha_pools:
                    if (
                        parse_iso(pool.end) <= now
                        or query.casefold() not in pool.name.casefold()
                    ):
                        continue
                    rows.append(
                        f"{pool.name} · {parse_iso(pool.start):%m-%d %H:%M} 至 {parse_iso(pool.end):%m-%d %H:%M}\n"
                        + (pool_roster(pool) or "名单暂未公布")
                    )
                text = "\n\n".join(rows) or "没有匹配到未结束的卡池。"
            else:
                if mode == WEEKLY_COMMAND.name:
                    state["announcements"] = announcement_links(
                        snapshot, self.service.cache.load("official_posts.json") or []
                    )
                text = schedule_text(snapshot, state, mode == WEEKLY_COMMAND.name, now)
            return "\n".join(
                filter(
                    None, [data_quality_notice(outcome.quality, self.messages), text]
                )
            )
        except Exception:
            logger.exception("Calendar bulletin failed")
            if scheduled:
                raise
            return "日程暂时不可用，请稍后重试。"

    def _queue_watch_check(self, snapshot) -> None:
        """Coalesce concurrent refreshes without blocking the command that refreshed.

        Args:
            snapshot: A new non-fallback snapshot.
        """
        self._pending_watch_snapshot = snapshot
        if self._watch_task is None or self._watch_task.done():
            self._watch_task = asyncio.create_task(
                self._drain_watch_checks(), name="ark_calendar_watch_checks"
            )

    async def _scheduled_watch_check(self) -> None:
        """Keep watches active even when image pre-rendering is disabled."""
        try:
            if not (
                self.operator_watch_manager._load()
                or self.shop_watch_manager._load()
                or any(
                    s.item_type == "gacha"
                    for s in self.subscription_manager._load_all_subscriptions().values()
                )
            ):
                return
            last = self.service.last_snapshot
            interval = self._int_value(
                "cache_and_render",
                "watch_interval_minutes",
                60,
                minimum=5,
                maximum=1440,
            )
            if last and datetime.now(CN_TZ) - parse_iso(last.generated_at) < timedelta(
                minutes=interval, seconds=-60
            ):
                return
            await self.service.snapshot(force=True)
        except (ValueError, OSError):
            logger.exception("Watch state unavailable")
            await self.notification_manager.notify(
                "订阅或推送记录异常，原文件已保留。请检查日志及 .bak 文件。",
                "watch_state_failed",
            )
        except Exception:
            logger.exception("Scheduled watch refresh failed")

    async def _drain_watch_checks(self) -> None:
        """Persist new observations before dispatching personalized alerts."""
        while self._pending_watch_snapshot is not None:
            snapshot = self._pending_watch_snapshot
            self._pending_watch_snapshot = None
            try:
                state = self.service.cache.load_state("calendar_changes.json")
                changes = update_schedule(
                    state,
                    snapshot,
                    self.service.cache.load("official_posts.json") or [],
                )
                active = {
                    (sub.item_id, sub.session_id, sub.user_id)
                    for sub in self.subscription_manager._load_all_subscriptions().values()
                    if sub.item_type == "gacha"
                    and parse_iso(sub.end_time) > datetime.now(CN_TZ)
                }
                queued = state.setdefault("pending", {})
                for change in changes:
                    for item_id, sid, user in active:
                        if item_id == change["item_id"]:
                            queued[uuid4().hex] = {**change, "sid": sid, "user": user}
                self.service.cache.save_state("calendar_changes.json", state)
                for key, row in list(queued.items()):
                    sid, user = row["sid"], row["user"]
                    if (row["item_id"], sid, user) in active and parse_iso(
                        row["end"]
                    ) > datetime.now(CN_TZ):
                        parts, mention = mention_parts(sid, user, self.context)
                        parts.append(
                            Comp.Plain(
                                text=f"{mention}卡池变更提醒\n{row['text']}\n原订阅时间保持不变。如需调整，请重新订阅。"
                            )
                        )
                        if not await send_proactive(
                            self.context, sid, parts, logger, "Calendar change"
                        ):
                            continue
                    del queued[key]
                    self.service.cache.save_state("calendar_changes.json", state)
                await self._notify_operator_watches(snapshot)
                available = {
                    row["name"]
                    for row in snapshot.today_info.voucher_exchange
                    if row.get("name")
                }
                if not available or not any(
                    s.name == "PRTS / 首页" and s.ok and not s.used_cache
                    for s in snapshot.source_states
                ):
                    continue
                watches = self.shop_watch_manager._load()
                changed = False
                for row in watches.values():
                    if row["operator"] not in available and row["notified_pools"]:
                        row["notified_pools"] = []
                        changed = True
                if changed:
                    self.shop_watch_manager._save(watches)
                for row in watches.values():
                    if row["operator"] not in available or row["notified_pools"]:
                        continue
                    sid, user = row["session_id"], row["user_id"]
                    parts, mention = mention_parts(sid, user, self.context)
                    parts.append(
                        Comp.Plain(
                            text=f"{mention}「{row['operator']}」进入凭证兑换名单了。"
                        )
                    )
                    if await send_proactive(
                        self.context, sid, parts, logger, "Shop watch"
                    ):
                        self.shop_watch_manager.mark_notified(row, "listed")
            except Exception:
                logger.exception("Failed to process calendar watch state")
                await self.notification_manager.notify(
                    "卡池或进店提醒未完成，原始记录已保留，请检查日志。",
                    "watch_state_failed",
                )
