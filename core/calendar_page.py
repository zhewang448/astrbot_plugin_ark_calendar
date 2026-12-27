"""Dashboard projections and calendar exports for authenticated administrators."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from astrbot.api.web import error_response, json_response, request

from .bulletin import OFFICIAL_LINK, announcement_links
from .config import REPORT_SECTIONS, config_strings
from .models import parse_iso

THEMES = ("rhodes", "night", "paper")


def export_ics(snapshot) -> str:
    """Export timed events with stable identifiers and RFC 5545 line folding.

    Args:
        snapshot: The current calendar snapshot.

    Returns:
        UTF-8 calendar text with CRLF line endings.
    """
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//AstrBot//Ark Calendar//ZH",
        "CALSCALE:GREGORIAN",
        "X-WR-CALNAME:方舟日历",
    ]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    seen = set()
    for item in [*snapshot.events, *snapshot.long_term_events, *snapshot.gacha_pools]:
        try:
            start, end = (
                parse_iso(x).astimezone(timezone.utc) for x in (item.start, item.end)
            )
        except (ValueError, TypeError, AttributeError):
            continue
        key = item.id or f"{item.name}|{item.start}"
        uid = hashlib.sha256(f"{item.category}|{key}".encode()).hexdigest()[:32]
        if uid in seen or end <= start:
            continue
        seen.add(uid)
        text = (
            re.sub(r"[\r\n]+", " ", item.name)
            .replace("\\", "\\\\")
            .replace(";", "\\;")
            .replace(",", "\\,")
        )
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}@ark-calendar.local",
                f"DTSTAMP:{stamp}",
                f"DTSTART:{start:%Y%m%dT%H%M%SZ}",
                f"DTEND:{end:%Y%m%dT%H%M%SZ}",
                f"SUMMARY:{text}",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    result = []
    for line in lines:
        current = ""
        for char in line:
            if len((current + char).encode()) > 75:
                result.append(current)
                current = " "
            current += char
        result.append(current)
    return "\r\n".join(result) + "\r\n"


class CalendarPage:
    def __init__(self, plugin):
        self.plugin = plugin
        self.lock = asyncio.Lock()
        self.usage = None
        for method, name, handler in (
            ("GET", "overview", self.overview),
            ("POST", "action", self.action),
            ("GET", "appearance", self.appearance),
            ("POST", "appearance", self.appearance),
        ):
            plugin.context.register_web_api(
                f"/astrbot_plugin_ark_calendar/page/{name}",
                handler,
                [method],
                "Manage calendar reports",
            )

    async def appearance(self):
        """Read or save the signed-in user's dashboard color preference.

        Returns:
            The effective mode, or an authentication, input or storage error.
        """
        if not request.username:
            return error_response("请从已登录的管理面板打开。", status_code=403)
        user = hashlib.sha256(request.username.encode("utf-8")).hexdigest()
        path = self.plugin.data_dir / f"page-appearance-{user}.txt"
        modes = ("auto", "light", "dark")
        try:
            if path.is_symlink():
                raise OSError("Invalid preference path")
            if request.method == "POST":
                payload = await request.json(default={})
                mode = payload.get("mode") if isinstance(payload, dict) else None
                if mode not in modes:
                    return error_response("外观模式无效。", status_code=400)
                temp = path.with_suffix(f".{uuid4().hex}.tmp")
                try:
                    with temp.open("x", encoding="ascii") as handle:
                        handle.write(mode)
                    temp.replace(path)
                finally:
                    temp.unlink(missing_ok=True)
            else:
                try:
                    with path.open("rb") as handle:
                        mode = handle.read(6).decode("ascii", errors="replace")
                except FileNotFoundError:
                    mode = "dark"
        except OSError:
            return error_response("无法读取或保存外观偏好。", status_code=500)
        return json_response({"mode": mode if mode in modes else "dark"})

    def disk_usage(self):
        """Measure the four dashboard directories, excluding subscription files.

        Returns:
            Total file size and count per cache directory.
        """
        result = {}
        for key in ("cache", "assets", "render", "bilibili_gacha_banners"):
            folder = self.plugin.data_dir / key
            size = count = 0
            if folder.is_dir() and not folder.is_symlink():
                for path in folder.rglob("*"):
                    try:
                        if (
                            path.is_file()
                            and not path.is_symlink()
                            and path.resolve().is_relative_to(folder.resolve())
                        ):
                            size += path.stat().st_size
                            count += 1
                    except OSError:
                        continue
            result[key] = {"bytes": size, "count": count}
        return result

    async def overview(self):
        """Return the most recent state without fetching live sources or sending messages.

        Returns:
            Dashboard state with compact timeline items and source health.
        """
        if not request.username:
            return error_response("请从已登录的管理面板打开。", status_code=403)
        plugin = self.plugin
        service = plugin.service
        cached = service.cached_snapshot()
        outcome = service.last_refresh_outcome
        warnings = []
        if cached:
            snapshot, quality = cached
            if quality == "fresh" and not outcome.finished_at:
                quality = "cached"
        else:
            # 诊断页保留旧日程用于排查，但不能把它标为可预览的最新数据。
            snapshot = service.last_snapshot or service.last_known_good_snapshot
            quality = "stale" if snapshot else "empty"
            if outcome.finished_at and outcome.quality == "failed":
                quality = "failed"
            if snapshot:
                warnings.append("此快照仅供排查。预览或导出前，请先刷新数据。")
        history, pending = [], []
        try:
            logs = service.cache.load_state("report_delivery.json")
            if not isinstance(logs.get("history", []), list) or not isinstance(
                logs.get("pending", {}), dict
            ):
                raise ValueError("Invalid delivery history")
            history = [
                row for row in logs.get("history", [])[-150:] if isinstance(row, dict)
            ]
            pending = list(logs.get("pending", {}))
        except (OSError, ValueError):
            warnings.append("投递记录无法读取。")
        changes, links = [], {}
        try:
            calendar = service.cache.load_state("calendar_changes.json")
            if not isinstance(calendar.get("changes", []), list) or not isinstance(
                calendar.get("announcements", {}), dict
            ):
                raise ValueError("Invalid change history")
            changes = [
                row
                for row in reversed(calendar.get("changes", [])[-60:])
                if isinstance(row, dict)
            ]
            links = {
                key: url
                for key, url in calendar.get("announcements", {}).items()
                if isinstance(url, str) and OFFICIAL_LINK.fullmatch(url)
            }
        except (OSError, ValueError):
            warnings.append("卡池变更和公告记录无法读取。")
        timeline = []
        if snapshot:
            links.update(
                announcement_links(
                    snapshot, service.cache.load("official_posts.json") or []
                )
            )
            for item in [
                *snapshot.events,
                *snapshot.long_term_events,
                *snapshot.gacha_pools,
            ]:
                timeline.append(
                    {
                        "id": item.id,
                        "announcement": links.get(item.id, ""),
                        "name": item.name,
                        "kind": item.category,
                        "type": item.item_type,
                        "start": item.start,
                        "end": item.end,
                        "image": bool(item.detail_image or item.image),
                        "six": item.six_star_up,
                        "five": item.five_star_up,
                        "four": item.four_star_up,
                        "choices": item.selectable,
                        "weighted": item.weighted_up,
                    }
                )
        subscriptions = []
        watches = []
        try:
            records = plugin.subscription_manager._load_all_subscriptions(
                read_only=True
            )
            for sub in records.values():
                subscriptions.append(
                    {
                        "name": sub.item_name,
                        "user": sub.user_id,
                        "sid": sub.session_id,
                        "stage": sub.stage,
                        "at": sub.retry_at or sub.remind_at,
                        "sent": sub.notified,
                        "end": sub.end_time,
                    }
                )
            for kind, manager in (
                ("蹲池", plugin.operator_watch_manager),
                ("进店", plugin.shop_watch_manager),
            ):
                for watch in manager._load().values():
                    watches.append(
                        {
                            "name": watch["operator"],
                            "sid": watch["session_id"],
                            "user": watch["user_id"],
                            "kind": kind,
                        }
                    )
        except Exception:
            warnings.append("部分订阅无法读取，请检查订阅文件及日志。")
        states = (
            outcome.source_states
            if outcome.finished_at
            else (snapshot.source_states if snapshot else [])
        )
        sources = [
            {
                "name": s.name,
                "ok": s.ok,
                "status": s.status,
                "time": s.updated_at,
                "message": re.sub(r"https?://\S+", "[链接已隐藏]", s.message)[:220],
            }
            for s in states
        ]
        settings = {
            "theme": service.value("basic", "calendar_theme", "rhodes"),
            "sections": service.report_sections(),
        }
        status = plugin.render_cache.status(
            snapshot if cached else None, plugin.image_manager._display_config()
        )
        status.pop("image", None)
        return json_response(
            {
                "date": snapshot.calendar_date if snapshot else "",
                "generated": snapshot.generated_at if snapshot else "",
                "quality": quality,
                "sources": sources,
                "requests": list(getattr(service.http, "history", [])),
                "timeline": timeline,
                "settings": settings,
                "usage": self.usage,
                "status": status,
                "subscriptions": subscriptions,
                "watches": watches,
                "warning": " ".join(warnings),
                "targets": config_strings(
                    plugin._value("scheduled_report", "target_sid_list", [])
                ),
                "history": history,
                "pending": pending,
                "changes": changes,
            }
        )

    async def action(self):
        """Apply a validated report edit or perform one operator-requested task.

        Returns:
            A short success message, preview or downloadable iCalendar content.
        """
        if not request.username:
            return error_response("请从已登录的管理面板打开。", status_code=403)
        body = await request.json(default={})
        if not isinstance(body, dict):
            return error_response("请求格式错误", status_code=400)
        plugin = self.plugin
        service = plugin.service
        action = body.get("action")
        if self.lock.locked():
            return error_response("有任务正在执行，请稍后重试。", status_code=409)
        async with self.lock:
            try:
                if action == "save":
                    sections = body.get("sections")
                    theme = body.get("theme")
                    if (
                        not isinstance(sections, list)
                        or not sections
                        or any(
                            not isinstance(s, str) or s not in REPORT_SECTIONS
                            for s in sections
                        )
                        or len(set(sections)) != len(sections)
                        or theme not in THEMES
                    ):
                        return error_response(
                            "请选择有效主题及至少一个栏目。", status_code=400
                        )
                    if body.get("previous") != {
                        "theme": service.value("basic", "calendar_theme", "rhodes"),
                        "sections": service.report_sections(),
                    }:
                        return error_response(
                            "配置已经变更，请重新读取后编辑。", status_code=409
                        )
                    before = plugin.config.get("basic", {})
                    plugin.config["basic"] = {
                        **before,
                        "report_sections": list(sections),
                        "calendar_theme": theme,
                        "report_sections_migrated": True,
                    }
                    try:
                        plugin.config.save_config()
                    except Exception:
                        plugin.config["basic"] = before
                        raise
                    message = "模板设置已保存，下次生成日历时生效。"
                elif action == "retry":
                    key = body.get("id")
                    if (
                        not isinstance(key, str)
                        or not key
                        or body.get("confirmed") is not True
                    ):
                        return error_response("请确认重试目标。", status_code=400)
                    message = (
                        "已发送。"
                        if await plugin.retry_delivery(key)
                        else "未发送，请检查目标、有效期和投递记录。"
                    )
                elif action == "usage":
                    self.usage = await asyncio.to_thread(self.disk_usage)
                    message = "已统计缓存。"
                elif action == "help":
                    await plugin._precache_help_images_after_reload()
                    message = "已执行帮助图预热，请查看日志确认结果。"
                elif action == "refresh":
                    _, outcome = await service.snapshot_with_outcome(force=True)
                    message = (
                        "日历刷新完成。"
                        if outcome.quality == "fresh"
                        else "刷新未完整成功，请查看数据源状态。"
                    )
                elif action in ("preview", "render", "ics"):
                    cached = service.cached_snapshot()
                    if cached is None:
                        return error_response(
                            "没有匹配当前配置的有效当日快照。请先点击「刷新数据」"
                            "（刷新可能触发订阅提醒）。",
                            status_code=503,
                        )
                    snapshot, quality = cached
                    if action == "ics":
                        return json_response(
                            {
                                "content": export_ics(snapshot),
                                "date": snapshot.calendar_date,
                                "quality": quality,
                                "time": snapshot.generated_at,
                            }
                        )
                    return await self._preview(
                        snapshot, quality, use_cache=action == "preview"
                    )
                else:
                    return error_response("不支持的操作。", status_code=400)
            except Exception as exc:
                service.logger.warning(
                    "Calendar dashboard action failed: %s", action, exc_info=True
                )
                return error_response(
                    f"操作未完成（{type(exc).__name__}），请查看日志。", status_code=500
                )
            return json_response({"message": message})

    async def _preview(self, snapshot, quality: str, *, use_cache: bool):
        manager = self.plugin.image_manager
        image, state, manifest = await manager.get_calendar_image(
            snapshot, manager._display_config(), use_cache=use_cache
        )
        # 图片签名不含生成时间。命中同内容旧图时，不能标成最新快照的时间。
        if state == "cache" and not manifest and not isinstance(image, bytes):
            load = getattr(self.plugin.render_cache, "_load_manifest", None)
            record = load() if load else None
            if record and record.get("image") == Path(image).name:
                manifest = record
        generated = (
            snapshot.generated_at
            if state == "rendered"
            else (manifest or {}).get("snapshot_generated_at", "")
        )
        size_limit = 24 * 1024 * 1024
        if isinstance(image, bytes):
            payload = image
        else:
            path = Path(image)
            if path.stat().st_size > size_limit:
                return error_response(
                    "图片超过 24 MB，请降低渲染倍率。", status_code=413
                )
            payload = await asyncio.to_thread(path.read_bytes)
        if len(payload) > size_limit:
            return error_response("图片超过 24 MB，请降低渲染倍率。", status_code=413)
        return json_response(
            {
                "image": base64.b64encode(payload).decode("ascii"),
                "type": "image/png" if payload.startswith(b"\x89PNG") else "image/jpeg",
                "state": state,
                "quality": "fallback" if state == "fallback" else quality,
                "time": generated,
            }
        )
