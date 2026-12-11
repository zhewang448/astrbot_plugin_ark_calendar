"""Text reports and durable transitions for calendar subscriptions."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .models import CalendarSnapshot, TimelineItem, parse_iso
from .subscription import shop_timeline_item

CN_TZ = ZoneInfo("Asia/Shanghai")
OFFICIAL_LINK = re.compile(
    r"https://(?:t\.bilibili\.com/|www\.bilibili\.com/opus/)\d+/?"
)


def pool_roster(pool: TimelineItem) -> str:
    """Format rate-ups and optional choices as distinct lists.

    Args:
        pool: Published or upcoming pool.

    Returns:
        Human-readable roster, possibly empty.
    """
    return "\n".join(
        f"{label}　{'、'.join(names)}"
        for label, names in (
            ("6★ UP", pool.six_star_up),
            ("5★ UP", pool.five_star_up),
            ("4★ UP", pool.four_star_up),
            ("特殊加权", pool.weighted_up),
            ("自选范围", pool.selectable),
        )
        if names
    )


def schedule_text(
    snapshot: CalendarSnapshot, state: dict, weekly: bool, now: datetime
) -> str:
    """Group upcoming starts and deadlines into a chronological report.

    Args:
        snapshot: Latest calendar data.
        state: Last seen shop deadlines and official announcements.
        weekly: Also show new events, birthdays and shop inventory.
        now: Reference time in China Standard Time.

    Returns:
        A weekly digest or a 24/72-hour deadline list.
    """
    title = f"方舟周报 · {now:%m-%d} 起七天" if weekly else "方舟临期 · 未来 72 小时"
    cutoff = now + timedelta(days=7 if weekly else 3)
    entries: list[tuple[datetime, str]] = []
    shops = dict(state.get("shops", {}))
    for item in (*snapshot.events, *snapshot.long_term_events, *snapshot.gacha_pools):
        start, end = parse_iso(item.start), parse_iso(item.end)
        shop = shop_timeline_item(item)
        if shop:
            shops[shop.id] = {"end": shop.end, "name": shop.name}
        if now < end <= cutoff:
            entries.append((end, f"{item.name} 结束"))
        if weekly and now < start <= cutoff:
            suffix = pool_roster(item) if item.category == "gacha" else ""
            link = state.get("announcements", {}).get(item.id)
            entries.append(
                (start, "\n".join(filter(None, [f"{item.name} 开启", suffix, link])))
            )
    for shop in shops.values():
        end = parse_iso(shop["end"])
        if now < end <= cutoff:
            entries.append((end, f"{shop['name']} 关闭"))
    lines = [title]
    for stamp, text in sorted(entries):
        flag = (
            ""
            if weekly
            else ("24h 内 · " if stamp - now <= timedelta(hours=24) else "72h 内 · ")
        )
        lines.append(f"{stamp:%m-%d %H:%M}　{flag}{text}")
    if not entries:
        lines.append("暂无相关日程。")
    if weekly:
        if parse_iso(snapshot.timeline_end) < cutoff:
            lines.append(
                f"当前时间轴仅覆盖至 {parse_iso(snapshot.timeline_end):%m-%d %H:%M}。"
            )
        if snapshot.today_birthdays:
            lines.append(
                "今日生日　" + "、".join(op.name for op in snapshot.today_birthdays)
            )
        for group in snapshot.upcoming_birthdays:
            if any(
                (day.month, day.day) == (group.month, group.day)
                for day in (now + timedelta(days=i) for i in range(1, 7))
            ):
                lines.append(
                    f"{group.month:02d}-{group.day:02d} 生日　"
                    + "、".join(op.name for op in group.operators)
                )
        shop_names = [
            row["name"]
            for row in snapshot.today_info.voucher_exchange
            if row.get("name")
        ]
        if shop_names:
            lines.append("凭证兑换　" + "、".join(shop_names))
    return "\n".join(lines)


def update_schedule(
    state: dict[str, Any], snapshot: CalendarSnapshot, announcements: list[dict]
) -> list[dict]:
    """Compare successive observations without changing a user's saved deadlines.

    Args:
        state: Mutable store of previous pool summaries and recent changes.
        snapshot: Non-fallback data acquired from the live calendar.
        announcements: Recent official Bilibili posts, newest first.

    Returns:
        A list of additions and updates since the previous observation.
    """
    now = parse_iso(snapshot.generated_at)
    if state.get("as_of", "") >= snapshot.generated_at:
        return []
    changes = []
    first = "pools" not in state
    previous = state.get("pools", {})
    current = {key: old for key, old in previous.items() if parse_iso(old["end"]) > now}
    fields = {
        "name": "名称",
        "start": "开始时间",
        "end": "结束时间",
        "up": "UP 名单",
        "selectable": "自选范围",
        "image": "公告图",
    }
    for pool in snapshot.gacha_pools:
        if not pool.id or parse_iso(pool.end) <= now:
            continue
        old = previous.get(pool.id, {})
        item = {
            "name": pool.name,
            "start": pool.start,
            "end": pool.end,
            "up": sorted(pool.up_names),
            "selectable": sorted(pool.selectable),
            "image": hashlib.sha256(pool.image.encode()).hexdigest()
            if pool.image
            else "",
        }
        # Missing optional assets must not turn transient download failures into change alerts.
        for key in ("image", "up", "selectable"):
            if not item[key] and old.get(key):
                item[key] = old[key]
        if pool.item_type.startswith("未公布") and old.get("name"):
            item["name"] = old["name"]
        current[pool.id] = item
        changed = [fields[key] for key in fields if old.get(key) != item[key]]
        if not first and changed:
            text = "新增卡池" if not old else "、".join(changed) + "更新"
            text = f"{item['name']} · {text}\n{parse_iso(pool.start):%m-%d %H:%M} 至 {parse_iso(pool.end):%m-%d %H:%M}"
            if (
                not old
                or old.get("up") != item["up"]
                or old.get("selectable") != item["selectable"]
            ):
                roster = pool_roster(pool)
                if roster:
                    text += "\n" + roster
            changes.append(
                {
                    "item_id": pool.id,
                    "time": snapshot.generated_at,
                    "text": text,
                    "end": pool.end,
                    "up": item["up"],
                }
            )
    shops = {
        key: shop
        for key, shop in state.get("shops", {}).items()
        if parse_iso(shop["end"]) > now
    }
    for event in (*snapshot.events, *snapshot.long_term_events):
        shop = shop_timeline_item(event)
        if shop and parse_iso(shop.end) > now:
            shops[shop.id] = {"name": shop.name, "end": shop.end}
    links = announcement_links(snapshot, announcements)
    state.update(
        pools=current,
        shops=shops,
        as_of=snapshot.generated_at,
        announcements=links,
        changes=(state.get("changes", []) + changes)[-60:],
    )
    return changes


def announcement_links(
    snapshot: CalendarSnapshot, announcements: list[dict]
) -> dict[str, str]:
    """Associate exact schedule names with recent official Bilibili posts.

    Args:
        snapshot: Current events and pools.
        announcements: Recent feed entries, newest first.

    Returns:
        A trusted Bilibili link per matched calendar item.
    """
    links = {}
    if not isinstance(announcements, list):
        return links
    for item in (*snapshot.events, *snapshot.long_term_events, *snapshot.gacha_pools):
        if len(item.name) < 3 or item.item_type.startswith("未公布"):
            continue
        for post in announcements:
            if not isinstance(post, dict):
                continue
            link, text = post.get("link"), post.get("text")
            if (
                not isinstance(link, str)
                or not OFFICIAL_LINK.fullmatch(link)
                or not isinstance(text, str)
            ):
                continue
            if item.name in text and any(
                keyword in text for keyword in ("公告", "活动", "预告", "限时", "寻访")
            ):
                links[item.id] = link
                break
    return links
