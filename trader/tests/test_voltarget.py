"""변동성 타깃 그림자 기록 — 검증 코드(numpy)와 같은 계산인지, 주말 판단·참고/실제 구간·이벤트 (네트워크·DB 없이)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
import pytest

from trader.swing import voltarget as research
from trader.swing.costs import LabelParams
from trader.swing.daily import Daily
from trader.voltarget import (
    VOLTARGET_KEY,
    Costs,
    DayBar,
    VolTargetRecorder,
    build_doc,
    parse_day_bars,
    realized_vol,
    simulate,
    target_weights,
    week_ends,
)

COMMISSION, SLIP_BPS = Decimal("0.00015"), Decimal(10)
COSTS = Costs(buy=COMMISSION + SLIP_BPS / 10000, sell=COMMISSION + SLIP_BPS / 10000)
P = LabelParams(
    commission_buy=COMMISSION, commission_sell=COMMISSION, sell_tax=Decimal(0), slippage_bps=SLIP_BPS
)


def weekdays(n: int, start: date = date(2024, 1, 1)) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def series(n: int = 700, seed: int = 3) -> list[DayBar]:
    rng = np.random.default_rng(seed)
    # 변동성이 바뀌는 구간을 넣어 비중이 50~100% 사이를 오가게 한다
    sigma = np.where((np.arange(n) // 120) % 2 == 0, 0.008, 0.025)
    close = 30000 * np.cumprod(1 + rng.normal(0.0003, sigma))
    opens = np.concatenate([[close[0]], close[:-1] * (1 + rng.normal(0, 0.002, n - 1))])
    return [
        DayBar(d, Decimal(f"{o:.2f}"), Decimal(f"{c:.2f}"))
        for d, o, c in zip(weekdays(n), opens, close, strict=True)
    ]


def to_daily(bars: list[DayBar]) -> Daily:
    o = np.array([float(b.open) for b in bars])
    c = np.array([float(b.close) for b in bars])
    dates = np.array([int(b.day.strftime("%Y%m%d")) for b in bars], dtype=np.int32)
    return Daily("069500", dates, o, np.maximum(o, c), np.minimum(o, c), c, np.full(len(bars), 1e6))


def test_same_weights_and_account_as_research_code() -> None:
    bars = series()
    d = to_daily(bars)
    ours = target_weights([b.close for b in bars])
    theirs = research.target_weight(d.close)
    for a, b in zip(ours, theirs, strict=True):
        if a is None:
            assert np.isnan(b)
        else:
            assert float(a) == pytest.approx(b, rel=1e-9)
    vol = realized_vol([b.close for b in bars])
    assert float(vol[100] or 0) == pytest.approx(research.realized_vol(d.close)[100], rel=1e-9)
    assert week_ends([b.day for b in bars]) == list(research.week_ends(d.date))

    sim = simulate(bars, COSTS)
    ref = research.simulate(d, P, float(SLIP_BPS))
    assert sim is not None and sim.trades == ref.trades
    assert [p.day for p in sim.points] == [
        date(int(x) // 10000, int(x) // 100 % 100, int(x) % 100) for x in ref.dates
    ]
    for p, v, w in zip(sim.points, ref.value, ref.weight, strict=True):
        assert float(p.value) == pytest.approx(v, rel=1e-9)
        assert float(p.weight) == pytest.approx(w, rel=1e-9, abs=1e-12)
    assert sim.trades > 1  # 비중이 실제로 오간다


def test_last_bar_is_week_end_from_friday_evening() -> None:
    thu, fri = date(2026, 12, 10), date(2026, 12, 11)
    kst = timedelta(hours=9)
    # 목요일 밤: 그 주가 아직 안 끝났다
    assert week_ends([thu], datetime(2026, 12, 10, 21, 0, tzinfo=UTC) - kst) == [False]
    # 금요일 밤: 금요일 봉이 그 주 마지막
    assert week_ends([thu, fri], datetime(2026, 12, 11, 21, 0, tzinfo=UTC) - kst) == [False, True]
    # 금요일이 휴일이면 목요일 봉이 마지막 — 금요일 밤 실행 때 안다
    assert week_ends([thu], datetime(2026, 12, 11, 21, 0, tzinfo=UTC) - kst) == [True]
    # 다음 주에 처음 실행돼도 지난 주 마지막 봉을 주말로 본다
    assert week_ends([fri], datetime(2026, 12, 14, 21, 0, tzinfo=UTC) - kst) == [True]


def test_doc_splits_reference_and_live_and_reports_pending() -> None:
    bars = series()
    now = datetime.combine(bars[-1].day + timedelta(days=1), datetime.min.time(), UTC)
    started = bars[-60].day
    built = build_doc(bars, COSTS, now, started)
    assert built is not None
    doc, pending = built
    assert doc["started"] == started.isoformat() and doc["data_through"] == bars[-1].day.isoformat()
    # 약 1년 참고 구간 + 그림자 기록
    first = date.fromisoformat(doc["series"][0]["date"])
    assert timedelta(days=340) < bars[-1].day - first < timedelta(days=380)
    ref, live = doc["stats"]["reference"], doc["stats"]["live"]
    assert ref["to"] == started.isoformat() and live["from"] == started.isoformat()
    assert Decimal(live["mdd"]) <= 0 and Decimal(live["hold_mdd"]) <= 0
    assert Decimal("0.5") <= Decimal(doc["latest"]["weight"]) <= 1
    assert (pending is None) == (doc["pending"] is None)
    assert all(Decimal("0.5") <= Decimal(r["target"]) <= 1 for r in doc["rebalances"])


def test_too_little_history_gives_nothing() -> None:
    bars = series(200)
    assert simulate(bars, COSTS) is None
    assert build_doc(bars, COSTS, datetime(2026, 12, 11, 12, tzinfo=UTC), bars[-1].day) is None


def test_parse_day_bars_drops_bad_rows_and_halts() -> None:
    rows = [
        {"time": "2026-12-09T00:00:00+09:00", "open": "100", "close": "101", "volume": "10"},
        {"time": "2026-12-10T00:00:00+09:00", "open": "101", "close": "102", "volume": "0"},  # 거래정지
        {"time": "bad", "open": "1", "close": "1", "volume": "1"},
        {"time": "2026-12-08T00:00:00+09:00", "open": "99", "close": "100", "volume": "5"},
    ]
    assert [b.day for b in parse_day_bars(rows)] == [date(2026, 12, 8), date(2026, 12, 9)]


class FakeStore:
    def __init__(self) -> None:
        self.state: dict[str, Any] = {}
        self.events: list[tuple[str, dict[str, Any]]] = []

    def get_engine_state(self, key: str) -> dict[str, Any] | None:
        return self.state.get(key)

    def set_engine_state(self, key: str, value: dict[str, Any], now: datetime, by: str) -> None:
        self.state[key] = value

    def record_risk_event(self, kind: str, now: datetime, **kw: Any) -> None:
        self.events.append((kind, kw.get("detail") or {}))


class FakeClient:
    def __init__(self, bars: list[DayBar]) -> None:
        self.bars = bars
        self.calls = 0

    async def history(
        self, symbol: str, before: str | None = None, *, index: bool = False, interval: str = "1m"
    ):  # type: ignore[no-untyped-def]
        assert symbol == "069500" and interval == "1d" and not index
        self.calls += 1
        rows = [
            {
                "time": f"{b.day.isoformat()}T00:00:00+09:00",
                "open": str(b.open),
                "close": str(b.close),
                "volume": "1",
            }
            for b in self.bars
        ]
        end = len(rows) if before is None else int(before)
        page, start = rows[max(0, end - 200) : end], max(0, end - 200)
        return page, (str(start) if start > 0 else None)

    async def close(self) -> None:
        return None


async def test_recorder_runs_once_a_day_and_records_new_decisions_once() -> None:
    bars = series(560)
    store, client = FakeStore(), FakeClient(bars)
    rec = VolTargetRecorder(store, client, lambda: COSTS)  # type: ignore[arg-type]
    friday = next(b.day for b in reversed(bars) if b.day.weekday() == 4)
    client.bars = [b for b in bars if b.day <= friday]
    now = datetime.combine(friday, datetime.min.time(), UTC) + timedelta(hours=12)  # KST 21:00
    assert rec.due(now - timedelta(hours=4)) is False  # KST 17:00 — 아직
    assert rec.due(now)
    doc = await rec.run(now)
    assert doc is not None and client.calls == 3  # 3페이지
    assert store.state[VOLTARGET_KEY]["checked"] == friday.isoformat()
    assert store.state[VOLTARGET_KEY]["latest"]["week_end"] is True
    assert rec.due(now + timedelta(minutes=5)) is False  # 같은 날은 한 번
    n = len(store.events)
    assert all(kind == "VOLTARGET_REBALANCE" for kind, _ in store.events)
    assert n == (1 if doc["pending"] else 0)
    # 다시 계산해도 같은 결정은 이벤트를 다시 남기지 않는다
    rec.doc["checked"] = None
    await rec.run(now + timedelta(minutes=10))
    assert len(store.events) == n
    # 그림자 시작일은 처음 실행한 날로 고정된다
    assert store.state[VOLTARGET_KEY]["started"] == friday.isoformat()


async def test_recorder_failure_is_swallowed() -> None:
    class Broken(FakeClient):
        async def history(self, *a: Any, **k: Any):  # type: ignore[no-untyped-def]
            raise RuntimeError("boom")

    rec = VolTargetRecorder(FakeStore(), Broken([]), lambda: COSTS)  # type: ignore[arg-type]
    assert await rec.run(datetime(2026, 12, 11, 12, tzinfo=UTC)) is None
    assert rec.due(datetime(2026, 12, 11, 12, 5, tzinfo=UTC)) is False  # 30분 뒤 다시
