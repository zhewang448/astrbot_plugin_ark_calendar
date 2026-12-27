"""AstrBot 工具：返回结构化文本；公招结果图和订阅确认提示直发当前会话。"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

import astrbot.api.message_components as Comp
from astrbot.api.event import MessageChain

try:
    from astrbot.api import FunctionTool, ToolSet
except ImportError:  # 兼容尚未从公共 API 导出工具类型的版本。
    from astrbot.core.agent.tool import FunctionTool, ToolSet

from .ai_context import (
    compact_json_data,
    operator_data,
    snapshot_data,
    timeline_item_data,
)
from .recruitment_calculator import RecruitmentCalculator

TOOL_NAMES = (
    "ark_calendar_today",
    "ark_calendar_events",
    "ark_calendar_birthday",
    "ark_calendar_recruitment",
    "ark_calendar_recurrence",
    "ark_calendar_subscriptions",
    "ark_calendar_status",
    "ark_calendar_bilibili",
    "ark_calendar_operator_history",
    "ark_calendar_subscribe",
    "ark_calendar_unsubscribe",
    "ark_calendar_recruitment_image",
)

MUTATION_TOOL_NAMES = {"ark_calendar_subscribe", "ark_calendar_unsubscribe"}
# 历代"全部默认工具"列表：v0.9.8 的前 8 个、v1.2.x 的前 11 个。保存的列表恰好等于其中之一时，
# 视为用户从未手动挑选过，升级后自动补齐新增函数。
LEGACY_DEFAULT_TOOL_SETS = (frozenset(TOOL_NAMES[:8]), frozenset(TOOL_NAMES[:11]))


def _enabled_names(plugin: Any) -> set[str]:
    configured = plugin.service.value("ai", "enabled_tools", list(TOOL_NAMES))
    if not isinstance(configured, list):
        return set(TOOL_NAMES)
    selected = {str(name).strip() for name in configured if str(name).strip()} & set(TOOL_NAMES)
    # 兼容新增可选函数前已经保存的“全部默认工具”列表。
    if selected in LEGACY_DEFAULT_TOOL_SETS:
        return set(TOOL_NAMES)
    return selected


def _json(value: Any) -> str:
    return json.dumps(compact_json_data(value), ensure_ascii=False, separators=(",", ":"))


class CalendarTool(FunctionTool):
    """AstrBot 按工具类的模块判断所属插件，而非按 handler 所在模块。"""


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str], handler) -> FunctionTool:
    return CalendarTool(
        name=name,
        description=description,
        parameters={"type": "object", "properties": properties, "required": required},
        handler=handler,
    )


def _tool_registry(context: Any) -> list[FunctionTool] | None:
    getter = getattr(context, "get_llm_tool_manager", None)
    registry = getattr(getter(), "func_list", None) if callable(getter) else None
    return registry if isinstance(registry, list) else None


def unregister_ai_tools(plugin: Any) -> None:
    """只移除当前实例实际注册的对象；按名称删除可能误删后装的同名工具。"""
    owned = getattr(plugin, "_registered_ai_tools", ())
    if not owned:
        return
    registry = _tool_registry(plugin.context)
    if registry is not None:
        owned_ids = {id(tool) for tool in owned}
        registry[:] = [tool for tool in registry if id(tool) not in owned_ids]
    plugin._registered_ai_tools = ()


def register_ai_tools(plugin: Any) -> None:
    """重载时替换本实例的工具，不接管外部同名工具（包括被停用的工具）。"""
    unregister_ai_tools(plugin)
    logger = plugin.service.logger
    if not plugin.service.value("ai", "enabled", False):
        logger.info("方舟日历 AI 工具未启用。")
        return
    add = getattr(plugin.context, "add_llm_tools", None)
    registry = _tool_registry(plugin.context)
    if not callable(add) or registry is None:
        logger.warning("当前 AstrBot 版本无法安全管理 AI 工具，已跳过注册。")
        return

    # add_llm_tools 遇到同名工具会先删除原工具，必须在调用前排除。
    taken = {tool.name for tool in registry}
    tools = build_ai_tools(plugin).tools
    for tool in tools:
        if tool.name in taken:
            logger.warning("已存在同名工具，跳过注册：%s", tool.name)
    batch = tuple(tool for tool in tools if tool.name not in taken)
    if not batch:
        return
    plugin._registered_ai_tools = batch
    try:
        add(*batch)
    except Exception:
        unregister_ai_tools(plugin)
        raise
    logger.info("方舟日历 AI 工具已注册：%s", ", ".join(tool.name for tool in batch))


def build_ai_tools(plugin: Any) -> ToolSet:
    max_items = plugin.service.int_value("ai", "max_items", 30, minimum=1, maximum=100)
    enabled_names = _enabled_names(plugin)
    allow_mutations = bool(plugin.service.value("ai", "allow_subscription_mutations", False))
    if not allow_mutations:
        enabled_names -= MUTATION_TOOL_NAMES

    async def today(event):
        snapshot, outcome = await plugin.service.snapshot_with_outcome()
        data = snapshot_data(snapshot, outcome, max_items=max_items)
        return _json(
            {
                "calendar": data["calendar_date"],
                "today_info": data["today_info"],
                "birthdays": data["today_birthdays"],
                "quality": outcome.quality,
                "used_cache": outcome.used_cache,
                "as_of": snapshot.generated_at,
            }
        )

    async def events(event, query: str = "", limit: int = 20):
        snapshot, outcome = await plugin.service.snapshot_with_outcome()
        needle = str(query or "").strip().casefold()
        items = []
        for item in (
            *snapshot.events,
            *snapshot.gacha_pools,
            *snapshot.long_term_events,
        ):
            if (
                needle
                and needle not in item.name.casefold()
                and needle not in item.detail.casefold()
            ):
                continue
            items.append(timeline_item_data(item))
            if len(items) >= max(1, min(int(limit), max_items)):
                break
        return _json(
            {
                "items": items,
                "quality": outcome.quality,
                "used_cache": outcome.used_cache,
                "as_of": snapshot.generated_at,
            }
        )

    async def birthday(event, name: str):
        operator, candidates = await plugin.service.find_operator(name)
        return _json({"operator": operator_data(operator) if operator else None, "candidates": candidates})

    async def calculate_recruitment(tags: list[str]) -> tuple[dict[str, Any] | None, list[str], list[dict]]:
        """公招文字与结果图两个工具共用的计算；第一项不为 None 时是应直接返回的错误载荷。"""
        if not plugin.recruitment_source:
            return {"error": "recruitment_source_uninitialized"}, [], []
        pool = await plugin.recruitment_source.get_recruitment_pool()
        calculator = RecruitmentCalculator(pool.get("characters", []))
        valid, invalid = calculator.normalize_tags([str(tag) for tag in tags])
        if invalid:
            return {"valid_tags": valid, "invalid_tags": invalid, "results": []}, valid, []
        max_tags = plugin.service.recruit_max_tags()
        if max_tags is not None and len(valid) > max_tags:
            return {"valid_tags": valid, "error": "too_many_tags", "max_tags": max_tags, "results": []}, valid, []
        return None, valid, calculator.calculate(valid) if valid else []

    async def recruitment(event, tags: list[str]):
        error, valid, results = await calculate_recruitment(tags)
        if error is not None:
            return _json(error)
        return _json({"valid_tags": valid, "results": results})

    async def recruitment_image(event, tags: list[str]):
        error, valid, results = await calculate_recruitment(tags)
        if error is not None:
            return _json({**error, "image_sent": False})
        if not valid:
            return _json({"valid_tags": [], "error": "no_valid_tags", "image_sent": False})
        # 图片已经包含完整干员列表，返回给模型的只保留摘要，避免上下文过大。
        summary = [
            {
                "tags": result.get("tag_combinations") or [result.get("tags", [])],
                "min_rarity": result.get("min_rarity"),
                "operators": [operator.get("name") for operator in result.get("operators", [])],
            }
            for result in results[:max_items]
        ]
        try:
            rendered = await plugin.renderer.recruitment_result(results, valid)
        except Exception:
            plugin.service.logger.warning("AI 公招结果图渲染失败，改为返回文字结果。", exc_info=True)
            rendered = None
        if not (
            isinstance(rendered, bytes)
            or isinstance(rendered, (str, Path))
            and Path(rendered).is_file()
        ):
            return _json(
                {
                    "image_sent": False,
                    "error": "render_failed",
                    "valid_tags": valid,
                    "results": summary,
                }
            )
        # 直接发到当前会话后仍返回文字摘要：返回 None 会让宿主结束本轮 Agent，模型无法再补充说明。
        image = (
            Comp.Image.fromBytes(rendered)
            if isinstance(rendered, bytes)
            else Comp.Image.fromFileSystem(str(rendered))
        )
        await event.send(MessageChain([image]))
        return _json({
            "image_sent": True,
            "valid_tags": valid,
            "results": summary,
            "note": "公招结果图已发送给用户，回复时简要说明即可，不必逐条复述。",
        })

    async def recurrence(event, scope: str = ""):
        report = await plugin.service.recurrence_report(scope)
        return _json(report)

    async def operator_history(event, name: str):
        # 必须带 all：只写“全部”会套用默认显示数量，排行靠后的干员会被截掉。
        report = await plugin.service.recurrence_report("全部 all")
        needle = str(name or "").strip().casefold()
        rows = [row for row in report.get("rows", []) if needle in str(row.get("name", "")).casefold()]
        return _json({
            "query": name,
            "matches": [
                {
                    "name": row.get("name"),
                    "rarity": row.get("rarity"),
                    "pool_type": row.get("pool_type"),
                    "last_rate_up_end": row.get("rate_up_end"),
                    "rate_up_count": row.get("rate_up_count", 0),
                    "rate_up_ongoing": row.get("rate_up_ongoing", False),
                }
                for row in rows
            ],
            "as_of": report.get("date"),
        })

    # 兼容旧版调用传入的 confirmed，但模型的参数永远不能替代用户确认。
    async def subscribe(event, item_name: str, remind_time: str = "12:00", confirmed: bool = False):
        return _json(await plugin.ai_confirmation.preview(event, "subscribe", item_name, remind_time))

    async def unsubscribe(event, item_name: str, confirmed: bool = False):
        return _json(await plugin.ai_confirmation.preview(event, "unsubscribe", item_name))

    async def subscriptions(event):
        user_id = str(event.message_obj.sender.user_id)
        session_id = event.unified_msg_origin
        records = plugin.subscription_manager.get_user_subscriptions(user_id, session_id, read_only=True)
        return _json(
            {
                "subscriptions": [
                    {
                        "item_name": item.item_name,
                        "item_type": item.item_type,
                        "end_time": item.end_time,
                        "remind_time": item.remind_time,
                        "stage": item.stage,
                        "remind_at": item.remind_at,
                        "notified": item.notified,
                    }
                    for item in records
                ]
            }
        )

    async def status(event):
        snapshot, outcome = await plugin.service.snapshot_with_outcome()
        return _json(
            {
                "quality": outcome.quality,
                "error": outcome.error,
                "used_cache": outcome.used_cache,
                "finished_at": outcome.finished_at,
                "sources": [asdict(item) for item in outcome.source_states],
            }
        )

    async def bilibili(event, limit: int = 10):
        if not plugin.bilibili_manager:
            return _json({"error": "bilibili_uninitialized", "items": []})
        dynamics = await plugin.bilibili_manager.query_list(max(1, min(int(limit), max_items)))
        items = []
        for item in dynamics:
            items.append({key: item.get(key) for key in ("id", "title", "link", "pub_date", "dynamic_type", "description_text") if item.get(key) not in (None, "")})
        return _json({"items": items})

    tools = [
        _tool("ark_calendar_today", "查询今日作战、芯片、提醒和生日。返回 JSON 文本，不包含图片。", {}, [], today),
        _tool("ark_calendar_events", "查询活动和卡池时间轴，可按名称筛选。返回 JSON 文本，不包含图片。", {"query": {"type": "string", "description": "活动或卡池名称关键词，可留空"}, "limit": {"type": "integer", "description": "最多返回条数"}}, [], events),
        _tool("ark_calendar_birthday", "查询指定干员生日和基础资料。", {"name": {"type": "string", "description": "干员名称"}}, ["name"], birthday),
        _tool("ark_calendar_recruitment", "根据公开招募标签计算可招募干员，只返回文字 JSON。", {"tags": {"type": "array", "items": {"type": "string"}, "description": "游戏内公招标签列表"}}, ["tags"], recruitment),
        _tool("ark_calendar_recruitment_image", "根据公开招募标签计算可招募干员，并把招募终端结果图直接发送给用户；返回文字摘要。用户想看结果图时使用，只要文字答案时用 ark_calendar_recruitment。", {"tags": {"type": "array", "items": {"type": "string"}, "description": "游戏内公招标签列表"}}, ["tags"], recruitment_image),
        _tool("ark_calendar_recurrence", "查询干员未复刻排行，可填写六星、五星、标准、中坚或数量。", {"scope": {"type": "string", "description": "排行筛选条件，可留空"}}, [], recurrence),
        _tool("ark_calendar_operator_history", "查询指定干员最近一次 UP 结束日期和累计 UP 次数，不包含进店历史。", {"name": {"type": "string", "description": "干员名称"}}, ["name"], operator_history),
        _tool("ark_calendar_subscriptions", "查询当前用户在当前会话中的活动和卡池订阅。", {}, [], subscriptions),
        _tool("ark_calendar_status", "查询数据源刷新质量、缓存使用情况和来源状态。", {}, [], status),
        _tool("ark_calendar_bilibili", "查询官方 B 站动态的文字摘要和链接。", {"limit": {"type": "integer", "description": "最多返回条数"}}, [], bilibili),
        _tool("ark_calendar_subscribe", "预览活动或卡池订阅。仅生成预览，不写入；须由用户在当前会话中亲自确认。", {"item_name": {"type": "string", "description": "活动或卡池名称"}, "remind_time": {"type": "string", "description": "HH:MM，默认 12:00"}}, ["item_name"], subscribe),
        _tool("ark_calendar_unsubscribe", "预览取消当前用户在当前会话中的订阅。仅生成预览，不写入；须由用户在当前会话中亲自确认。", {"item_name": {"type": "string", "description": "活动或卡池名称"}}, ["item_name"], unsubscribe),
    ]
    return ToolSet([tool for tool in tools if tool.name in enabled_names])
