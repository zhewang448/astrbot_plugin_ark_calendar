"""AI 提案只发给隔离的消息接收器，确认使用临时目录中的真实订阅文件。"""

import asyncio
import importlib
import json
import sys
from dataclasses import replace
from datetime import datetime, timedelta
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from core import ai_confirmation as confirmation
from core.models import CalendarSnapshot, TimelineItem
from core.subscription import CN_TZ, SubscriptionManager, match_by_name

SID = "demo:GroupMessage:one"


def event(code="", *, user="alice", sid=SID, platform="aiocqhttp", mid="reply"):
    return NS(
        event_kind="message",
        unified_msg_origin=sid,
        message_obj=NS(sender=NS(user_id=user), self_id="bot", message_id=mid),
        message_str=f"/方舟确认 {code}" if code else "请帮我订阅",
        get_platform_name=lambda: platform,
        get_button_interaction=lambda: NS(action_id=confirmation.BUTTON_ID, data={"code": code}),
        send=AsyncMock(),
    )


@pytest.fixture
def app(tmp_path, monkeypatch):
    for name in ("astrbot", "astrbot.api", "astrbot.api.event", "astrbot.api.message_components"):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    api = sys.modules["astrbot.api"]
    api.FunctionTool = NS
    api.ToolSet = lambda tools: NS(tools=tools)
    sys.modules["astrbot.api.event"].MessageChain = list
    sys.modules["astrbot.api.event"].filter = NS(button_action=Mock())
    components = sys.modules["astrbot.api.message_components"]
    components.Plain = components.ActionRow = NS
    components.Button = type("Button", (NS,), {"CallbackAction": NS})
    monkeypatch.delitem(sys.modules, "core.ai_tools", raising=False)
    module = importlib.import_module("core.ai_tools")
    now = datetime.now(CN_TZ)
    start = (now + timedelta(days=1)).isoformat()
    end = (now + timedelta(days=5)).isoformat()
    pool = TimelineItem("p", "测试寻访", "gacha", "标准寻访", start, end)
    activity = TimelineItem(
        "e", "测试活动", "event", "活动", start, end,
        exchange_end=(now + timedelta(days=8)).strftime("%Y-%m-%d %H:%M"),
    )
    snapshot = CalendarSnapshot(now.isoformat(), now.date().isoformat(), start, end,
                                events=[activity], gacha_pools=[pool])
    settings = {"enabled": True, "allow_subscription_mutations": True}
    plugin = NS(
        settings=settings,
        snapshot=snapshot,
        service=NS(
            value=lambda section, key, default: settings.get(key, default),
            int_value=lambda section, key, default, **_: default,
            cached_snapshot=Mock(return_value=(snapshot, "fresh")),
        ),
        subscription_manager=SubscriptionManager(tmp_path, Mock()),
        _find_timeline_items=lambda snap, q: match_by_name(
            snap.events + snap.gacha_pools, q, lambda item: item.name
        ),
        _ensure_subscription_scheduler=Mock(),
        _schedule_next_subscription_reminder=Mock(),
    )
    plugin.ai_confirmation = confirmation.AIConfirmation(plugin, module._enabled_names)
    plugin.tools = {t.name: t for t in module.build_ai_tools(plugin).tools}
    plugin._registered_ai_tools = tuple(plugin.tools.values())
    plugin.path = plugin.subscription_manager.cache.path("subscriptions.json")
    yield plugin
    sys.modules.pop("core.ai_tools", None)


def preview(app, action="subscribe", name="测试活动", *, confirmed=True):
    origin = event(mid="request")
    tool = app.tools["ark_calendar_" + action]
    assert "confirmed" not in tool.parameters["properties"]
    result = asyncio.run(tool.handler(origin, item_name=name, confirmed=confirmed))
    assert json.loads(result)["requires_confirmation"] is True
    chain = origin.send.await_args.args[0]
    assert len(chain) == 1 and "/方舟确认 " in chain[0].text
    code = chain[0].text.split()[-1]
    assert code not in result and SID not in result
    return code


def submit(app, code, **kwargs):
    return asyncio.run(app.ai_confirmation.confirm(event(code, **kwargs), code))


@pytest.mark.parametrize("flag", [True, "true", "false", 1, False])
def test_model_parameter_never_commits_and_user_must_confirm_in_new_message(app, flag):
    code = preview(app, confirmed=flag)
    submit(app, code, user="bob")
    submit(app, code, sid="demo:GroupMessage:two")
    submit(app, code, mid="request")
    asyncio.run(app.ai_confirmation.confirm(event(), code))
    assert not app.path.exists()
    assert "已订阅" in submit(app, code)
    data = app.path.read_bytes()
    assert len(json.loads(data)) == 2  # 活动与商店
    submit(app, code)
    assert app.path.read_bytes() == data
    app._ensure_subscription_scheduler.assert_called_once()


def test_real_button_contract_and_concurrent_command_once(app):
    async def run():
        origin = event(mid="request", platform="telegram")
        pools = app.snapshot.gacha_pools
        pools.insert(0, replace(pools[0], id="invalid", start="bad-time"))
        result = await app.ai_confirmation.preview(origin, "subscribe", "下个卡池", "9：30")
        _, row = origin.send.await_args.args[0]
        button = row.buttons[0]
        assert row.action_timeout == confirmation.TTL and button.id == confirmation.BUTTON_ID
        code = button.action.data["code"]
        assert code not in str(result) and result["remind_time"] == "09:30"
        await app.ai_confirmation.confirm_button(event(code, user="bob"))
        bogus = event(code)
        bogus.get_button_interaction = lambda: NS(action_id="wrong", data={"code": code})
        await app.ai_confirmation.confirm_button(bogus)
        assert not app.path.exists()

        results = await asyncio.gather(
            app.ai_confirmation.confirm_button(event(code, platform="telegram")),
            app.ai_confirmation.confirm(event(code), code),
        )
        assert sum("已订阅" in result for result in results) == 1
        assert app.service.cached_snapshot.call_count == 2  # 预览和唯一获准提交

    asyncio.run(run())
    app._ensure_subscription_scheduler.assert_called_once()
    assert app.subscription_manager.get_user_subscriptions("alice", SID)[0].remind_time == "09:30"


def test_preview_send_failure_revokes_code(app):
    origin = event(mid="request")
    origin.send.side_effect = RuntimeError("transport offline")
    with pytest.raises(RuntimeError, match="transport offline"):
        asyncio.run(app.ai_confirmation.preview(origin, "subscribe", "测试活动"))
    code = origin.send.await_args.args[0][0].text.split()[-1]
    submit(app, code)
    assert not app.path.exists()


@pytest.mark.parametrize("change", ["id", "start", "end", "exchange_end", "remove", "rename"])
def test_recheck_timeline_and_shop(app, change):
    code = preview(app)
    item = app.snapshot.events[0]
    if change == "remove":
        app.snapshot.events.clear()
    elif change == "rename":
        item.name += "新"
    elif change == "id":
        item.id += "-other"
    elif change == "exchange_end":
        item.exchange_end = ""
    else:
        setattr(item, change, (datetime.now(CN_TZ) + timedelta(days=3)).isoformat())
    assert "已变化" in submit(app, code)
    assert not app.path.exists()


def test_cancel_preview_binds_all_stages_and_shop_revisions(app):
    manager = app.subscription_manager
    item = app.snapshot.events[0]
    manager.add_subscription(item, "alice", SID)
    manager.add_subscription(item, "alice", SID, stage="开始时")
    manager.add_subscription(item, "bob", SID)
    code = preview(app, "unsubscribe")
    manager.add_subscription(item, "alice", SID, stage="开始时")  # 同时间，但已被新订阅替换
    before = app.path.read_bytes()
    assert "已变化" in submit(app, code)
    assert app.path.read_bytes() == before
    code = preview(app, "unsubscribe")
    assert app.path.read_bytes() == before
    assert "已取消" in submit(app, code)
    assert not manager.get_user_subscriptions("alice", SID)
    assert len(manager.get_user_subscriptions("bob", SID)) == 2
    app._schedule_next_subscription_reminder.assert_called_once()


@pytest.mark.parametrize("key", ["enabled", "allow_subscription_mutations", "enabled_tools", "inactive", "close"])
def test_disable_or_unload_invalidates_pending(app, key):
    code = preview(app)
    if key == "close":
        app.ai_confirmation.close()
    elif key == "inactive":
        app.tools["ark_calendar_subscribe"].active = False
    else:
        app.settings[key] = [] if key == "enabled_tools" else False
    submit(app, code)
    app.settings.update(enabled=True, allow_subscription_mutations=True)
    app.settings.pop("enabled_tools", None)
    app.tools["ark_calendar_subscribe"].active = True
    submit(app, code)
    assert not app.path.exists()


@pytest.mark.parametrize("close", [True, False])
def test_expiration_and_unload_during_recheck(app, monkeypatch, close):
    monkeypatch.setattr(confirmation, "monotonic", lambda: 100.0)
    first = preview(app)
    second = preview(app)
    submit(app, first)
    assert not app.path.exists()

    def reload_or_expire():
        if close:
            app.ai_confirmation.close()
        else:
            monkeypatch.setattr(confirmation, "monotonic", lambda: 100.0 + confirmation.TTL)
        return app.snapshot, "fresh"

    app.service.cached_snapshot.side_effect = reload_or_expire
    submit(app, second)
    assert not app.path.exists()


@pytest.mark.parametrize("quality", [None, "failed", "fallback"])
def test_reject_stale_snapshot_on_preview_and_confirmation(app, quality):
    code = preview(app)
    app.service.cached_snapshot.return_value = (app.snapshot, quality) if quality else None
    assert "/方舟日历" in submit(app, code)
    origin = event()
    result = asyncio.run(app.ai_confirmation.preview(origin, "subscribe", "活动"))
    assert result["error"] == "snapshot_unavailable"
    origin.send.assert_not_awaited()
    assert not app.path.exists()


def test_disabled_invalid_and_ambiguous_previews_do_not_send(app):
    origin = event()
    ask = app.ai_confirmation.preview
    app.settings["enabled"] = False
    assert asyncio.run(ask(origin, "subscribe", "活动"))["error"] == "subscription_mutations_disabled"
    app.settings["enabled"] = True
    for user in ("", "bot"):
        assert asyncio.run(ask(event(user=user), "subscribe", "活动"))["error"] == "user_message_required"
    wakeup = event()
    wakeup.event_kind = "agent_wakeup"
    assert asyncio.run(ask(wakeup, "subscribe", "活动"))["error"] == "user_message_required"
    assert asyncio.run(ask(origin, "subscribe", "测试"))["error"] == "multiple_matches"
    assert asyncio.run(ask(origin, "subscribe", "测试活动", "9:76"))["error"] == "invalid_remind_time"
    origin.send.assert_not_awaited()
    assert not app.path.exists()


def test_legacy_button_fallback_and_read_only_migration(app, monkeypatch):
    monkeypatch.delattr(sys.modules["astrbot.api.message_components"], "Button")
    item = app.snapshot.events[0]
    expired = replace(item, id="old", end=(datetime.now(CN_TZ) - timedelta(days=1)).isoformat())
    manager = app.subscription_manager
    manager.add_subscription(expired, "alice", SID)
    data = json.loads(app.path.read_bytes())
    for record in data.values():
        record.pop("remind_at")
    app.path.write_text(json.dumps(data), encoding="utf-8")
    before = app.path.read_bytes()
    origin = event(platform="telegram")
    asyncio.run(app.ai_confirmation.preview(origin, "subscribe", item.name))
    assert "/方舟确认 " in origin.send.await_args.args[0][0].text
    assert before == app.path.read_bytes()
