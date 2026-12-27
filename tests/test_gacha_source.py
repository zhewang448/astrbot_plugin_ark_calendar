import asyncio
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from core.models import TimelineItem
from core.renderer import CalendarRenderer
from sources.gacha import GachaSource, parse_overview_time


CN_TZ = ZoneInfo("Asia/Shanghai")


def _characters():
    return {f"char_{index}": {"name": f"角色{index}"} for index in range(100)}


def _torappu_pool():
    return {
        "gachaPoolId": "NORM_76_0_3",
        "gachaRuleType": "NORMAL",
        "openTime": 1787040000,
        "endTime": 1788206399,
        "gachaPoolName": "适合多种场合的强力干员",
        "gachaPoolSummary": "结束于9月1日 03:59",
        "gachaPoolDetail": "-",
    }


def _legacy_pool(pool_id="NORM_76_0_3"):
    return {
        "pool": {
            pool_id: {
                "id": pool_id,
                "name": "未知卡池",
                "type": "NORMAL",
                "start": 1787040000,
                "end": 1788206399,
            }
        }
    }


class FakeHttp:
    def __init__(self, torappu, legacy):
        self.torappu = torappu
        self.legacy = legacy

    async def json(self, url):
        if url.endswith("gacha_table.json") and "torappu" in url:
            if isinstance(self.torappu, Exception):
                raise self.torappu
            return self.torappu
        if "pool_info.json" in url:
            if isinstance(self.legacy, Exception):
                raise self.legacy
            return self.legacy
        if "weedy" in url:
            return {"gachaPoolClient": [{"gachaPoolId": "NORM_76_0_3"}]}
        return _characters()


def test_torappu_pool_enters_timeline_without_legacy_record():
    source = GachaSource(FakeHttp({"gachaPoolClient": [_torappu_pool()]}, _legacy_pool("OLD_POOL")), "pool_info.json")
    start = datetime(2026, 8, 18, 0, 0, tzinfo=CN_TZ)
    end = datetime(2026, 9, 2, 0, 0, tzinfo=CN_TZ)

    pools = asyncio.run(source.pools(start, end, []))

    assert [pool["id"] for pool in pools] == ["NORM_76_0_3"]
    assert pools[0]["name"] == "未知卡池"
    assert pools[0]["type"] == "NORMAL"
    assert GachaSource.label(pools[0]["type"], pools[0]["name"]) == "未知卡池（NORMAL）"
    assert pools[0]["unpublished"] is True
    assert GachaSource.label("NORMAL", "", True) == "未公布"
    assert GachaSource.label("DOUBLE", "", True) == "未公布标准卡池"
    assert GachaSource.label("FESCLASSIC", "", True) == "未公布中坚甄选卡池"


def test_overview_can_confirm_joint_operation_name():
    source = GachaSource(FakeHttp({"gachaPoolClient": [_torappu_pool()]}, _legacy_pool("OLD_POOL")), "pool_info.json")
    start = datetime(2026, 8, 18, 0, 0, tzinfo=CN_TZ)
    end = datetime(2026, 9, 2, 0, 0, tzinfo=CN_TZ)
    overview = [{
        "name": "联合行动-第二十三期",
        "start": "2026-08-18 16:00",
        "end": "2026-09-01 03:59",
        "six": ["干员甲", "干员乙"],
        "image": "https://example.invalid/banner.jpg",
    }]

    pools = asyncio.run(source.pools(start, end, overview))

    assert pools[0]["name"] == "联合行动-第二十三期"
    assert GachaSource.label(pools[0]["type"], pools[0]["name"]) == "联合行动"
    assert pools[0]["six"] == ["干员甲", "干员乙"]


def test_formal_legacy_name_wins_over_prts_short_name():
    source = GachaSource(FakeHttp({"gachaPoolClient": [_torappu_pool()]}, {
        "pool": {
            "NORM_76_0_3": {
                "id": "NORM_76_0_3",
                "name": "联合行动-第二十三期",
                "type": "NORMAL",
                "start": 1787040000,
                "end": 1788206399,
            }
        }
    }), "pool_info.json")
    start = datetime(2026, 8, 18, 0, 0, tzinfo=CN_TZ)
    end = datetime(2026, 9, 2, 0, 0, tzinfo=CN_TZ)
    overview = [{
        "name": "联合行动23",
        "start": "2026-08-18 16:00",
        "end": "2026-09-01 03:59",
        "six": [],
        "image": "",
    }]

    pools = asyncio.run(source.pools(start, end, overview))

    assert pools[0]["name"] == "联合行动-第二十三期"


def test_formal_selection_name_wins_over_prts_short_name():
    source = GachaSource(FakeHttp({"gachaPoolClient": [_torappu_pool()]}, {
        "pool": {
            "NORM_76_0_3": {
                "id": "NORM_76_0_3",
                "name": "中坚甄选-第一十四期",
                "type": "FESCLASSIC",
                "start": 1787040000,
                "end": 1788206399,
            }
        }
    }), "pool_info.json")
    start = datetime(2026, 8, 18, 0, 0, tzinfo=CN_TZ)
    end = datetime(2026, 9, 2, 0, 0, tzinfo=CN_TZ)
    overview = [{
        "name": "甄选14",
        "start": "2026-08-18 16:00",
        "end": "2026-09-01 03:59",
        "six": [],
        "image": "",
    }]

    pools = asyncio.run(source.pools(start, end, overview))

    assert pools[0]["name"] == "中坚甄选-第一十四期"


def test_numeric_overview_name_does_not_replace_formal_name():
    source = GachaSource(FakeHttp({"gachaPoolClient": [_torappu_pool()]}, {
        "pool": {
            "NORM_76_0_3": {
                "id": "NORM_76_0_3",
                "name": "常驻标准寻访-第一百九十一期",
                "type": "NORMAL",
                "start": 1787040000,
                "end": 1788206399,
            }
        }
    }), "pool_info.json")
    start = datetime(2026, 8, 18, 0, 0, tzinfo=CN_TZ)
    end = datetime(2026, 9, 2, 0, 0, tzinfo=CN_TZ)
    overview = [{
        "name": "191",
        "start": "2026-08-18 16:00",
        "end": "2026-09-01 03:59",
        "six": [],
        "image": "https://example.invalid/banner.jpg",
    }]

    pools = asyncio.run(source.pools(start, end, overview))

    assert pools[0]["name"] == "常驻标准寻访-第一百九十一期"


@pytest.mark.parametrize(("pool_type", "period", "expected"), [
    ("DOUBLE", "196", "常驻标准寻访-第196期"),
    ("CLASSIC_DOUBLE", "76", "中坚寻访-第76期"),
    ("CLASSIC", "76", "中坚寻访-第76期"),
    ("FESCLASSIC", "76", "中坚甄选-第76期"),
])
def test_numeric_prts_period_name_is_recovered_from_pool_type(pool_type, period, expected):
    raw_pool = {**_torappu_pool(), "gachaRuleType": pool_type}
    overview = [{
        "name": period,
        "start": "2026-08-18 16:00",
        "end": "2026-09-01 03:59",
        "six": ["干员甲", "干员乙"],
        "image": "https://example.invalid/banner.jpg",
    }]
    source = GachaSource(FakeHttp({"gachaPoolClient": [raw_pool]}, RuntimeError("legacy source retired")))

    pools = asyncio.run(source.pools(
        datetime(2026, 8, 18, tzinfo=CN_TZ), datetime(2026, 9, 2, tzinfo=CN_TZ), overview,
    ))

    assert pools[0]["name"] == expected
    assert pools[0]["unpublished"] is False
    assert pools[0]["image"] == overview[0]["image"]
    assert pools[0]["six"] == overview[0]["six"]


def test_torappu_failure_falls_back_to_legacy_timeline():
    source = GachaSource(FakeHttp(RuntimeError("temporary"), _legacy_pool()), "pool_info.json")
    start = datetime(2026, 8, 18, 0, 0, tzinfo=CN_TZ)
    end = datetime(2026, 9, 2, 0, 0, tzinfo=CN_TZ)

    pools = asyncio.run(source.pools(start, end, []))

    assert [pool["id"] for pool in pools] == ["NORM_76_0_3"]
    assert source.last_source_states[0]["status"] == "fallback"


@pytest.mark.parametrize("url", ["", "   ", GachaSource.RETIRED_POOL_INFO_URL])
def test_disabled_legacy_source_is_not_requested_or_reported(url):
    class RecordingHttp(FakeHttp):
        def __init__(self):
            super().__init__({"gachaPoolClient": [_torappu_pool()]}, RuntimeError("HTTP 404"))
            self.urls = []

        async def json(self, url):
            self.urls.append(url)
            return await super().json(url)

    http = RecordingHttp()
    source = GachaSource(http, url)
    pools = asyncio.run(source.pools(
        datetime(2026, 8, 18, tzinfo=CN_TZ),
        datetime(2026, 9, 2, tzinfo=CN_TZ),
        [{"name": "联合行动23", "start": "2026-08-18 16:00", "end": "2026-09-01 03:59", "six": ["干员甲"]}],
    ))

    assert all(url and "pool_info.json" not in url for url in http.urls)
    assert pools[0]["name"] == "联合行动23"
    assert pools[0]["six"] == ["干员甲"]
    assert [state["name"] for state in source.last_source_states] == [
        "Torappu / gacha_table.json", "PRTS Gacha Server Data", "明日方舟角色数据",
    ]
    assert all(state["ok"] for state in source.last_source_states)


@pytest.mark.parametrize("torappu", [RuntimeError("Torappu offline"), {}])
def test_disabled_legacy_does_not_hide_timeline_failure(torappu):
    source = GachaSource(FakeHttp(torappu, _legacy_pool()))
    with pytest.raises((RuntimeError, ValueError)):
        asyncio.run(source.pools(
            datetime(2026, 8, 18, tzinfo=CN_TZ), datetime(2026, 9, 2, tzinfo=CN_TZ), [],
        ))
    assert source.last_source_states[0]["ok"] is False
    assert source.last_source_states[0]["status"] == "failed"


def test_custom_legacy_failure_is_still_reported():
    source = GachaSource(FakeHttp({"gachaPoolClient": [_torappu_pool()]}, RuntimeError("mirror offline")), "pool_info.json")
    pools = asyncio.run(source.pools(
        datetime(2026, 8, 18, tzinfo=CN_TZ), datetime(2026, 9, 2, tzinfo=CN_TZ), [],
    ))
    assert pools
    state = source.last_source_states[1]
    assert state["name"] == "ArknightsGachaData"
    assert state["ok"] is False
    assert state["message"] == "mirror offline"


def test_fesclassic_is_labeled_as_core_selection():
    assert GachaSource.label("FESCLASSIC") == "中坚甄选"


def _specified_six_pool(**changes):
    return {
        **_torappu_pool(),
        "gachaRuleType": "GACHAWITHSPECIFIED6",
        "dynMeta": {"charIdList": [f"char_{index}" for index in range(10)]},
        **changes,
    }


def _load_specified_six_pool(raw_pool, overview=None):
    source = GachaSource(FakeHttp({"gachaPoolClient": [raw_pool]}, {}))
    pools = asyncio.run(source.pools(
        datetime(2026, 8, 18, tzinfo=CN_TZ),
        datetime(2026, 9, 2, tzinfo=CN_TZ),
        overview or [],
    ))
    assert len(pools) == 1
    return pools[0]


@pytest.mark.parametrize("name", ["适合多种场合的强力干员", "", "123"])
@pytest.mark.parametrize("count", [6, 10])
def test_specified_six_pool_is_visible_with_placeholder_name(name, count):
    pool = _load_specified_six_pool(_specified_six_pool(
        gachaPoolName=name,
        dynMeta={"charIdList": [f"char_{index}" for index in range(count)]},
    ))

    assert pool["name"] == f"自选寻访（{count}选1）"
    assert pool["unpublished"] is False
    item = TimelineItem(
        id=pool["id"], name=pool["name"], category="gacha",
        item_type=GachaSource.label(pool["type"], pool["name"], pool["unpublished"]),
        start=pool["start"].isoformat(), end=pool["end"].isoformat(),
    )
    renderer = CalendarRenderer.__new__(CalendarRenderer)
    renderer.service = SimpleNamespace(show_unpublished_pools=lambda: False)
    assert renderer._visible_gacha_pools([item]) == [item]


@pytest.mark.parametrize("use_overview", [False, True])
def test_specified_six_pool_preserves_confirmed_name(use_overview):
    raw = _specified_six_pool() if use_overview else _specified_six_pool(gachaPoolName="正式名称")
    overview = [{
        "name": "PRTS正式名称", "start": "2026-08-18 16:00",
        "end": "2026-09-01 03:59", "six": [], "image": "",
    }] if use_overview else []
    pool = _load_specified_six_pool(raw, overview)

    assert pool["name"] == ("PRTS正式名称" if use_overview else "正式名称")
    assert pool["unpublished"] is False


@pytest.mark.parametrize("metadata", [None, {}, {"charIdList": []}, {"charIdList": "invalid"}, "invalid"])
def test_specified_six_pool_without_choices_stays_unpublished(metadata):
    pool = _load_specified_six_pool(_specified_six_pool(dynMeta=metadata))

    assert pool["name"] == "未知卡池"
    assert pool["unpublished"] is True
    assert GachaSource.label(pool["type"], pool["name"], True) == "未公布自选卡池"


@pytest.mark.parametrize("pool_type", ["NORMAL", "FUTURE_RULE"])
def test_other_placeholder_pools_are_not_confirmed_by_choices(pool_type):
    pool = _load_specified_six_pool(_specified_six_pool(gachaRuleType=pool_type))

    assert pool["name"] == "未知卡池"
    assert pool["unpublished"] is True


def test_specified_six_choices_resolve_character_names_without_normal_up():
    pool = _load_specified_six_pool(_specified_six_pool())
    assert pool["selectable"] == [f"角色{i}" for i in range(10)]
    assert not any(pool[key] for key in ("six", "five", "four", "weighted"))


def test_malformed_groups_and_undisplayed_ranks_do_not_hide_valid_up_names():
    normal = [None, {"charIdList": "bad"}, {"rarityRank": 2, "charIdList": ["low"]},
              {"rarityRank": 5, "charIdList": ["a", "b", "a", None, {}, "bad"]}]
    client = {"gachaPoolDetail": {"detailInfo": {
        "upCharInfo": {"perCharList": normal},
        "weightUpCharInfoList": [{"charIdList": ["b", "b", "c"]}],
    }}}
    characters = {"a": {"name": "甲"}, "b": {"name": "乙"}, "c": {"name": "丙"}, "bad": None}
    raw = {"gachaPoolClient": [None, {"gachaPoolDetail": None}, client]}
    assert GachaSource._up_char_ids(raw) == {"low", "a", "b", "c", "bad"}
    assert GachaSource._up_names(client, characters) == (["甲", "乙"], [], [], ["乙", "丙"])


@pytest.mark.parametrize("fallback", [False, True])
def test_pool_window_is_inclusive_and_excludes_account_specific_pools(fallback):
    start = datetime(2026, 8, 18, 4, tzinfo=CN_TZ)
    end = datetime(2026, 8, 19, 4, tzinfo=CN_TZ)
    lo, hi = int(start.timestamp()), int(end.timestamp())
    rows = [
        ("after", hi + 1, hi + 60, "NORMAL"),
        ("opens", hi, hi + 60, "NORMAL"),
        ("backflow", lo, hi, "BACKFLOW"),
        ("invalid", None, hi, "NORMAL"),
        ("closes", lo - 60, lo, "NORMAL"),
        ("before", lo - 60, lo - 1, "NORMAL"),
    ]
    if fallback:
        legacy = {"pool": {
            key: {"id": key, "start": left, "end": right, "type": kind}
            for key, left, right, kind in rows
        }}
        source = GachaSource(FakeHttp(RuntimeError("offline"), legacy), "pool_info.json")
    else:
        clients = [
            {"gachaPoolId": key, "openTime": left, "endTime": right, "gachaRuleType": kind}
            for key, left, right, kind in rows
        ]
        source = GachaSource(FakeHttp({"gachaPoolClient": clients}, {}))

    pools = asyncio.run(source.pools(start, end, []))
    assert [pool["id"] for pool in pools] == ["closes", "opens"]
    assert pools[0]["end"] == start and pools[1]["start"] == end


@pytest.mark.parametrize(("open_delta", "end_delta", "expected"), [
    (120, -120, "first"),
    (-120, 120, "first"),
    (121, 0, "fallback"),
    (0, -121, "fallback"),
    (0, 6 * 3600, "fallback"),
    (0, 6 * 3600 + 1, ""),
    (-24 * 3600, 6 * 3600 + 1, "fallback"),  # 起止日期均相同时允许更大的时差
])
def test_overview_time_match_precedes_name_fallback(open_delta, end_delta, expected):
    raw = _specified_six_pool(
        gachaPoolName="【测试】寻访",
        openTime=datetime(2026, 8, 18, 16, tzinfo=CN_TZ).timestamp() + open_delta,
        endTime=datetime(2026, 9, 1, 4, tzinfo=CN_TZ).timestamp() + end_delta,
    )
    exact = {"name": "其他名称", "start": "2026-08-18 16:00", "end": "2026-09-01 04:00"}
    pool = _load_specified_six_pool(raw, [
        {"start": "bad", "end": "2026-09-01 04:00"},
        {"name": "测试-寻访", "start": "2026-08-17 16:00", "end": "2026-09-01 04:00", "image": "fallback"},
        {**exact, "image": "first"},
        {**exact, "image": "second"},
    ])
    assert pool["image"] == expected
    assert pool["name"] == "【测试】寻访"


def test_cross_midnight_overview_keeps_source_order_and_does_not_cache_the_banner():
    raw = _specified_six_pool(
        gachaPoolName="跨日池", endTime=datetime(2026, 9, 1, 0, tzinfo=CN_TZ).timestamp()
    )
    row = {"start": "2026-08-18 16:00", "end": "2026-08-31 23:58", "image": "first"}
    overview = [row, {**row, "end": "2026-09-01 00:01", "image": "second"}, {"start": None}]
    assert _load_specified_six_pool(raw, overview)["image"] == "first"
    row["image"] = "updated"
    assert _load_specified_six_pool(raw, overview)["image"] == "updated"


def test_overview_dates_are_parsed_at_most_once_per_refresh(monkeypatch):
    class CountingDateTime(datetime):
        calls = 0

        @classmethod
        def strptime(cls, value, fmt):
            cls.calls += 1
            return datetime.strptime(value, fmt)

    parse_overview_time.cache_clear()
    monkeypatch.setattr("sources.gacha.datetime", CountingDateTime)
    clients = [{**_torappu_pool(), "gachaPoolId": f"NORM_{i}"} for i in range(12)]
    source = GachaSource(FakeHttp({"gachaPoolClient": clients}, {}))
    rows = [
        {"name": f"旧池{i}", "start": f"2026-07-01 16:{i:02d}", "end": f"2026-07-15 03:{i:02d}"}
        for i in range(39)
    ]
    rows.append({"name": "当期", "start": "2026-08-18 16:00", "end": "2026-09-01 03:59"})
    pools = asyncio.run(source.pools(
        datetime(2026, 8, 18, tzinfo=CN_TZ), datetime(2026, 9, 2, tzinfo=CN_TZ), rows,
    ))
    assert [pool["name"] for pool in pools] == ["当期"] * len(clients)
    assert CountingDateTime.calls <= 2 * len(rows)
