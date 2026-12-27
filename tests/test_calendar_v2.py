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
            assert plugin.context.register_web_api.call_count == 4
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


@pytest.mark.parametrize(("handler", "expected"), [
    ("roster_command", "自选范围　戊"),
    ("deadline_command", "方舟临期 · 未来 72 小时"),
    ("weekly_command", "测试寻访 开启"),
    ("changes_command", "测试寻访 · 名单更新"),
    ("official_posts_command", "https://t.bilibili.com/12345"),
])
def test_bulletin_commands_with_astrbot_filter(plugin, sample, handler, expected):
    # 走命令入口而非仅测格式化函数；AstrBot 的 filter 是装饰器命名空间，不可调用。
    plugin.service.snapshot_with_outcome = AsyncMock(return_value=(sample, NS(quality="fresh")))
    plugin.service.cache.save_state("calendar_changes.json", {
        "changes": [{"time": sample.generated_at, "text": "测试寻访 · 名单更新"}],
    })
    plugin.service.cache.save("official_posts.json", [
        {"link": "https://t.bilibili.com/12345", "text": "测试寻访预告"},
    ])
    event = NS(message_str="/方舟卡池名单" if handler == "roster_command" else "", plain_result=str)
    text = asyncio.run(anext(getattr(plugin, handler)(event)))
    assert expected in text and not text.startswith("\n")
    plugin.send.assert_not_awaited()


@pytest.mark.parametrize(("kind", "quality", "image_state"), [
    ("daily", "fresh", "cache"),
    ("daily", "degraded", "fallback"),
    ("weekly", "degraded", None),
])
def test_retry_prepares_caption_without_delivery(plugin, sample, kind, quality, image_state):
    plugin.config["scheduled_report"]["enabled"] = True
    plugin.messages.text = lambda key, **kwargs: key
    plugin.service.snapshot_with_outcome = AsyncMock(return_value=(sample, NS(quality=quality)))
    plugin.image_manager.get_calendar_image = AsyncMock(
        return_value=(b"image", image_state, {"snapshot_generated_at": "earlier"})
    )
    row = {"time": sample.generated_at, "kind": kind, "sid": SID, "attempts": 1}
    plugin.service.cache.save_state("report_delivery.json", {"pending": {"retry": row}})
    plugin._dispatch_reports = AsyncMock(return_value=(0, [SID]))
    assert not asyncio.run(plugin.retry_delivery("retry"))
    plugin._dispatch_reports.assert_awaited_once()
    call = plugin._dispatch_reports.await_args
    assert call.args[:2] == (kind, [SID]) and call.kwargs["retry_id"] == "retry"
    assert call.kwargs["state"]["pending"] == {"retry": row}
    caption, image = call.args[2:]
    if kind == "weekly":
        assert caption.startswith("data_degraded_notice\n方舟周报")
        assert image is None
        plugin.image_manager.get_calendar_image.assert_not_awaited()
    else:
        assert image == b"image"
        expected = "scheduled_report_caption"
        if image_state == "fallback":
            expected += "\ndata_degraded_notice\ncached_fallback_notice\n缓存数据时间：earlier"
        assert caption == expected
    plugin.send.assert_not_awaited()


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


def _due_reports(plugin, kinds=("daily",) * 10):
    # 固定在中午：避免晚间运行测试时退避跨过午夜。
    now = datetime.now(CN_TZ).replace(hour=12, minute=0, second=0, microsecond=0)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    sys.modules[plugin.__module__].datetime = Clock
    rows = {
        f"id-{i}": {
            "id": f"id-{i}", "time": now.isoformat(), "kind": kind,
            "sid": f"test:GroupMessage:{i}", "attempts": 1,
            "retry_at": now.isoformat(), "success": False,
        }
        for i, kind in enumerate(kinds)
    }
    targets = [row["sid"] for row in rows.values()]
    plugin.config["scheduled_report"].update(enabled=True, target_sid_list=targets)
    plugin.service.cache.save_state("report_delivery.json", {"pending": rows})
    return targets


def test_ten_daily_retries_prepare_once_and_checkpoint_each_result(plugin, sample):
    targets = _due_reports(plugin)
    plugin.service.snapshot_with_outcome = AsyncMock(return_value=(sample, NS(quality="fresh")))
    plugin.image_manager.get_calendar_image = AsyncMock(return_value=(b"image", "rendered", None))
    plugin.send.side_effect = [i != 4 for i in range(10)]
    cache = plugin.service.cache
    with patch.object(cache, "load_state", wraps=cache.load_state) as reads:
        asyncio.run(plugin._retry_reports())
    assert [c.args[1] for c in plugin.send.await_args_list] == targets
    state = cache.load_state("report_delivery.json")
    assert len(state["history"]) == 10 and list(state["pending"]) == ["id-4"]
    assert state["pending"]["id-4"]["attempts"] == 2
    assert len(cache.load_state("report_delivery.json.bak")["history"]) == 9
    plugin.service.snapshot_with_outcome.assert_awaited_once()
    plugin.image_manager.get_calendar_image.assert_awaited_once()
    # 一次读取队列，另有每次持久化前为 .bak 读取上一代的必要 I/O。
    assert reads.call_count == 11
    asyncio.run(plugin._retry_reports())
    assert plugin.send.await_count == 10


def test_retry_batch_separates_kinds_and_keeps_individual_backoff(plugin):
    targets = _due_reports(plugin, ("daily", "weekly", "daily", "weekly"))
    cache = plugin.service.cache
    state = cache.load_state("report_delivery.json")
    state["pending"]["id-2"]["attempts"] = 2
    cache.save_state("report_delivery.json", state)
    plugin.service.snapshot_with_outcome = AsyncMock(side_effect=TimeoutError("offline"))
    plugin._bulletin = AsyncMock(return_value="weekly")
    asyncio.run(plugin._retry_reports())
    plugin.service.snapshot_with_outcome.assert_awaited_once()
    plugin._bulletin.assert_awaited_once()
    assert [c.args[1] for c in plugin.send.await_args_list] == targets[1::2]
    state = cache.load_state("report_delivery.json")
    pending = state["pending"]
    assert set(pending) == {"id-0", "id-2"} and len(state["history"]) == 4
    assert pending["id-0"]["error"] == "TimeoutError"
    assert pending["id-0"]["attempts"] == 2 and pending["id-0"]["retry_at"]
    assert pending["id-2"]["attempts"] == 3 and not pending["id-2"]["retry_at"]


def test_auto_retry_serializes_with_manual_and_rechecks_target_after_render(plugin, sample):
    targets = _due_reports(plugin, ("daily", "daily"))
    plugin.service.snapshot_with_outcome = AsyncMock(return_value=(sample, NS(quality="fresh")))

    async def exercise():
        ready, release = asyncio.Event(), asyncio.Event()

        async def render(*args):
            ready.set()
            await release.wait()
            return b"image", "rendered", None

        plugin.image_manager.get_calendar_image = render
        run = asyncio.create_task(plugin._retry_reports())
        await asyncio.wait_for(ready.wait(), 1)
        manual = asyncio.create_task(plugin.retry_delivery("id-1"))
        plugin.config["scheduled_report"]["target_sid_list"] = targets[1:]
        release.set()
        await run
        assert not await manual

    asyncio.run(exercise())
    plugin.send.assert_awaited_once()
    assert plugin.send.await_args.args[1] == targets[1]
    assert plugin.service.cache.load_state("report_delivery.json")["pending"] == {}


def test_subscription_read_only_skips_migration_and_expiry_writes(tmp_path):
    manager = SubscriptionManager(tmp_path, LOG)
    now = datetime.now(CN_TZ)
    row = dict(item_id="a", item_name="活动", item_type="event", user_id="1",
               session_id=SID, end_time=(now + timedelta(days=2)).isoformat(), remind_time="12:00")
    manager.cache.save_state("subscriptions.json", {
        "old": row, "expired": dict(row, end_time=(now - timedelta(hours=1)).isoformat()),
        "bare": dict(row, session_id="1"),
    })
    path = manager.cache.path("subscriptions.json")
    initial = path.read_bytes()
    (record,) = manager.get_user_subscriptions("1", SID, read_only=True)
    assert record.remind_at and path.read_bytes() == initial
    assert not manager.cache.path("subscriptions.json.bak").exists()
    # 常规调度即使补齐旧时刻并清理过期项，裸会话也不投递、不丢失。
    assert manager.cleanup_expired(now) == 1
    saved = manager.cache.load_state("subscriptions.json")
    assert saved["bare"] == json.loads(initial)["bare"]
    assert saved["old"]["remind_at"] == record.remind_at
    assert list(SubscriptionManager(tmp_path, LOG)._load_all_subscriptions()) == ["old"]


def test_in_memory_images_can_be_sent_without_disk_cache(plugin):
    payload = b"\x89PNG\r\n\x1a\n" + b"0" * 16
    assert plugin._rendered_result(NS(chain_result=list), payload) == [payload]
    asyncio.run(plugin._dispatch_reports("daily", [SID], "daily", payload))
    assert plugin.send.await_args.args[2][-1] == payload


def test_watch_index_expands_each_unfinished_pool_once(tmp_path, sample, monkeypatch):
    manager = OperatorWatchManager(tmp_path, LOG)
    watches = {
        i: {"user_id": i, "operator": str(i % 20), "notified_pools": []}
        for i in range(100)
    }
    manager._load = Mock(return_value=watches)
    pool = sample.gacha_pools[0]
    pools = [
        replace(pool, id=str(i), six_star_up=[str(i)], weighted_up=[str(i)], selectable=["19"])
        for i in range(12)
    ]
    pools.extend([replace(pool, end=sample.generated_at), replace(pool, end="bad")])
    read_names = Mock(wraps=TimelineItem.up_names.fget)
    monkeypatch.setattr(TimelineItem, "up_names", property(read_names))
    now = parse_iso(sample.generated_at)
    hits = manager.pending_hits(pools, now)
    assert [(watch["user_id"], item.id) for watch, item in hits] == [
        (i, str(i % 20)) for i in range(100) if i % 20 < 12
    ]
    assert read_names.call_count == 12
    watches[0]["notified_pools"] = ["0"]
    pools.insert(0, replace(pools[0], id="other"))
    assert [p.id for w, p in manager.pending_hits(pools, now) if w["user_id"] == 0] == ["other"]
    assert [p.id for w, p in manager.pending_hits(pools, now) if w["user_id"] == 20] == ["other", "0"]


def test_common_reminder_dates_are_parsed_once_without_caching_delivery_state(tmp_path):
    manager = SubscriptionManager(tmp_path, LOG)
    at = datetime(2026, 12, 31, 12, tzinfo=CN_TZ)
    end = at + timedelta(days=1)
    records = {
        str(i): dict(item_id=str(i), item_name="活动", item_type="event", user_id=str(i),
                     session_id=SID, end_time=end.isoformat(), remind_at=at.isoformat())
        for i in range(100)
    }
    manager.cache.save_state("subscriptions.json", records)
    parse_iso.cache_clear()
    assert manager.get_next_reminder_at(at) == at
    assert parse_iso.cache_info().misses == 2
    assert len(manager.get_due_reminders(at)) == 100

    retry = end - timedelta(seconds=1)
    records["0"]["retry_at"] = retry.isoformat()
    records["1"]["retry_at"] = end.isoformat()
    records["2"]["notified"] = True
    manager.cache.save_state("subscriptions.json", {k: records[k] for k in ("0", "1", "2")})
    assert manager.get_next_reminder_at(at) == retry
    assert not manager.get_due_reminders(at)
    assert [s.item_id for s in manager.get_due_reminders(retry)] == ["0"]
    assert not manager.get_due_reminders(end)
    assert manager.get_next_reminder_at(end) is None
    assert not manager.cache.load_state("subscriptions.json")
    manager.cache.save_state("subscriptions.json", {"0": {**records["0"], "retry_at": "bad"}})
    with pytest.raises(ValueError, match="Invalid subscription record"):
        manager.get_due_reminders(at)


def test_snapshot_reuses_details_and_images_without_merging_events(plugin):
    service = plugin.service
    start = datetime(2026, 12, 31, 12, tzinfo=CN_TZ)
    service._now = lambda: start
    birthdays = [
        {"name": str(i), "birthday": {"month": 1, "day": min(i + 1, 10)}} for i in range(100)
    ]
    birthdays[99]["birthday"] = {"month": 12, "day": 31}
    events = [
        dict(id=i, name=name, start=start.isoformat(), end=(start + timedelta(days=days)).isoformat())
        for i, (name, days) in enumerate([("甲", 1), ("乙", 45), ("甲", 46), ("甲", 3)])
    ]
    events.append({**events[0], "end": None})
    service.anything = NS(birthdays=AsyncMock(return_value=birthdays), events=AsyncMock(return_value=events))
    home = {
        "recent": [{"name": "A", "avatar": "direct"}, *({"name": x} for x in "BCDE")],
        "resource_schedule": [{"name": n, "open": True} for n in ("作战记录", "技巧概要", "龙门币", "采购凭证")],
        "chip_schedule": [{"name": n, "open": True} for n in ("术师&狙击", "先锋&辅助", "医疗&重装", "近卫&特种")],
    }
    service.prts = NS(
        home=AsyncMock(return_value=home),
        operator_index=AsyncMock(return_value={str(i): {"rarity": 6} for i in range(100)}),
        resolve_avatar_urls=AsyncMock(side_effect=lambda names: {n: "avatar-" + n for n in names}),
        event_detail=AsyncMock(return_value={"image_url": "shared", "type": "登录活动"}),
        gacha_overview=AsyncMock(return_value=[{"name": "池", "start": "2026-12-31 00:00", "end": "2027-01-01 00:00"}]),
    )
    service.assets = NS(data_uri=AsyncMock(side_effect=lambda url, **kwargs: url))
    service.gacha = NS(pools=AsyncMock(return_value=[]), last_source_states=[])
    current, outcome = asyncio.run(service.snapshot_with_outcome())
    assert outcome.quality == "fresh"
    assert [e.id for e in current.events] == ["0", "1", "3"]
    assert [e.id for e in current.long_term_events] == ["2"]
    assert all(e.image == "shared" for e in current.events + current.long_term_events)
    assert service.prts.event_detail.await_count == 2
    assert sum(c.args[0] == "shared" for c in service.assets.data_uri.await_args_list) == 1
    service.prts.resolve_avatar_urls.assert_awaited_once_with(["99", "B", "C", "D"])
    assert [op.avatar for op in current.recent_operators] == ["direct", "avatar-B", "avatar-C", "avatar-D"]
    assert current.today_birthdays[0].rarity == 6
    assert [g.day for g in current.upcoming_birthdays] == list(range(1, 10))
    assert asyncio.run(service.snapshot_with_outcome())[0] is current
    historical = asyncio.run(service.historical_snapshot(start.date()))
    assert historical.upcoming_birthdays == current.upcoming_birthdays
    assert historical.today_birthdays == current.today_birthdays
    assert historical.events == current.events
    assert service.prts.event_detail.await_count == 2  # 历史请求复用磁盘详情缓存


def test_gacha_disk_fallback_filters_invalid_and_expired_rows_at_24_hours(plugin):
    service = plugin.service
    now = datetime(2026, 12, 31, 12, tzinfo=CN_TZ)
    end = now + timedelta(days=1)
    service._now = lambda: now - timedelta(hours=24)
    rows = [
        {"id": "left", "start": now - timedelta(days=1), "end": now},
        {"id": "right", "start": end, "end": end + timedelta(days=1)},
        {"id": "outside", "start": end + timedelta(seconds=1), "end": end + timedelta(days=1)},
    ]
    source = NS(pools=AsyncMock(return_value=rows), last_source_states=[{"name": "source", "ok": True}])
    service.gacha = source
    _, states = asyncio.run(service._load_gacha_pools(now, end, []))
    assert states[0].status == "fresh" and not states[0].used_cache
    stored = service.cache.load("gacha_pools.json")
    stored["data"].insert(0, {"start": None})
    service.cache.save("gacha_pools.json", stored)
    source.pools.side_effect = RuntimeError("offline")
    source.last_source_states = [{"name": "source", "ok": False, "event_key": "error"}]
    service._now = lambda: now
    pools, states = asyncio.run(service._load_gacha_pools(now, end, []))
    assert pools == rows[:2]
    assert states[0].status == "fallback" and states[0].used_cache
    assert states[0].event_key == "error" and states[0].updated_at == stored["fetched_at"]
    service._now = lambda: now + timedelta(seconds=1)
    with pytest.raises(RuntimeError, match="offline"):
        asyncio.run(service._load_gacha_pools(now, end, []))


def test_pool_portraits_use_resolved_roster_once_and_preserve_order(plugin, sample):
    service = plugin.service
    service.last_snapshot = sample
    pool = sample.gacha_pools[0]
    service.gacha = NS(label=GachaSource.label)
    service.prts = NS(resolve_avatar_urls=AsyncMock(return_value={"甲": "a", "乙": "b"}))
    service._gacha_image = AsyncMock(return_value="")
    service.assets = NS(data_uri=AsyncMock(side_effect=lambda url, **kwargs: url.upper()))
    row = {"id": pool.id, "start": parse_iso(pool.start), "end": parse_iso(pool.end)}
    previous, other, fresh = asyncio.run(service._build_gacha_items([
        row, {**row, "id": "other", "six": ["乙", "甲", "丙"]}, {**row, "has_up_data": True},
    ]))
    assert previous.images == ["A"] and previous.selectable == pool.selectable
    assert other.images == ["B", "A"]
    assert not fresh.images and not fresh.up_names and not fresh.selectable
    service.prts.resolve_avatar_urls.assert_awaited_once_with(["甲", "乙"])
    assert service.assets.data_uri.await_count == 2
