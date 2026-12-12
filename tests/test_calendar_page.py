import asyncio
import base64
import importlib
import json
import logging
import sys
from dataclasses import replace
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from core.cache import JsonCache
from core.config import config_report_sections, config_value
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
    snapshot = CalendarSnapshot(start, start[:10], start, end, gacha_pools=[event])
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
    service = NS(
        last_snapshot=snapshot,
        last_refresh_outcome=outcome,
        cache=JsonCache(tmp_path / "cache"),
        snapshot_with_outcome=AsyncMock(return_value=(snapshot, outcome)),
        http=NS(history=[]),
        report_sections=lambda: config_report_sections(config),
        value=lambda *args: config_value(config, *args),
        logger=logging.getLogger(__name__),
    )
    plugin = NS(
        data_dir=tmp_path,
        context=NS(register_web_api=Mock()),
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
    content = result["content"]
    assert content.endswith("END:VCALENDAR\r\n")
    assert content.count("BEGIN:VEVENT") == 1 and "DTSTART:20261212T060000Z" in content
    assert all(len(line.encode()) <= 75 for line in content.split("\r\n"))
    assert r"\,\; 活动" in content.replace("\r\n ", "")
    uid = next(line for line in content.splitlines() if line.startswith("UID:"))
    item.name = "new"
    assert uid in asyncio.run(page.action())["content"]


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
    page.request.json.return_value = {"action": "preview"}
    image = tmp_path / "fallback.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
    manager.return_value = (image, "fallback", {"snapshot_generated_at": "earlier"})
    result = asyncio.run(page.action())
    assert result["type"] == "image/png" and result["time"] == "earlier"
    assert (
        base64.b64decode(result["image"]) == image.read_bytes()
        and manager.await_args.kwargs["use_cache"]
    )
    page.request.json.return_value = {"action": "render"}
    manager.return_value = (b"\xff\xd8\xff" + "test".encode(), "rendered", None)
    result = asyncio.run(page.action())
    assert result["type"] == "image/jpeg" and not manager.await_args.kwargs["use_cache"]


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
