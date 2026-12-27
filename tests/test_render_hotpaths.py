import asyncio
import json
import logging
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from jinja2 import StrictUndefined, Template

from core import render_cache
from core.image_cache_manager import CalendarImageManager
from core.models import CalendarSnapshot, TimelineItem
from core.renderer import CalendarRenderer

NOW = datetime(2026, 12, 26, 12, tzinfo=render_cache.CN_TZ)
START, END = NOW - timedelta(days=1), NOW + timedelta(days=6)


@pytest.fixture
def snapshot():
    return CalendarSnapshot(
        NOW.isoformat(), NOW.date().isoformat(), START.isoformat(), END.isoformat()
    )


@pytest.fixture
def cached(tmp_path, monkeypatch, snapshot):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr(render_cache, "datetime", Clock)
    cache = render_cache.CalendarImageCache(tmp_path)
    image = cache.store(render_cache.PNG_MAGIC + b"test", snapshot, {}, 30, 2)
    return cache, image


def test_expired_cache_skips_signature_but_keeps_same_day_fallback(cached, snapshot, monkeypatch):
    cache, image = cached
    expiry = NOW + timedelta(minutes=30)
    monkeypatch.setattr(render_cache.datetime, "now", lambda tz: expiry)
    cache.signature = Mock(wraps=cache.signature)
    assert cache.lookup(snapshot, {}) is None
    status = cache.status(snapshot, {})
    assert (status["state"], status["image"]) == ("stale", str(image))
    assert cache.signature.call_count == 0
    assert cache.fallback(max_age_hours=1)[0] == image


def test_invalid_fallback_window_skips_image_io(cached):
    cache, _ = cached
    cache._image_path = Mock(wraps=cache._image_path)
    assert cache.fallback(max_age_hours=1, now=NOW + timedelta(hours=2)) is None
    assert cache.fallback(now=NOW + timedelta(days=1)) is None
    assert cache._image_path.call_count == 0


def test_cache_hit_stats_image_once_and_still_checks_bytes(cached, snapshot, monkeypatch):
    cache, image = cached
    stat = type(image).stat
    calls = 0

    def counting_stat(path, *args, **kwargs):
        nonlocal calls
        if path == image:
            calls += 1
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(type(image), "stat", counting_stat)
    assert cache.lookup(snapshot, {}) == image
    assert cache.lookup(snapshot, {"calendar_theme": "night"}) is None
    assert calls == 1
    for invalid in (render_cache.PNG_MAGIC, b"not a png image"):
        image.write_bytes(invalid)
        assert cache.lookup(snapshot, {}) is None


@pytest.mark.parametrize(("setting", "milliseconds"), [(1, 5000), (27, 27000), (999, 300000)])
def test_t2i_bounds_complete_host_call_and_preserves_screenshot_timeout(
    tmp_path, monkeypatch, setting, milliseconds
):
    image = render_cache.PNG_MAGIC + b"content"
    host = SimpleNamespace(html_render=AsyncMock(return_value=image))
    service = SimpleNamespace(
        data_dir=tmp_path, value=lambda _, key, default: setting if key == "render_timeout_seconds" else default,
    )
    renderer = CalendarRenderer(host, service)
    wait_for = AsyncMock(wraps=asyncio.wait_for)
    monkeypatch.setattr(asyncio, "wait_for", wait_for)
    options = renderer._render_options()
    result = asyncio.run(renderer._html_render("template", {}, options))
    assert result == image and options["timeout"] == milliseconds
    assert wait_for.await_args.kwargs["timeout"] == milliseconds / 1000 + 10
    host.html_render.assert_awaited_once_with("template", {}, return_url=False, options=options)


@pytest.mark.parametrize("eligible", [True, False])
def test_timeout_cancels_hung_host_and_respects_fallback_age(
    tmp_path, cached, snapshot, monkeypatch, eligible
):
    cache, path = cached
    when = NOW + (timedelta(minutes=31) if eligible else timedelta(days=1))
    monkeypatch.setattr(render_cache.datetime, "now", lambda tz: when)
    monkeypatch.setattr("core.renderer.T2I_TRANSFER_GRACE_SECONDS", 0)
    cancelled = []

    async def hang(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)

    host = SimpleNamespace(html_render=hang)
    service = SimpleNamespace(data_dir=tmp_path)
    renderer = CalendarRenderer(host, service)
    renderer.calendar = lambda _: renderer._html_render("", {}, {"timeout": 25})
    manager = CalendarImageManager(cache, renderer, service, {}, logging.getLogger(__name__))
    if eligible:
        result = asyncio.run(manager.get_calendar_image(snapshot, {}))
        assert result[:2] == (path, "fallback")
        assert result[2]["snapshot_generated_at"] == snapshot.generated_at
    else:
        with pytest.raises(TimeoutError, match="T2I"):
            asyncio.run(manager.get_calendar_image(snapshot, {}))
    # 管理员强制渲染不回退旧图。
    with pytest.raises(TimeoutError, match="T2I"):
        asyncio.run(manager.get_calendar_image(snapshot, {}, use_cache=False))
    assert cancelled == [True, True] and len(manager._render_locks) == 0


def test_cancelled_render_owner_and_waiter_release_same_signature(tmp_path, cached, snapshot):
    cache, _ = cached
    service = SimpleNamespace(data_dir=tmp_path, cache_ttl=lambda: timedelta(minutes=30))
    started = asyncio.Event()
    attempts = []

    async def host_render(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            started.set()
            await asyncio.Event().wait()
        return render_cache.PNG_MAGIC + b"new"

    renderer = CalendarRenderer(SimpleNamespace(html_render=host_render), service)
    renderer.calendar = lambda _: renderer._html_render("", {}, {"timeout": 1000})
    manager = CalendarImageManager(cache, renderer, service, {}, logging.getLogger(__name__))

    async def exercise():
        def request():
            return asyncio.create_task(manager.get_calendar_image(snapshot, {"theme": "new"}))

        owner = request()
        await asyncio.wait_for(started.wait(), 1)
        waiter, replacement, follower = request(), request(), request()
        await asyncio.sleep(0)
        waiter.cancel()
        owner.cancel()
        for task in (waiter, owner):
            with pytest.raises(asyncio.CancelledError):
                await task
        responses = await asyncio.wait_for(asyncio.gather(replacement, follower), 2)
        assert [result[1] for result in responses] == ["rendered", "cache"]
        assert responses[0][0] == responses[1][0] and len(manager._render_locks) == 0

    asyncio.run(exercise())
    assert len(attempts) == 2


def test_calendar_sends_each_pool_image_once_without_changing_html(tmp_path, snapshot):
    service = SimpleNamespace(
        data_dir=tmp_path,
        value=lambda section, key, default, *args: default,
        show_unpublished_pools=lambda: True,
        report_sections=lambda: ["pools", "pool_details"],
    )
    renderer = CalendarRenderer(None, service)
    renderer._static_assets = AsyncMock(return_value={"font": ""})
    renderer._html_render = AsyncMock()
    start, end = snapshot.timeline_start, snapshot.timeline_end
    snapshot.gacha_pools = [
        TimelineItem("0", "已结束", "gacha", "标准", start, snapshot.generated_at, image="old"),
        TimelineItem(
            "1", "寻访", "gacha", "标准", start, end,
            image="pool-banner", detail_image="detail-banner",
            six_star_up=["甲"], five_star_up=["乙"], four_star_up=["丙"], selectable=["丁"],
        ),
        TimelineItem(
            "2", "自选", "gacha", "自选", start, end,
            images=["pool-portrait"], detail_image="detail-portrait",
        ),
    ]
    original = snapshot.to_dict()
    asyncio.run(renderer.calendar(snapshot))
    source, data = renderer._html_render.await_args.args
    assert snapshot.to_dict() == original
    assert data["hero"] == "pool-banner"
    full = [renderer._timeline(item, START, END, NOW) for item in snapshot.gacha_pools]
    expected = dict(data, pools=full, pool_details=[row for row in full if row["detail_image"]])
    template = Template(source, undefined=StrictUndefined)
    assert template.render(data) == template.render(expected)
    payload = json.dumps([data["pools"], data["pool_details"]])
    for marker in ("pool-banner", "pool-portrait", "detail-banner", "detail-portrait"):
        assert payload.count(marker) == 1
