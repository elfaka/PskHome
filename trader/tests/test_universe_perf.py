"""종목 선정 효과 측정 (보완 B): 첫 선정 · 정규장 첫→마지막 체결 · 069500 기준 · 날짜 단위 통계."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

from trader.clock import KST
from trader.universe_perf import (
    UNIVERSE_PERF_KEY,
    UniversePerfRecorder,
    day_record,
    first_selections,
    session_bars,
    stats,
)

D1, D2 = date(2026, 12, 9), date(2026, 12, 10)


def kst(d: date, hh: int, mm: int = 0) -> datetime:
    return datetime.combine(d, time(hh, mm), KST)


def candle(d: date, hh: int, mm: int, o: int, c: int) -> dict[str, Any]:
    return {
        "time": kst(d, hh, mm).isoformat(),
        "open": str(o),
        "close": str(c),
        "high": str(c),
        "low": str(o),
        "volume": "1",
    }


def test_first_selection_of_each_day_wins() -> None:
    ev = [
        (kst(D1, 8, 50), {"date": D1.isoformat(), "symbols": ["A", "B"]}),
        (kst(D1, 11, 0), {"date": D1.isoformat(), "symbols": ["C"]}),  # 장중 재선정은 보지 않는다
        (kst(D2, 8, 50), {"symbols": ["D"]}),  # date 가 없으면 시각의 KST 거래일
        (kst(D2, 9, 0), {"date": "bad"}),
    ]
    assert first_selections(ev) == {D1: ["A", "B"], D2: ["D"]}


def test_session_bars_use_regular_session_only() -> None:
    cs = [
        candle(D1, 8, 30, 90, 91),  # 프리마켓
        candle(D1, 9, 0, 100, 101),
        candle(D1, 12, 0, 105, 106),
        candle(D1, 15, 19, 110, 112),
        candle(D1, 15, 30, 120, 121),  # 종가 단일가 — 빼다
        candle(D2, 9, 0, 200, 201),
        candle(D2, 15, 0, 210, 220),
    ]
    assert session_bars(reversed(cs)) == {D1: (Decimal(100), Decimal(112)), D2: (Decimal(200), Decimal(220))}


def test_day_record_excess_and_late_or_missing_quotes() -> None:
    ok = (kst(D1, 9, 0), Decimal(100), kst(D1, 15, 19), Decimal(110))
    late = (kst(D1, 10, 0), Decimal(100), kst(D1, 15, 19), Decimal(200))  # 엔진이 늦게 떴다 → 뺀다
    rec = day_record(
        D1,
        ["A", "B", "C"],
        {"A": ok, "B": late, "C": (kst(D1, 9, 1), Decimal(50), kst(D1, 15, 1), Decimal(45))},
        (Decimal(1000), Decimal(1010)),
    )
    assert rec["status"] == "OK" and rec["n"] == 2
    assert [s["ret"] for s in rec["symbols"]] == ["0.100000", None, "-0.100000"]
    assert rec["avg"] == "0.000000" and rec["bench"] == "0.010000" and rec["excess"] == "-0.010000"
    half = day_record(D1, ["A", "B", "C"], {"A": ok, "B": None, "C": None}, (Decimal(1), Decimal(1)))
    assert half["status"] == "NO_DATA"
    assert day_record(D1, ["A"], {"A": ok}, None)["status"] == "NO_DATA"


def test_stats_are_per_day() -> None:
    days = [
        {"status": "OK", "avg": "0.01", "bench": "0", "excess": "0.01"},
        {"status": "OK", "avg": "0.03", "bench": "0", "excess": "0.03"},
        {"status": "NO_DATA"},
    ]
    s = stats(days)
    assert s["days"] == 2 and s["avg_excess"] == "0.020000" and s["win_rate"] == "1.0000"
    assert s["sd"] == format((Decimal("0.0002")).sqrt().quantize(Decimal("0.000001")), "f")
    assert Decimal(s["t"]) == (Decimal("0.02") / (Decimal("0.0002").sqrt() / Decimal(2).sqrt())).quantize(
        Decimal("0.0001")
    )
    assert stats([])["days"] == 0 and stats([days[0]])["t"] is None


class Client:
    def __init__(self, pages: list[list[dict[str, Any]]]) -> None:
        self.pages, self.calls = pages, 0

    async def history(
        self, symbol: str, before: str | None = None, *, index: bool = False, interval: str = "1m"
    ) -> tuple[list[dict[str, Any]], str | None]:
        assert symbol == "069500" and interval == "1m"
        page = self.pages[self.calls]
        self.calls += 1
        return page, ("x" if self.calls < len(self.pages) else None)

    async def close(self) -> None:
        return None


async def test_recorder_fills_missing_days_once_and_pages_back_to_oldest() -> None:
    store = MagicMock()
    store.get_engine_state.return_value = {
        "days": [{"date": "2026-12-08", "status": "OK", "avg": "0.02", "bench": "0.01", "excess": "0.01"}]
    }
    store.universe_selections.return_value = [
        (kst(date(2026, 12, 8), 8, 50), {"date": "2026-12-08", "symbols": ["A"]}),
        (kst(D1, 8, 50), {"date": D1.isoformat(), "symbols": ["A", "B"]}),
        (kst(D2, 8, 50), {"date": D2.isoformat(), "symbols": ["A"]}),
    ]

    def prices(sym: str, start: datetime, end: datetime) -> Any:
        d = start.astimezone(KST).date()
        assert start == kst(d, 9) and end == kst(d, 15, 30)
        return (kst(d, 9), Decimal(100), kst(d, 15, 19), Decimal(102))

    store.session_prices.side_effect = prices
    # 최신 페이지(D2)부터, 다음 페이지(D1 의 앞부분까지) — D1 이 다 들어오면 멈춘다
    client = Client(
        [
            [candle(D2, 9, 0, 1000, 1000), candle(D2, 15, 19, 1000, 1010)],
            [candle(D1, 9, 0, 1000, 1000), candle(D1, 15, 19, 1000, 990)],
            [candle(D1 - timedelta(days=1), 9, 0, 1, 1)],
            [candle(date(2026, 12, 1), 9, 0, 1, 1)],
        ]
    )
    rec = UniversePerfRecorder(store, client)  # type: ignore[arg-type]
    now = kst(D2, 15, 50).astimezone(UTC)
    assert not rec.due(kst(D2, 15, 40))
    assert rec.due(now)
    doc = await rec.run(now)
    assert doc is not None and client.calls == 3  # D1 보다 앞선 날이 보이면 멈춘다
    key, saved = store.set_engine_state.call_args.args[:2]
    assert key == UNIVERSE_PERF_KEY and saved["checked"] == D2.isoformat()
    by = {d["date"]: d for d in saved["days"]}
    assert set(by) == {"2026-12-08", D1.isoformat(), D2.isoformat()}  # 이미 있던 날은 다시 계산하지 않는다
    assert by[D1.isoformat()]["excess"] == "0.030000" and by[D2.isoformat()]["excess"] == "0.010000"
    assert saved["stats"]["days"] == 3
    assert not rec.due(now + timedelta(hours=1))


async def test_recorder_failure_is_swallowed() -> None:
    store = MagicMock()
    store.get_engine_state.return_value = None
    store.universe_selections.side_effect = RuntimeError("db down")
    rec = UniversePerfRecorder(store, Client([]))  # type: ignore[arg-type]
    assert await rec.run(kst(D2, 16).astimezone(UTC)) is None
    assert not rec.running
    store.set_engine_state.assert_not_called()
