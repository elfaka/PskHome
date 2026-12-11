"""시장 폭 그림자 기록 (엔진, 하루 한 번) — 백테스트와 같은 계산·시점·실패 처리·엔진 연결. 네트워크·DB 없이."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

from trader.breadth import (
    BREADTH_KEY,
    Bar,
    BreadthRecorder,
    compute,
    parse_candles,
    rsi,
)
from trader.clock import KST
from trader.marketdata.stocksim_client import StockSimError
from trader.swing.backtest import Index
from trader.swing.breadth import market_breadth
from trader.swing.daily import Daily, _rsi


def weekdays(n: int, start: date = date(2026, 6, 1)) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def test_rsi_matches_the_backtest_definition() -> None:
    rng = np.random.default_rng(3)
    close = np.round(10000 * np.cumprod(1 + rng.normal(0, 0.02, 120)))
    expected = _rsi(close)[-1]
    got = rsi([Decimal(str(int(c))) for c in close])
    assert got is not None and float(got) == pytest.approx(expected, abs=1e-9)
    assert rsi([Decimal(1)] * 14) is None
    assert rsi([Decimal(i) for i in range(1, 30)]) == 100  # 내린 날이 없다


def test_parse_candles_drops_halted_and_bad_rows() -> None:
    rows = [
        {"time": "2026-11-27T00:00:00.000+09:00", "close": "100", "volume": "10"},
        {"time": "2026-11-28T00:00:00.000+09:00", "close": "101", "volume": "0"},  # 거래정지
        {"time": "bad", "close": "1", "volume": "1"},
        {"time": "2026-11-30T00:00:00.000+09:00", "close": "x", "volume": "1"},
        {"time": "2026-11-26T00:00:00.000+09:00", "close": "99", "volume": "5"},
    ]
    bars = parse_candles(rows)
    assert [b.day for b in bars] == [date(2026, 11, 26), date(2026, 11, 27)]


def test_compute_matches_the_backtest_market_breadth() -> None:
    rng = np.random.default_rng(5)
    days = weekdays(150)
    dint = np.array([int(d.strftime("%Y%m%d")) for d in days], dtype=np.int32)
    series: list[Daily] = []
    bars: dict[str, list[Bar]] = {}
    for i in range(80):
        close = np.round(5000 * np.cumprod(1 + rng.normal(-0.002 if i % 3 == 0 else 0.001, 0.025, len(days))))
        vol = np.round(rng.uniform(1000, 100000, len(days)))
        if i == 7:
            vol[-1] = 0  # 마지막 날 거래정지 — 그날 대상이 아니다
        series.append(Daily(f"S{i:02d}", dint, close, close, close, close, vol))
        bars[f"S{i:02d}"] = [
            Bar(d, Decimal(str(int(c))), Decimal(str(int(v))))
            for d, c, v in zip(days, close, vol, strict=True)
            if v > 0
        ]
    from trader.swing.daily import clean

    idx = Index(dint, np.ones(len(days)), np.ones(len(days)), np.ones(len(days), dtype=bool))
    expected = market_breadth([clean(s) for s in series], idx, universe_top=30, min_stocks=1)
    got = compute(bars, days[-1], top=30)
    assert got.total == expected.total[-1] and got.oversold == expected.oversold[-1]
    assert got.ratio is None or float(got.ratio) == pytest.approx(expected.ratio[-1])
    # 뒷날 봉은 쓰지 않는다: 하루 앞 날짜로 계산하면 그날까지만 본다
    earlier = compute(bars, days[-2], top=30)
    assert earlier.total == expected.total[-2] and earlier.oversold == expected.oversold[-2]


class FakeClient:
    def __init__(self, bars: dict[str, list[dict[str, Any]]], fail: set[str] = frozenset()) -> None:  # type: ignore[assignment]
        self.bars = bars
        self.fail = fail
        self.closed = False

    async def universe(self) -> list[dict[str, Any]]:
        return [{"symbol": s, "name": s, "securityType": "STOCK", "isCommonShare": True} for s in self.bars]

    async def history(
        self, symbol: str, before: str | None = None, *, index: bool = False, interval: str = "1m"
    ) -> tuple[list[dict[str, Any]], None]:
        assert interval == "1d"
        if symbol in self.fail:
            raise StockSimError("HTTP 503")
        return self.bars[symbol], None

    async def close(self) -> None:
        self.closed = True


def candles(days: list[date], falling: bool) -> list[dict[str, Any]]:
    price = 10000
    out = []
    for i, d in enumerate(days):
        price = price - 50 if falling and i > len(days) - 20 else price + 10
        out.append({"time": f"{d.isoformat()}T00:00:00.000+09:00", "close": str(price), "volume": "1000"})
    return out


def market(n_stocks: int, falling_share: float, days: list[date]) -> dict[str, list[dict[str, Any]]]:
    k = int(n_stocks * falling_share)
    return {f"{i:06d}": candles(days, falling=i < k) for i in range(n_stocks)}


def at_kst(d: date, hh: int, mm: int = 0) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=KST)


async def test_records_once_a_day_after_the_after_market_and_flags_a_signal() -> None:
    days = weekdays(90)
    today = days[-1]
    store = MagicMock()
    store.get_engine_state.return_value = None
    rec = BreadthRecorder(store, FakeClient(market(60, 0.4, days)))  # type: ignore[arg-type]
    assert not rec.due(at_kst(today, 15, 40))  # 애프터마켓 전
    assert rec.due(at_kst(today, 20, 30))
    assert not rec.due(at_kst(today + timedelta(days=(5 - today.weekday()) % 7 or 7), 21))  # 주말
    r = await rec.run(at_kst(today, 20, 31))
    assert r is not None and r.total == 60 and r.oversold == 24 and r.ratio == Decimal("0.4")
    key, doc = store.set_engine_state.call_args.args[:2]
    assert key == BREADTH_KEY and doc["checked"] == today.isoformat() and doc["latest"]["signal"] is True
    assert doc["history"][-1] == {"date": today.isoformat(), "oversold": 24, "total": 60, "ratio": "0.4000"}
    kind = store.record_risk_event.call_args.args[0]
    assert kind == "BREADTH_SIGNAL"
    assert not rec.due(at_kst(today, 21))  # 같은 날은 한 번만


async def test_no_signal_below_threshold_and_holiday_is_not_recorded() -> None:
    days = weekdays(90)
    store = MagicMock()
    store.get_engine_state.return_value = None
    rec = BreadthRecorder(store, FakeClient(market(60, 0.1, days)))  # type: ignore[arg-type]
    r = await rec.run(at_kst(days[-1], 20, 40))
    assert r is not None and r.ratio == Decimal("0.1")
    store.record_risk_event.assert_not_called()
    # 다음 평일이 휴장이면(그날 봉이 없다) 기록하지 않지만 다시 시도하지도 않는다
    holiday = days[-1] + timedelta(days=1 if days[-1].weekday() < 4 else 3)
    r2 = await rec.run(at_kst(holiday, 20, 40))
    assert r2 is not None and r2.ratio is None
    doc = store.set_engine_state.call_args.args[1]
    assert doc["checked"] == holiday.isoformat() and len(doc["history"]) == 1


async def test_too_many_failures_skip_the_day_and_errors_never_escape() -> None:
    days = weekdays(90)
    store = MagicMock()
    store.get_engine_state.return_value = None
    bars = market(60, 0.4, days)
    rec = BreadthRecorder(store, FakeClient(bars, fail=set(list(bars)[:5])))  # type: ignore[arg-type]
    assert await rec.run(at_kst(days[-1], 20, 40)) is None  # 5/60 > 5%
    store.set_engine_state.assert_not_called()
    assert not rec.due(at_kst(days[-1], 20, 41))  # 30분 뒤 다시

    class Broken(FakeClient):
        async def universe(self) -> list[dict[str, Any]]:
            raise RuntimeError("boom")

    rec2 = BreadthRecorder(store, Broken({}))  # type: ignore[arg-type]
    assert await rec2.run(at_kst(days[-1], 20, 40)) is None
    assert not rec2.running


async def test_engine_starts_the_recorder_as_its_own_task() -> None:
    from tests.test_engine_session import make_engine

    eng, _ = make_engine()
    calls: list[datetime] = []

    class Fake:
        def due(self, now: datetime) -> bool:
            return not calls

        async def run(self, now: datetime) -> None:
            await asyncio.sleep(0)
            calls.append(now)

        async def close(self) -> None:
            return None

    eng.breadth = Fake()  # type: ignore[assignment]
    eng._maybe_breadth()
    assert eng._breadth_task is not None
    await eng._breadth_task
    assert len(calls) == 1
    eng._maybe_breadth()  # due 가 False 면 띄우지 않는다
    assert len(calls) == 1


# ── 신호 뒤 성과 (069500 다음 날 시가 매수 → 5·40거래일 뒤 종가) ─────────────


def etf_bars(days: list[date]) -> list[Any]:
    from trader.voltarget import DayBar

    return [DayBar(d, Decimal(1000 + i * 10), Decimal(1000 + i * 10 + 5)) for i, d in enumerate(days)]


def test_outcomes_follow_validation_trade_and_keep_finished_ones() -> None:
    from trader.breadth import baseline, outcomes
    from trader.voltarget import Costs

    days = weekdays(60)
    etf = etf_bars(days)
    costs = Costs(buy=Decimal("0.001"), sell=Decimal("0.002"))
    history = [
        {"date": days[2].isoformat(), "ratio": "0.3500"},
        {"date": days[3].isoformat(), "ratio": "0.2000"},  # 기준 미만 — 신호 아님
        {"date": days[30].isoformat(), "ratio": "0.3000"},  # 40일은 아직
    ]
    out = outcomes(history, etf, costs)
    assert [o["date"] for o in out] == [days[2].isoformat(), days[30].isoformat()]
    first = out[0]
    assert first["entry_date"] == days[3].isoformat() and first["entry"] == "1030"
    want5 = etf[7].close * (1 - costs.sell) / (etf[3].open * (1 + costs.buy)) - 1
    assert first["r5"] == {
        "status": "DONE",
        "exit_date": days[7].isoformat(),
        "ret": format(want5.quantize(Decimal("0.000001")), "f"),
    }
    assert first["r40"]["status"] == "DONE" and first["r40"]["exit_date"] == days[42].isoformat()
    assert out[1]["r5"]["status"] == "DONE" and out[1]["r40"] == {"status": "PENDING"}
    # 다 끝난 것은 ETF 페이지에서 밀려나도 이전 값 그대로, 안 끝난 것은 데이터가 없으면 NO_DATA 가 아니라 이전 값 유지
    later = outcomes(history, etf[40:], costs, prev=out)
    assert later[0] == first
    assert later[1]["r40"]["status"] in ("PENDING", "DONE")
    base = baseline(etf, days[2], costs)
    assert base["r5"]["n"] == len([i for i in range(2, 60) if i + 5 < 60])
    assert base["r40"]["n"] == len([i for i in range(2, 60) if i + 40 < 60])


async def test_recorder_saves_outcomes_with_engine_costs() -> None:
    from trader.voltarget import Costs

    days = weekdays(90)
    etf_candles = [
        {
            "time": f"{d.isoformat()}T00:00:00.000+09:00",
            "open": str(1000 + i),
            "close": str(1001 + i),
            "volume": "5",
        }
        for i, d in enumerate(days)
    ]

    class WithEtf(FakeClient):
        async def history(
            self, symbol: str, before: str | None = None, *, index: bool = False, interval: str = "1m"
        ) -> tuple[list[dict[str, Any]], None]:
            if symbol == "069500":
                return etf_candles, None
            return await super().history(symbol, before, index=index, interval=interval)

    store = MagicMock()
    prev_day = days[-46].isoformat()
    store.get_engine_state.return_value = {
        "history": [{"date": prev_day, "oversold": 20, "total": 60, "ratio": "0.3333"}]
    }
    rec = BreadthRecorder(store, WithEtf(market(60, 0.4, days)), costs=lambda: Costs(Decimal(0), Decimal(0)))  # type: ignore[arg-type]
    await rec.run(at_kst(days[-1], 20, 40))
    doc = store.set_engine_state.call_args.args[1]
    assert doc["holds"] == [5, 40]
    by = {o["date"]: o for o in doc["outcomes"]}
    assert by[prev_day]["r5"]["status"] == "DONE" and by[prev_day]["r40"]["status"] == "DONE"
    assert by[days[-1].isoformat()]["r5"] == {"status": "PENDING"}  # 오늘 신호
    assert doc["baseline"]["r5"]["n"] > 0
