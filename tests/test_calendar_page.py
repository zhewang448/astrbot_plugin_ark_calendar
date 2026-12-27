import asyncio
import base64
import importlib
import json
import logging
import sys
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from core.image_cache_manager import CalendarImageManager
from core.models import CalendarSnapshot, RefreshOutcome, SourceState, TimelineItem
from core.render_cache import CalendarImageCache
from core.subscription import SubscriptionManager, OperatorWatchManager


@pytest.fixture
def page(tmp_path, monkeypatch):
    """Load the dashboard against a fake HTTP request and real on-disk plugin state.

    Args:
        tmp_path: Isolated data directory.
        monkeypatch: Temporary AstrBot web module.

    Yields:
        Calendar page with a recording web API context.
    """
    web = ModuleType("astrbot.api.web")
    web.request = NS(username="admin", json=AsyncMock(return_value={}))
    web.json_response = lambda data: data
    web.error_response = lambda message, status_code: {
        "status": status_code,
        "error": message,
    }
    monkeypatch.setitem(sys.modules, web.__name__, web)
    module = importlib.import_module("core.calendar_page")

    class Config(dict):
        save_config = Mock()

    config = Config(
        basic={
            "calendar_theme": "rhodes",
            "report_sections": ["events", "pools"],
            "timeline_days": 20,
        }
    )
    start, end = "2026-12-12T14:00:00+08:00", "2026-12-15T15:00:00+08:00"
    event = TimelineItem(
        "a",
        "测试寻访",
        "gacha",
        "寻访",
        start,
        end,
        six_star_up=["甲"],
        five_star_up=["乙"],
        selectable=["丙"],
    )
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root.parent))
    service_cls = importlib.import_module(f"{root.name}.core.service").CalendarService
    service = service_cls(root, tmp_path, config, logging.getLogger(__name__))
    service._now = lambda: datetime.fromisoformat(start)
    snapshot = CalendarSnapshot(
        start,
        start[:10],
        start,
        end,
        gacha_pools=[event],
        schema_version=service.SNAPSHOT_SCHEMA_VERSION,
        data_config_hash=service._data_config_hash(),
    )
    outcome = RefreshOutcome(
        quality="fallback",
        finished_at=start,
        used_cache=True,
        source_states=[
            SourceState(
                "卡池源", ok=False, message="Failed https://a.example/path?q=private"
            )
        ],
    )
    service.last_snapshot = service.last_known_good_snapshot = snapshot
    service.last_refresh_outcome = outcome
    service._build_snapshot = AsyncMock(return_value=snapshot)
    service.snapshot_with_outcome = AsyncMock(wraps=service.snapshot_with_outcome)
    service.on_snapshot = Mock()
    plugin = NS(
        data_dir=tmp_path,
        context=NS(register_web_api=Mock(), send_message=AsyncMock()),
        config=config,
        service=service,
        _value=service.value,
        render_cache=CalendarImageCache(tmp_path / "render"),
        subscription_manager=SubscriptionManager(tmp_path, service.logger),
        operator_watch_manager=OperatorWatchManager(tmp_path, service.logger),
        shop_watch_manager=OperatorWatchManager(tmp_path, service.logger),
        image_manager=NS(_display_config=lambda: {}, get_calendar_image=AsyncMock()),
        retry_delivery=AsyncMock(return_value=True),
    )
    plugin.shop_watch_manager.FILE_NAME = "shop_watches.json"
    dashboard = module.CalendarPage(plugin)
    dashboard.request = web.request
    yield dashboard
    sys.modules.pop("core.calendar_page", None)


def test_routes_and_unauthenticated_access(page):
    registrations = page.plugin.context.register_web_api.call_args_list
    assert [(call.args[0], call.args[2]) for call in registrations] == [
        ("/astrbot_plugin_ark_calendar/page/overview", ["GET"]),
        ("/astrbot_plugin_ark_calendar/page/action", ["POST"]),
        ("/astrbot_plugin_ark_calendar/page/appearance", ["GET"]),
        ("/astrbot_plugin_ark_calendar/page/appearance", ["POST"]),
    ]
    page.request.username = None
    assert asyncio.run(page.overview())["status"] == 403
    assert asyncio.run(page.action())["status"] == 403
    page.request.json.assert_not_called()
    page.plugin.service.snapshot_with_outcome.assert_not_called()


def test_ics_folding_stable_id_escape_and_deduplication(page):
    page.request.json.return_value = {"action": "ics"}
    snapshot = page.plugin.service.last_snapshot
    item = snapshot.gacha_pools[0]
    item.name = "测试寻访" * 23 + ",;\n活动"
    snapshot.events = [item, replace(item, id="bad", end=item.start)]
    result = asyncio.run(page.action())
    assert result["quality"] == "fallback"
    assert result["time"] == snapshot.generated_at
    content = result["content"]
    assert content.endswith("END:VCALENDAR\r\n")
    assert content.count("BEGIN:VEVENT") == 1 and "DTSTART:20261212T060000Z" in content
    assert all(len(line.encode()) <= 75 for line in content.split("\r\n"))
    assert r"\,\; 活动" in content.replace("\r\n ", "")
    uid = next(line for line in content.splitlines() if line.startswith("UID:"))
    item.name = "new"
    assert uid in asyncio.run(page.action())["content"]


def assert_no_refresh_or_delivery(plugin):
    plugin.service.snapshot_with_outcome.assert_not_called()
    plugin.service._build_snapshot.assert_not_called()
    plugin.service.on_snapshot.assert_not_called()
    plugin.context.send_message.assert_not_called()
    plugin.retry_delivery.assert_not_called()


@pytest.mark.parametrize("action", ["preview", "render", "ics"])
@pytest.mark.parametrize(
    "invalid",
    [
        "cold",
        "failed",
        "expired",
        "midnight",
        "future",
        "schema",
        "config",
        "bad_time",
        "wrong_day",
    ],
)
def test_read_actions_reject_unusable_snapshots_without_refresh(page, action, invalid):
    service = page.plugin.service
    service.last_refresh_outcome.quality = "fresh"
    snapshot = service.last_snapshot
    now = service._now()
    if invalid == "cold":
        service.last_snapshot = service.last_known_good_snapshot = None
    elif invalid == "failed":
        snapshot.refresh_quality = service.last_refresh_outcome.quality = "failed"
    elif invalid == "expired":
        snapshot.generated_at = (now - timedelta(hours=12, seconds=1)).isoformat()
    elif invalid == "midnight":
        service._now = lambda: now.replace(hour=0)
        snapshot.generated_at = (service._now() - timedelta(seconds=1)).isoformat()
        snapshot.calendar_date = snapshot.generated_at[:10]
    elif invalid == "future":
        snapshot.generated_at = (now + timedelta(seconds=1)).isoformat()
    elif invalid == "schema":
        snapshot.schema_version -= 1
    elif invalid == "bad_time":
        snapshot.generated_at = "invalid"
    elif invalid == "wrong_day":
        snapshot.calendar_date = "2026-12-11"
    else:
        service.config["basic"]["timeline_days"] += 1
    page.request.json.return_value = {"action": action, "force": True}
    result = asyncio.run(page.action())
    assert result["status"] == 503 and "刷新数据" in result["error"]
    page.plugin.image_manager.get_calendar_image.assert_not_called()
    assert_no_refresh_or_delivery(page.plugin)


@pytest.mark.parametrize("action", ["preview", "render", "ics"])
@pytest.mark.parametrize(
    "quality,age,expected",
    [
        ("fresh", 120, "fresh"),
        ("degraded", 15, "degraded"),
        ("fresh", 121, "fallback"),
        ("fresh", 720, "fallback"),
    ],
)
def test_read_actions_use_only_existing_data(page, action, quality, age, expected):
    plugin = page.plugin
    service = plugin.service
    snapshot = service.last_snapshot
    snapshot.generated_at = (service._now() - timedelta(minutes=age)).isoformat()
    snapshot.refresh_quality = quality
    service.last_refresh_outcome = RefreshOutcome(quality=quality)
    plugin.image_manager.get_calendar_image.return_value = (b"png", "rendered", None)
    page.request.json.return_value = {"action": action}
    result = asyncio.run(page.action())
    assert result["quality"] == expected and result["time"] == snapshot.generated_at
    if action == "ics":
        plugin.image_manager.get_calendar_image.assert_not_called()
    else:
        plugin.image_manager.get_calendar_image.assert_awaited_once_with(
            snapshot, {}, use_cache=action == "preview"
        )
    assert service.last_refresh_outcome.quality == quality
    assert not list(service.cache.root.iterdir())
    assert_no_refresh_or_delivery(plugin)


def test_expired_degraded_uses_only_complete_fallback(page):
    service = page.plugin.service
    service.last_refresh_outcome.quality = "degraded"
    service.last_snapshot = replace(
        service.last_snapshot,
        refresh_quality="degraded",
        gacha_pools=[],
        generated_at=(service._now() - timedelta(hours=3)).isoformat(),
    )
    service.last_known_good_snapshot.generated_at = (
        service._now() - timedelta(hours=4)
    ).isoformat()
    page.request.json.return_value = {"action": "ics"}
    result = asyncio.run(page.action())
    assert "测试寻访" in result["content"]
    assert result["quality"] == "fallback"
    assert result["time"] == service.last_known_good_snapshot.generated_at
    overview = asyncio.run(page.overview())
    assert overview["quality"] == "fallback" and overview["generated"] == result["time"]
    service.last_known_good_snapshot = None
    assert asyncio.run(page.action())["status"] == 503
    overview = asyncio.run(page.overview())
    assert overview["quality"] == "stale" and "仅供排查" in overview["warning"]
    assert_no_refresh_or_delivery(page.plugin)


def test_explicit_refresh_still_runs_the_normal_pipeline(page):
    service = page.plugin.service
    service.last_snapshot = service.last_known_good_snapshot = None
    page.request.json.return_value = {"action": "refresh"}
    assert "刷新完成" in asyncio.run(page.action())["message"]
    service.snapshot_with_outcome.assert_awaited_once_with(force=True)
    service._build_snapshot.assert_awaited_once_with()
    service.on_snapshot.assert_called_once_with(service.last_snapshot)


def test_already_fallback_cannot_outlive_shorter_fallback_window(page):
    service = page.plugin.service
    service.config["cache_and_render"] = {"snapshot_fallback_max_age_hours": 1}
    service.last_snapshot.generated_at = (
        service._now() - timedelta(hours=1, seconds=1)
    ).isoformat()
    page.request.json.return_value = {"action": "ics"}
    assert asyncio.run(page.action())["status"] == 503
    assert_no_refresh_or_delivery(page.plugin)


def test_overview_does_not_migrate_subscription_files(page):
    cache = page.plugin.subscription_manager.cache
    record = {
        "item_id": "1",
        "item_name": "测试",
        "item_type": "活动",
        "end_time": "2026-12-15T15:00:00+08:00",
        "user_id": "user",
        "session_id": "test:GroupMessage:1",
    }
    cache.save_state(
        "subscriptions.json", {"old": record, "bare": {**record, "session_id": "123"}}
    )
    path = cache.path("subscriptions.json")
    before = path.read_bytes()
    result = asyncio.run(page.overview())
    assert len(result["subscriptions"]) == 1 and result["subscriptions"][0]["at"]
    assert path.read_bytes() == before
    assert not cache.path("subscriptions.json.bak").exists()
    assert_no_refresh_or_delivery(page.plugin)


def test_overview_timeline_announcement_history_and_partial_state(page):
    plugin = page.plugin
    cache = plugin.service.cache
    url = "https://t.bilibili.com/12345"
    cache.save_state(
        "calendar_changes.json",
        {"announcements": {"a": url}, "changes": [{"text": "1"}, {"text": "2"}]},
    )
    cache.save_state(
        "report_delivery.json", {"history": [{"id": "d1"}], "pending": {"d1": {}}}
    )
    plugin.shop_watch_manager.add("甲", "1", "test:GroupMessage:1")
    result = asyncio.run(page.overview())
    assert result["timeline"][0]["announcement"] == url and result["timeline"][0][
        "choices"
    ] == ["丙"]
    assert result["changes"][0]["text"] == "2"
    assert result["history"][0]["id"] in result["pending"]
    assert result["watches"][0]["kind"] == "进店"
    assert "private" not in json.dumps(result)
    plugin.service.snapshot_with_outcome.assert_not_called()
    cache.path("report_delivery.json").write_text("{", "utf-8")
    cache.save_state(
        "calendar_changes.json", {"announcements": {"a": "javascript:invalid"}}
    )
    result = asyncio.run(page.overview())
    assert (
        result["warning"]
        and not result["history"]
        and not result["timeline"][0]["announcement"]
    )
    assert cache.path("report_delivery.json").read_text("utf-8") == "{"


def test_dashboard_settings_conflicts_invalid_values_and_restore(page):
    settings = asyncio.run(page.overview())["settings"]
    request = {
        "action": "save",
        "previous": settings,
        "theme": "paper",
        "sections": ["pools", "events"],
    }
    page.request.json.return_value = {**request, "sections": ["pools", "pools"]}
    assert asyncio.run(page.action())["status"] == 400
    page.request.json.return_value = request
    assert "message" in asyncio.run(page.action())
    assert asyncio.run(page.action())["status"] == 409
    config = page.plugin.config
    config.save_config.assert_called_once()
    assert (
        config["basic"]["calendar_theme"] == "paper"
        and config["basic"]["timeline_days"] == 20
    )
    config.save_config.side_effect = OSError("Unable to save")
    page.request.json.return_value = {
        **request,
        "previous": asyncio.run(page.overview())["settings"],
        "theme": "night",
    }
    assert asyncio.run(page.action())["status"] == 500
    assert config["basic"]["calendar_theme"] == "paper"


def test_preview_file_and_bytes_preserve_source_metadata(page, tmp_path):
    manager = page.plugin.image_manager.get_calendar_image
    page.plugin.service.last_refresh_outcome.quality = "fresh"
    page.request.json.return_value = {"action": "preview"}
    image = tmp_path / "fallback.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
    manager.return_value = (image, "fallback", {"snapshot_generated_at": "earlier"})
    result = asyncio.run(page.action())
    assert result["type"] == "image/png" and result["time"] == "earlier"
    assert result["quality"] == "fallback"
    assert (
        base64.b64decode(result["image"]) == image.read_bytes()
        and manager.await_args.kwargs["use_cache"]
    )
    page.request.json.return_value = {"action": "render"}
    manager.return_value = (b"\xff\xd8\xff" + "test".encode(), "rendered", None)
    result = asyncio.run(page.action())
    assert result["type"] == "image/jpeg" and not manager.await_args.kwargs["use_cache"]
    assert result["quality"] == "fresh"
    assert_no_refresh_or_delivery(page.plugin)


def test_cached_image_uses_original_time_and_render_bypasses_it(page, monkeypatch):
    from core import render_cache

    plugin = page.plugin
    service = plugin.service
    service.last_refresh_outcome.quality = "fresh"
    monkeypatch.setattr(render_cache, "datetime", NS(now=lambda tz: service._now()))
    renderer = NS(
        template_hash="test",
        calendar=AsyncMock(return_value=render_cache.PNG_MAGIC + b"test"),
    )
    manager = plugin.image_manager = CalendarImageManager(
        plugin.render_cache, renderer, service, plugin.config, service.logger
    )
    prior = replace(
        service.last_snapshot,
        generated_at=(service._now() - timedelta(minutes=10)).isoformat(),
    )
    plugin.render_cache.store(
        render_cache.PNG_MAGIC + b"original", prior, manager._display_config(), 30, 2
    )
    page.request.json.return_value = {"action": "preview"}
    preview = asyncio.run(page.action())
    assert (preview["state"], preview["time"]) == ("cache", prior.generated_at)
    renderer.calendar.assert_not_called()
    page.request.json.return_value = {"action": "render"}
    rendered = asyncio.run(page.action())
    assert (rendered["state"], rendered["time"]) == (
        "rendered",
        service.last_snapshot.generated_at,
    )
    renderer.calendar.assert_awaited_once_with(service.last_snapshot)
    assert_no_refresh_or_delivery(plugin)


def test_missing_or_unrelated_cache_metadata_cannot_imply_fresh_image(page, tmp_path):
    page.request.json.return_value = {"action": "preview"}
    image = tmp_path / "cached.png"
    image.write_bytes(b"\x89PNG")
    page.plugin.image_manager.get_calendar_image.return_value = (image, "cache", None)
    assert asyncio.run(page.action())["time"] == ""
    page.plugin.render_cache.manifest_path.write_text(
        json.dumps({"image": "other.png", "snapshot_generated_at": "other"}), "utf-8"
    )
    assert asyncio.run(page.action())["time"] == ""
    assert_no_refresh_or_delivery(page.plugin)


def test_retry_requires_explicit_confirmation(page):
    page.request.json.return_value = {"action": "retry", "id": "d1"}
    assert asyncio.run(page.action())["status"] == 400
    page.plugin.retry_delivery.assert_not_called()
    page.request.json.return_value["confirmed"] = True
    assert "message" in asyncio.run(page.action())
    page.plugin.retry_delivery.assert_awaited_once_with("d1")


@pytest.mark.parametrize("theme", ["rhodes", "night", "paper"])
def test_calendar_template_theme_and_roster(tmp_path, theme):
    """Render the report with the same data projection used by AstrBot.

    Args:
        tmp_path: Private font and rendering directory.
        theme: Selected calendar style.
    """
    from jinja2 import Template
    from core.renderer import CalendarRenderer

    start = "2026-12-12T04:00:00+08:00"
    end = "2026-12-19T04:00:00+08:00"
    pool = TimelineItem(
        "id",
        "轮换寻访",
        "gacha",
        "标准寻访",
        start,
        end,
        detail_image="sample",
        six_star_up=["能天使"],
        five_star_up=["蓝毒"],
        four_star_up=["桃金娘"],
        selectable=["星极"],
    )
    snapshot = CalendarSnapshot(start, "2026-12-12", start, end, gacha_pools=[pool])
    service = NS(
        data_dir=tmp_path,
        value=lambda group, key, default, *args: theme
        if key == "calendar_theme"
        else default,
        report_sections=lambda: ["pools", "pool_details"],
        show_unpublished_pools=lambda: False,
    )
    renderer = CalendarRenderer(NS(), service)
    renderer._static_assets = AsyncMock(return_value={"font": ""})
    renderer._html_render = AsyncMock(
        side_effect=lambda template, data, **kwargs: Template(template).render(data)
    )
    html = asyncio.run(renderer.calendar(snapshot))
    assert f'<body class="{theme}">' in html
    assert all(name in html for name in ("能天使", "蓝毒", "桃金娘", "星极"))


def test_appearance_defaults_dark_and_keeps_explicit_auto(page):
    request = page.request
    request.method = "GET"
    assert asyncio.run(page.appearance()) == {"mode": "dark"}
    request.username = None
    assert asyncio.run(page.appearance())["status"] == 403
    request.method = "POST"
    assert asyncio.run(page.appearance())["status"] == 403
    request.json.assert_not_called()
    request.username = "admin"
    for mode in ("dark", "light", "auto"):
        request.json.return_value = {"mode": mode}
        assert asyncio.run(page.appearance()) == {"mode": mode}
    for payload in ({"mode": "system"}, {"mode": []}, None, []):
        request.json.return_value = payload
        assert asyncio.run(page.appearance())["status"] == 400
    request.method = "GET"
    request.username = "../other"
    assert asyncio.run(page.appearance()) == {"mode": "dark"}
    request.username = "admin"
    fresh = type(page)(page.plugin)
    assert asyncio.run(fresh.appearance()) == {"mode": "auto"}
    page.plugin.config.save_config.assert_not_called()
