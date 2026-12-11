import asyncio
import importlib
import json
import logging
import sys
from builtins import anext
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import pytest

from core.bulletin import pool_roster, schedule_text, update_schedule
from core.command_args import split_name_and_time
from core.models import CalendarSnapshot, SourceState, TimelineItem, parse_iso
from core.subscription import CN_TZ, SubscriptionManager, OperatorWatchManager
from sources.gacha import GachaSource


SID = "test:GroupMessage:1"
LOG = logging.getLogger(__name__)


@pytest.fixture
def sample():
    now = datetime.now(CN_TZ).replace(microsecond=0)
    start, end = now + timedelta(days=1), now + timedelta(days=5)
    pool = TimelineItem(
        "pool",
        "测试寻访",
        "gacha",
        "标准寻访",
        start.isoformat(),
        end.isoformat(),
        six_star_up=["甲"],
        five_star_up=["乙"],
        four_star_up=["丙"],
        weighted_up=["丁"],
        selectable=["戊"],
    )
    event = TimelineItem(
        "event",
        "测试活动",
        "event",
        "活动",
        start.isoformat(),
        end.isoformat(),
        exchange_end=(end + timedelta(days=1)).strftime("%Y-%m-%d %H:%M"),
    )
    return CalendarSnapshot(
        now.isoformat(),
        now.date().isoformat(),
        now.isoformat(),
        (now + timedelta(days=10)).isoformat(),
        events=[event],
        gacha_pools=[pool],
    )


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    """Load the plugin with an isolated AstrBot host, data directory and transport.

    Args:
        tmp_path: Local plugin data directory.
        monkeypatch: Module replacements for unavailable AstrBot APIs.

    Yields:
        Plugin instance with a recording transport.
    """

    class Star:
        def __init__(self, context):
            self.context = context

    def decorator(*args, **kwargs):
        return lambda function: function

    package = ModuleType("_calendar_test")
    package.__path__ = [str(Path(__file__).resolve().parents[1])]
    monkeypatch.setitem(sys.modules, package.__name__, package)
    stubs = {
        "api": {"AstrBotConfig": dict, "logger": LOG},
        "api.message_components": {
            "Plain": NS,
            "Image": NS(
                fromFileSystem=lambda path: path, fromBytes=lambda payload: payload
            ),
        },
        "api.web": {"json_response": dict, "error_response": dict, "request": NS()},
        "api.event": {
            "AstrMessageEvent": object,
            "MessageChain": list,
            "filter": NS(
                command=decorator, permission_type=decorator, PermissionType=NS(ADMIN=1)
            ),
        },
        "api.star": {"Context": object, "Star": Star},
        "api.platform": {"MessageType": NS(GROUP_MESSAGE=NS(value="GroupMessage"))},
        "core.utils.astrbot_path": {"get_astrbot_plugin_data_path": lambda: tmp_path},
        "core.agent.tool": {"FunctionTool": object, "ToolSet": object},
    }
    for key, attrs in stubs.items():
        parts = ("astrbot." + key).split(".")
        for i in range(len(parts)):
            name = ".".join(parts[: i + 1])
            if name not in sys.modules or not getattr(
                sys.modules[name], "_test_host", False
            ):
                stub = ModuleType(name)
                stub.__path__ = []
                stub._test_host = True
                monkeypatch.setitem(sys.modules, name, stub)
                if i:
                    setattr(sys.modules[name.rsplit(".", 1)[0]], parts[i], stub)
        vars(sys.modules[name]).update(attrs)

    main = importlib.import_module("_calendar_test.main")
    main.send_proactive = AsyncMock(return_value=True)
    main.mention_parts = lambda *a: ([], "")
    main.BilibiliDynamicManager.initialize_state = AsyncMock()
    config = {
        "scheduled_report": {"weekly_enabled": True, "target_sid_list": [SID]},
        "cache_and_render": {
            "daily_precache_enabled": False,
            "reload_precache_enabled": False,
        },
    }
    obj = main.ArkCalendarPlugin(NS(register_web_api=Mock()), config)
    obj.service.snapshot = AsyncMock()
    obj.service.initialize = AsyncMock()
    obj.notification_manager = NS(
        notify=AsyncMock(),
        notify_refresh_status=AsyncMock(),
        observe_health=AsyncMock(),
    )
    obj.messages = NS(text=lambda key, **kw: kw.get("end_time", ""))
    obj.send = main.send_proactive
    yield obj
    for key in list(sys.modules):
        if key.startswith("_calendar_test."):
            del sys.modules[key]


def test_start_stop_and_independent_weekly_schedule(plugin):
    async def smoke_test():
        await plugin.initialize()
        try:
            ids = {job.id for job in plugin.scheduler.get_jobs()}
            assert ids == {
                "ark_calendar_weekly",
                "ark_calendar_watches",
                "ark_calendar_retries",
            }
            assert plugin.context.register_web_api.call_count == 2
            assert plugin.service.on_snapshot == plugin._queue_watch_check
        finally:
            await plugin.terminate()

    asyncio.run(smoke_test())
    assert plugin.service.on_snapshot is None


def test_plain_and_weighted_up_names_and_choices_are_distinct(sample, tmp_path):
    details = {
        "upCharInfo": {
            "perCharList": [
                {"rarityRank": 5 - i, "charIdList": [str(i)]} for i in range(3)
            ]
        },
        "weightUpCharInfoList": [{"charIdList": ["3"]}],
    }
    raw = {"gachaPoolDetail": {"detailInfo": details}}
    characters = {str(i): {"name": name} for i, name in enumerate("甲乙丙丁")}
    assert GachaSource._up_names(raw, characters) == (["甲"], ["乙"], ["丙"], ["丁"])
    assert GachaSource._up_char_ids({"gachaPoolClient": [raw]}) == set(characters)
    pool = sample.gacha_pools[0]
    manager = OperatorWatchManager(tmp_path, LOG)
    for name in "乙丙戊":
        manager.add(name, "1", SID)
    assert {hit["operator"] for hit, _ in manager.pending_hits([pool])} == {"乙", "丙"}
    assert "自选范围　戊" in pool_roster(pool)


def test_durable_state_survives_transient_failure_and_corruption(sample, tmp_path):
    manager = SubscriptionManager(tmp_path, LOG)
    item = sample.events[0]
    manager.add_subscription(item, "1", SID)
    path = manager.cache.path("subscriptions.json")
    original = path.read_bytes()
    with (
        patch.object(Path, "read_text", side_effect=OSError("Transient read failure")),
        pytest.raises(OSError),
    ):
        manager.add_subscription(item, "2", SID)
    assert path.read_bytes() == original
    manager.add_subscription(item, "2", SID)
    assert json.loads(path.with_suffix(".json.bak").read_bytes()) == json.loads(
        original
    )
    for invalid in ("{", "[]", '{"key":null}'):
        path.write_text(invalid, "utf-8")
        with pytest.raises(ValueError):
            manager.remove_subscription("event", "1", SID)
        assert path.read_text("utf-8") == invalid
    path.unlink()
    with pytest.raises(ValueError):
        manager.add_subscription(item, "2", SID)


def test_staged_reminders_and_late_delivery_confirmation(sample, tmp_path):
    manager = SubscriptionManager(tmp_path, LOG)
    item = sample.events[0]
    original = manager.add_subscription(item, "1", SID, "09:00")
    for stage in ("开始时", "结束前3天", "结束前2小时", "商店关闭前"):
        assert split_name_and_time(f"测试 活动 {stage}") == ("测试 活动", stage, False)
        manager.add_subscription(item, "1", SID, stage=stage)
    assert len(manager.get_user_subscriptions("1", SID)) == 5
    assert manager.get_next_reminder_at() == parse_iso(item.start)
    new = manager.add_subscription(item, "1", SID, "20:00")
    manager.mark_notified_many([original])
    manager.defer_reminders([original], parse_iso(item.end) - timedelta(hours=1))
    assert new in manager.get_user_subscriptions("1", SID)
    assert manager.remove_subscription(item.id, "1", SID, "开始时")
    assert manager.get_next_reminder_at() == parse_iso(item.end) - timedelta(days=3)
    assert manager.remove_subscription(item.id, "1", SID)
    assert not manager.get_user_subscriptions("1", SID)


def test_notifications_use_individual_record_deadlines(sample, plugin):
    item = sample.gacha_pools[0]
    end = parse_iso(item.end)
    manager = plugin.subscription_manager
    for index in (1, 2):
        manager.add_subscription(
            replace(item, end=(end + timedelta(hours=index)).isoformat()),
            str(index),
            SID,
        )
    due = manager.get_due_reminders(end)
    assert len(due) == 2
    manager.get_due_reminders = lambda: due
    asyncio.run(plugin._scheduled_subscription_reminder())
    texts = {call.args[2][0].text for call in plugin.send.await_args_list}
    assert texts == {parse_iso(sub.end_time).strftime("%H:%M") for sub in due}


def test_pool_changes_announcements_and_deadlines(sample):
    now = parse_iso(sample.generated_at)
    state = {}
    link = "https://t.bilibili.com/12345"
    assert not update_schedule(state, sample, [{"link": link, "text": "测试活动预告"}])
    weekly = schedule_text(sample, state, True, now)
    assert "测试寻访 开启" in weekly and "活动商店" in weekly and link in weekly
    sample.events.clear()
    assert "活动商店" in schedule_text(sample, state, False, now + timedelta(days=4))
    pool = sample.gacha_pools[0]
    pool.five_star_up = ["己"]
    pool.image = "banner"
    sample.generated_at = (now + timedelta(minutes=2)).isoformat()
    changes = update_schedule(state, sample, [])
    assert (
        len(changes) == 1
        and "UP 名单" in changes[0]["text"]
        and "公告图" in changes[0]["text"]
    )
    assert not update_schedule(state, sample, [])
    sample.generated_at = (now + timedelta(minutes=3)).isoformat()
    pool.image = ""
    assert not update_schedule(state, sample, [])


def test_shop_and_pool_watches_without_daily_precache(sample, plugin):
    plugin.shop_watch_manager.add("甲", "1", SID)
    asyncio.run(plugin._scheduled_watch_check())
    plugin.service.snapshot.assert_awaited_once_with(force=True)
    sample.source_states = [SourceState("PRTS / 首页")]
    sample.today_info.voucher_exchange = [{"name": "甲"}]
    plugin.subscription_manager.add_subscription(sample.gacha_pools[0], "1", SID)
    for i in range(3):
        sample.generated_at = (
            parse_iso(sample.generated_at) + timedelta(hours=1)
        ).isoformat()
        if i == 1:
            sample.gacha_pools[0].five_star_up = ["己"]
        plugin._pending_watch_snapshot = sample
        asyncio.run(plugin._drain_watch_checks())
    plugin.notification_manager.notify.assert_not_called()
    assert plugin.send.await_count == 2
    assert "凭证兑换" in plugin.send.await_args_list[0].args[2][0].text
    assert "卡池变更" in plugin.send.await_args_list[1].args[2][0].text


def test_report_retry_only_failed_enabled_targets(plugin):
    other = "test:GroupMessage:2"
    plugin._bulletin = AsyncMock(return_value="weekly")
    plugin.send.side_effect = [True, False, True]
    assert asyncio.run(plugin._dispatch_reports("weekly", [other, SID], "weekly")) == (
        1,
        [SID],
    )
    state = plugin.service.cache.load_state("report_delivery.json")
    (key,) = state["pending"]
    assert asyncio.run(plugin.retry_delivery(key))
    assert not asyncio.run(plugin.retry_delivery(key))
    assert [call.args[1] for call in plugin.send.await_args_list] == [other, SID, SID]
    state = plugin.service.cache.load_state("report_delivery.json")
    assert not state["pending"] and state["history"][-1]["attempts"] == 2


def test_late_watch_receipt_does_not_mark_readded_watch(plugin):
    manager = plugin.shop_watch_manager
    old = manager.add("甲", "1", SID)
    manager.remove("甲", "1", SID)
    current = manager.add("甲", "1", SID)
    manager.mark_notified(old, "listed")
    assert next(iter(manager._load().values()))["notified_pools"] == []
    manager.mark_notified(current, "listed")
    assert next(iter(manager._load().values()))["notified_pools"] == ["listed"]


def test_daily_fallback_uses_actual_manifest_and_skips_removed_target(plugin, sample):
    from core.image_cache_manager import CalendarImageManager

    plugin.service.snapshot_with_outcome = AsyncMock(
        return_value=(sample, NS(quality="fresh"))
    )
    plugin.image_manager = CalendarImageManager(None, None, plugin.service, {}, LOG)
    plugin.image_manager._display_config = lambda: {}
    plugin.image_manager.get_calendar_image = AsyncMock(
        return_value=(
            Path("calendar.png"),
            "fallback",
            {"snapshot_generated_at": "2026-03-15T14:30:00+08:00"},
        )
    )
    plugin.send.return_value = False
    asyncio.run(plugin._scheduled_report())
    assert "2026-03-15T14:30:00+08:00" in plugin.send.await_args.args[2][0].text
    (key,) = plugin.service.cache.load_state("report_delivery.json")["pending"]
    plugin._value = lambda group, key, default: {
        "enabled": True,
        "target_sid_list": [],
    }.get(key, default)
    assert not asyncio.run(plugin.retry_delivery(key))
    assert not plugin.service.cache.load_state("report_delivery.json")["pending"]
    plugin.send.assert_awaited_once()


def test_command_subscription_and_cancellation_preserve_other_stages(plugin, sample):
    event = NS(
        message_obj=NS(sender=NS(user_id="1")), unified_msg_origin=SID, plain_result=str
    )
    plugin.service.snapshot.return_value = sample
    plugin._ensure_subscription_scheduler = Mock()
    for stage in ("开始时", "结束前2小时", "商店关闭前"):
        event.message_str = "/方舟订阅 测试活动 " + stage
        assert stage in asyncio.run(anext(plugin.subscribe_command(event)))
    event.message_str = "/方舟取消订阅 测试活动 商店关闭前"
    assert "商店关闭前" in asyncio.run(anext(plugin.unsubscribe_command(event)))
    assert {
        sub.stage
        for sub in plugin.subscription_manager.get_user_subscriptions("1", SID)
    } == {"开始时", "结束前2小时"}
    event.message_str = "/方舟取消订阅 测试活动"
    asyncio.run(anext(plugin.unsubscribe_command(event)))
    assert not plugin.subscription_manager.get_user_subscriptions("1", SID)


def test_profile_keeps_future_up_out_of_current_pools(plugin, sample):
    from core.models import Operator

    plugin.service.find_operator = AsyncMock(return_value=(Operator("乙"), []))
    plugin.service.recurrence_report = AsyncMock(return_value={"rows": []})
    plugin.service.snapshot.return_value = sample
    event = NS(message_str="/方舟干员 乙", plain_result=str)
    text = asyncio.run(anext(plugin.operator_command(event)))
    assert "即将 UP 卡池" in text and "当前 UP 卡池" not in text
    sample.gacha_pools[0].start = sample.generated_at
    text = asyncio.run(anext(plugin.operator_command(event)))
    assert "当前 UP 卡池" in text and "即将 UP 卡池" not in text


def test_malformed_birthday_and_bilibili_history_pause_writes(plugin):
    from sources.bilibili_dynamic import BilibiliDynamicSource

    cache = plugin.service.cache
    cache.save("birthday_greeting_state.json", {"sent": ["unexpected"]})
    with pytest.raises(ValueError):
        plugin._record_birthday_greeting_targets([SID], "2026-12-12")
    assert cache.load("birthday_greeting_state.json") == {"sent": ["unexpected"]}
    cache.save("bilibili_dynamic_state.json", {"dynamics": []})
    source = BilibiliDynamicSource(None, cache, None)
    with pytest.raises(ValueError):
        source.load_state()
    assert cache.load("bilibili_dynamic_state.json") == {"dynamics": []}


def test_retry_queue_survives_restart_and_expires_old_reports(plugin):
    plugin._bulletin = AsyncMock(return_value="weekly")
    now = datetime.now(CN_TZ)
    row = {
        "time": now.isoformat(),
        "kind": "weekly",
        "sid": SID,
        "attempts": 1,
        "retry_at": (now - timedelta(minutes=1)).isoformat(),
    }
    older = {
        **row,
        "time": (now - timedelta(days=1)).isoformat(),
        "retry_at": "",
        "sid": "test:GroupMessage:2",
    }
    cache = plugin.service.cache
    cache.save_state(
        "report_delivery.json", {"pending": {"failed": row, "expired": older}}
    )
    asyncio.run(plugin._retry_reports())
    assert not cache.load_state("report_delivery.json")["pending"]
    assert plugin.send.await_count == 1
    assert plugin.send.await_args.args[1] == SID


def test_in_memory_images_can_be_sent_without_disk_cache(plugin):
    payload = b"\x89PNG\r\n\x1a\n" + b"0" * 16
    assert plugin._rendered_result(NS(chain_result=list), payload) == [payload]
    asyncio.run(plugin._dispatch_reports("daily", [SID], "daily", payload))
    assert plugin.send.await_args.args[2][-1] == payload
