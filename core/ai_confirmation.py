"""AI 只能提议订阅变更；由同一会话的发起人通过新消息确认。"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime
from time import monotonic

from .command_args import parse_hhmm
from .models import parse_iso
from .subscription import (
    CN_TZ,
    SHOP_ITEM_SUFFIX,
    drop_paired_shops,
    match_by_name,
    shop_timeline_item,
)

BUTTON_ID = "ark_calendar:confirm"
TTL = 120
_INVALID = "确认无效或已过期，请在原会话重新发起。"
_CHANGED = "日程或订阅已变化，未执行。请重新发起并核对预览。"
_STALE = "日历快照不可用或已过期，请先查询 /方舟日历，再重新发起订阅。"


@dataclass(frozen=True, slots=True)
class _Pending:
    code: str
    expires: float
    message_id: str
    action: str
    query: str
    remind_time: str
    target: tuple


def _owner(event) -> tuple[str, str] | None:
    """UMO 在群内可由多人共享，必须再绑定真实发件人。"""
    message = getattr(event, "message_obj", None)
    user = str(getattr(getattr(message, "sender", None), "user_id", "") or "")
    sid = str(getattr(event, "unified_msg_origin", "") or "")
    parts = sid.split(":", 2)
    if (
        getattr(event, "event_kind", "message") != "message"
        or not user.strip()
        or user == str(getattr(message, "self_id", ""))
        or len(parts) != 3
        or not all(part.strip() for part in parts)
    ):
        return None
    return user, sid


async def _send_preview(event, text: str, code: str) -> None:
    import astrbot.api.message_components as comp
    from astrbot.api.event import MessageChain, filter

    command = f"/方舟确认 {code}"
    if (
        hasattr(filter, "button_action")
        and hasattr(comp, "ActionRow")
        and hasattr(comp, "Button")
        and event.get_platform_name() in {
            "qq_official", "qq_official_webhook", "telegram", "lark", "dingtalk",
            "discord", "slack", "line", "kook", "satori", "wecom", "wecom_ai_bot",
            "webchat", "mattermost",
        }
    ):
        button = comp.Button(
            id=BUTTON_ID,
            label="确认操作",
            action=comp.Button.CallbackAction(data={"code": code}),
        )
        row = comp.ActionRow(buttons=[button], action_timeout=TTL, fallback_text=command)
        chain = [comp.Plain(text=text), row]
    else:
        chain = [comp.Plain(text=f"{text}\n{command}")]
    await event.send(MessageChain(chain))


class AIConfirmation:
    """每个用户、会话仅保留最新一份短时预览，不持久化或缓存整张快照。"""

    def __init__(self, plugin, enabled_names):
        self.plugin = plugin
        self.enabled_names = enabled_names
        self.pending: dict[tuple[str, str], _Pending] = {}
        self.closed = False

    def close(self) -> None:
        self.closed = True
        self.pending.clear()

    def _enabled(self, action: str) -> bool:
        value = self.plugin.service.value
        name = f"ark_calendar_{action}"
        tools = getattr(self.plugin, "_registered_ai_tools", None)
        return (
            not self.closed
            and action in {"subscribe", "unsubscribe"}
            and value("ai", "enabled", False) is True
            and value("ai", "allow_subscription_mutations", False) is True
            and name in self.enabled_names(self.plugin)
            and (tools is None or any(t.name == name and getattr(t, "active", True) for t in tools))
        )

    def _resolve(self, owner, action, query):
        """预览与提交共用匹配规则。比对所有受影响阶段和商店，避免误删新订阅。"""
        manager = self.plugin.subscription_manager
        if action == "subscribe":
            # snapshot() 可能发起网络请求，刷新后还会触发蹲池等检查。
            cached = self.plugin.service.cached_snapshot()
            if not cached or cached[1] not in {"fresh", "degraded"}:
                return {"ok": False, "error": "snapshot_unavailable", "note": _STALE}
            snapshot = cached[0]
            items = self.plugin._find_timeline_items(snapshot, query)
            if not items and query.casefold() in {"下个卡池", "下一个卡池", "next pool"}:
                now = datetime.now(CN_TZ)
                future = []
                for pool in snapshot.gacha_pools:
                    try:
                        if now < parse_iso(pool.start) < parse_iso(pool.end):
                            future.append(pool)
                    except (AttributeError, TypeError, ValueError):
                        continue
                first = min(future, key=lambda pool: parse_iso(pool.start), default=None)
                items = [first] if first else []
            if not items:
                return {"ok": False, "error": "item_not_found", "query": query}
        else:
            records = manager.get_user_subscriptions(*owner, read_only=True)
            items = drop_paired_shops(match_by_name(records, query, lambda sub: sub.item_name))
            if not items:
                return {"ok": False, "error": "subscription_not_found", "query": query}
        if len(items) > 1:
            names = [i.name if action == "subscribe" else i.item_name for i in items[:10]]
            return {"ok": False, "error": "multiple_matches", "candidates": names}
        item = items[0]
        if action == "subscribe":
            records = manager.get_user_subscriptions(*owner, read_only=True)
            item_id = item.id
            identity = (item.id, item.name, item.category, item.start, item.end, item.exchange_end)
        else:
            item_id = item.item_id
            identity = (item.item_id, item.item_name, item.item_type, item.end_time)
        ids = {item_id, item_id + SHOP_ITEM_SUFFIX}
        affected = tuple(sorted(
            (s.item_id, s.stage, s.revision, s.subscribed_at, s.end_time, s.remind_time, s.remind_at)
            for s in records if s.item_id in ids
        ))
        return item, (identity, affected)

    async def preview(self, event, action: str, item_name: str, remind_time: str = "12:00") -> dict:
        if not self._enabled(action):
            return {"ok": False, "error": "subscription_mutations_disabled"}
        owner = _owner(event)
        if not owner:
            return {"ok": False, "error": "user_message_required"}
        query = str(item_name or "").strip()
        if not query:
            return {"ok": False, "error": "item_name_required"}
        clock = parse_hhmm(str(remind_time or "12:00"))
        if not clock:
            return {"ok": False, "error": "invalid_remind_time", "expected": "HH:MM"}
        result = self._resolve(owner, action, query)
        if isinstance(result, dict):
            return result
        item, target = result
        if action == "subscribe":
            name, end = item.name, item.end
            text = f"订阅「{name}」，结束前一天 {clock} 提醒"
            shop = shop_timeline_item(item)
            if shop:
                text += f"；含商店关闭提醒（{parse_iso(shop.end):%Y-%m-%d %H:%M} 关闭）"
        else:
            name, end = item.item_name, item.end_time
            text = f"取消「{name}」的全部阶段及关联商店提醒"
        text += f"。\n项目结束：{parse_iso(end).astimezone(CN_TZ):%Y-%m-%d %H:%M}（北京时间）。请本人在 2 分钟内确认。"
        now = monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v.expires > now}
        if len(self.pending) >= 512 and owner not in self.pending:
            self.pending.pop(next(iter(self.pending)))
        code = secrets.token_hex(5)
        pending = _Pending(code, now + TTL, getattr(event.message_obj, "message_id", ""), action, query, clock, target)
        self.pending[owner] = pending
        try:
            await _send_preview(event, text, code)
        except BaseException:
            if self.pending.get(owner) is pending:
                del self.pending[owner]
            raise
        # 只在会话中发送验证码，工具返回值不向模型提供可提交的参数。
        preview = {"ok": False, "requires_confirmation": True, "action": action, "item_name": name, "end_time": end}
        if action == "subscribe":
            preview.update(item_type=item.category, remind_time=clock)
        return preview

    async def confirm_button(self, event) -> str:
        click = event.get_button_interaction()
        if not click or click.action_id != BUTTON_ID or not isinstance(click.data, dict):
            return _INVALID
        return self._commit(event, click.data.get("code"))

    async def confirm(self, event, code: str) -> str:
        text = str(getattr(event, "message_str", "")).strip().lstrip("/!！#.")
        if not code or text.split() != ["方舟确认", code]:
            return "请按预览发送 /方舟确认 <确认码>。"
        return self._commit(event, code)

    def _commit(self, event, code) -> str:
        owner = _owner(event)
        pending = self.pending.get(owner) if owner else None
        if (
            not pending or not isinstance(code, str) or pending.code != code
            or (pending.message_id and pending.message_id == getattr(event.message_obj, "message_id", ""))
        ):
            return _INVALID
        # 同一事件循环内，消费、复核、提交之间不让出控制权。
        del self.pending[owner]
        if pending.expires <= monotonic() or not self._enabled(pending.action):
            return _INVALID
        result = self._resolve(owner, pending.action, pending.query)
        if pending.expires <= monotonic() or self.closed:
            return _INVALID
        if isinstance(result, dict):
            return result.get("note", _CHANGED)
        if result[1] != pending.target:
            return _CHANGED
        item, _ = result
        manager = self.plugin.subscription_manager
        if pending.action == "subscribe":
            if parse_iso(item.end) <= datetime.now(CN_TZ):
                return _CHANGED
            manager.add_subscription(item, *owner, pending.remind_time)
            self.plugin._ensure_subscription_scheduler()
            return f"已订阅「{item.name}」，结束前一天 {pending.remind_time} 提醒。"
        if not manager.remove_subscription(item.item_id, *owner):
            return _CHANGED
        self.plugin._schedule_next_subscription_reminder()
        return f"已取消「{item.item_name}」的订阅。"
