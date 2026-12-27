from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import Any


@dataclass(slots=True)
class SourceState:
    name: str
    ok: bool = True
    updated_at: str = ""
    message: str = ""
    event_key: str = ""
    status: str = "fresh"
    used_cache: bool = False


@dataclass(slots=True)
class RefreshOutcome:
    """单次刷新自身的结果。

    与 CalendarSnapshot 分开：降级时 snapshot() 返回的是历史完整快照，
    快照上的 refresh_quality 记录的是它当初生成时的状态，无法表达"本次
    刷新降级了"。异常告警必须按本次结果判定，不能读服务上会被其他任务
    覆盖的全局 last_refresh_*。
    """

    quality: str = "failed"
    error: str = ""
    used_cache: bool = False
    source_states: list[SourceState] = field(default_factory=list)
    finished_at: str = ""


@dataclass(slots=True)
class Operator:
    name: str
    birthday_month: int | None = None
    birthday_day: int | None = None
    profession: str = ""
    rarity: int | None = None
    avatar: str = ""
    is_limited: bool = False


@dataclass(slots=True)
class BirthdayGroup:
    month: int
    day: int
    operators: list[Operator] = field(default_factory=list)


@dataclass(slots=True)
class TimelineItem:
    id: str
    name: str
    category: str
    item_type: str
    start: str
    end: str
    image: str = ""
    detail_image: str = ""
    images: list[str] = field(default_factory=list)
    detail: str = ""
    six_star_up: list[str] = field(default_factory=list)
    weighted_up: list[str] = field(default_factory=list)
    exchange_end: str = ""
    is_long_term: bool = False
    five_star_up: list[str] = field(default_factory=list)
    four_star_up: list[str] = field(default_factory=list)
    selectable: list[str] = field(default_factory=list)

    @property
    def up_names(self) -> tuple[str, ...]:
        """Return unique rate-ups without counting optional picks."""
        return tuple(
            dict.fromkeys(
                (
                    *self.six_star_up,
                    *self.five_star_up,
                    *self.four_star_up,
                    *self.weighted_up,
                )
            )
        )


@dataclass(slots=True)
class TodayInfo:
    supplies: list[str] = field(default_factory=list)
    chips: list[str] = field(default_factory=list)
    alerts: list[dict[str, str]] = field(default_factory=list)
    resource_schedule: list[dict[str, Any]] = field(default_factory=list)
    chip_schedule: list[dict[str, Any]] = field(default_factory=list)
    voucher_exchange: list[dict[str, Any]] = field(default_factory=list)
    new_skins: list[dict[str, Any]] = field(default_factory=list)
    new_modules: list[dict[str, Any]] = field(default_factory=list)
    new_stages: list[dict[str, Any]] = field(default_factory=list)
    new_furniture: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class CalendarSnapshot:
    generated_at: str
    calendar_date: str
    timeline_start: str
    timeline_end: str
    today_info: TodayInfo = field(default_factory=TodayInfo)
    today_birthdays: list[Operator] = field(default_factory=list)
    upcoming_birthdays: list[BirthdayGroup] = field(default_factory=list)
    recent_operators: list[Operator] = field(default_factory=list)
    events: list[TimelineItem] = field(default_factory=list)
    gacha_pools: list[TimelineItem] = field(default_factory=list)
    long_term_events: list[TimelineItem] = field(default_factory=list)
    source_states: list[SourceState] = field(default_factory=list)
    schema_version: int = 1
    data_config_hash: str = ""
    refresh_quality: str = "fresh"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CalendarSnapshot":
        return cls(
            generated_at=data["generated_at"],
            calendar_date=data["calendar_date"],
            timeline_start=data["timeline_start"],
            timeline_end=data["timeline_end"],
            today_info=TodayInfo(**data.get("today_info", {})),
            today_birthdays=[Operator(**x) for x in data.get("today_birthdays", [])],
            upcoming_birthdays=[BirthdayGroup(x["month"], x["day"], [Operator(**op) for op in x.get("operators", [])]) for x in data.get("upcoming_birthdays", [])],
            recent_operators=[Operator(**x) for x in data.get("recent_operators", [])],
            events=[TimelineItem(**x) for x in data.get("events", [])],
            gacha_pools=[TimelineItem(**x) for x in data.get("gacha_pools", [])],
            long_term_events=[TimelineItem(**x) for x in data.get("long_term_events", [])],
            source_states=[SourceState(**x) for x in data.get("source_states", [])],
            schema_version=int(data.get("schema_version", 1) or 1),
            data_config_hash=str(data.get("data_config_hash", "") or ""),
            refresh_quality=str(data.get("refresh_quality", "fresh") or "fresh"),
        )


@lru_cache(maxsize=2048)
def parse_iso(value: str) -> datetime:
    """复用相同的不可变时间值；当前时间、时区转换和过期判断仍由调用方实时处理。"""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))
