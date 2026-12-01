from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

from tests.fakes import T0
from trader.domain import Bar
from trader.performance import evaluate, horizons_for


def bar(i: int, close: int, high: int | None = None, low: int | None = None) -> Bar:
    c = Decimal(close)
    return Bar(
        "005930",
        60,
        T0 + timedelta(minutes=i),
        c,
        Decimal(high or close),
        Decimal(low or close),
        c,
        Decimal(10),
    )


# ── 성과 ─────────────────────────────────────────────────────────────────


def test_horizons_include_session_close_only_before_it() -> None:
    hs = dict(horizons_for(T0, time(15, 30)))  # T0 = KST 09:30
    assert hs["5m"] == T0 + timedelta(minutes=5)
    assert hs["close"] == datetime(2026, 11, 26, 6, 30, tzinfo=UTC)
    late = datetime(2026, 11, 26, 6, 40, tzinfo=UTC)  # KST 15:40
    assert "close" not in dict(horizons_for(late, time(15, 30)))


def test_evaluate_buy_and_sell_directions() -> None:
    bars = [bar(0, 101, high=105, low=99), bar(1, 102, high=103, low=97)]
    buy = evaluate(Decimal(100), 1, bars)
    assert buy["status"] == "DONE"
    assert buy["return_pct"] == Decimal("0.02")
    assert buy["mfe_pct"] == Decimal("0.05") and buy["mae_pct"] == Decimal("-0.03")
    sell = evaluate(Decimal(100), -1, bars)
    assert sell["return_pct"] == Decimal("-0.02")  # 판 뒤에 올랐다 → 손해
    assert sell["mfe_pct"] == Decimal("0.03") and sell["mae_pct"] == Decimal("-0.05")
    assert evaluate(Decimal(100), 1, [])["status"] == "NO_DATA"
