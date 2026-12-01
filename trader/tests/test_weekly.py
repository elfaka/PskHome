"""주간 목표 비중 전략·리밸런싱 계산 (MySQL 없이).

- C2·C1·C3 가 검증 코드(research/crypto.py)와 같은 목표 비중을 내는지
- 일봉 확인(판단일 봉·연속성), 주 계산(KST 09:00 거래일 기준 월요일), 칸 안 수량 계산·밴드
"""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import numpy as np
import pytest

from trader.clock import KST
from trader.domain import Bar
from trader.market import day_start, trade_date
from trader.rebalance import daily_closes, decision_day, plan, week_monday
from trader.research.crypto import momentum_weight, trend_weight, vol_weight
from trader.strategy.weekly import BAND, Momentum28, Trend200, VolTarget

MONDAY = date(2026, 11, 30)
SUNDAY = MONDAY - timedelta(days=1)


def series(n: int, seed: int = 1, start: int = 100_000_000) -> list[Decimal]:
    rng = random.Random(seed)
    out, p = [], start
    for _ in range(n):
        p = max(1_000, int(p * (1 + rng.gauss(0, 0.03))))
        out.append(Decimal(p))
    return out


def daily_bars(closes: list[Decimal], last: date = SUNDAY, sym: str = "KRW-BTC") -> list[Bar]:
    first = last - timedelta(days=len(closes) - 1)
    return [
        Bar(sym, 86400, day_start(first + timedelta(days=i)), c, c, c, c, Decimal(1))
        for i, c in enumerate(closes)
    ]


# ── 검증 코드와 같은 값 ─────────────────────────────────────────────


@pytest.mark.parametrize("seed", range(20))
def test_c2_matches_research_momentum(seed: int) -> None:
    closes = series(60, seed)
    expected = momentum_weight(np.array([float(c) for c in closes]))
    for end in range(29, 61):
        t = Momentum28().target(closes[:end])
        assert t.weight is not None
        assert float(t.weight) == expected[end - 1], (seed, end)


def test_c2_needs_29_closes_and_reports_inputs() -> None:
    c2 = Momentum28()
    assert c2.need_days == 29
    assert c2.target(series(28)).weight is None
    up = [Decimal(100)] * 28 + [Decimal(101)]
    t = c2.target(up)
    assert t.weight == 1 and t.inputs["close_28d_ago"] == 100 and t.inputs["return_28d"] == Decimal("0.01")
    flat = [Decimal(100)] * 29  # 수익률 0 은 현금 (검증 규칙: > 0 만 보유)
    assert c2.target(flat).weight == 0


@pytest.mark.parametrize("seed", range(5))
def test_c1_c3_match_research(seed: int) -> None:
    closes = series(420, seed)
    arr = np.array([float(c) for c in closes])
    c1 = Trend200().target(closes[-200:])
    assert c1.weight is not None and float(c1.weight) == trend_weight(arr)[-1]
    c3 = VolTarget().target(closes[-385:])
    expected = vol_weight(arr[-385:])[-1]
    assert c3.weight is not None and abs(float(c3.weight) - expected) < 1e-4
    assert VolTarget().target(closes[-384:]).weight is None


# ── 주·일봉 ──────────────────────────────────────────────────────────


def test_week_is_named_by_monday_trade_date() -> None:
    mon_0901 = datetime(2026, 11, 30, 9, 1, tzinfo=KST)
    mon_0859 = datetime(2026, 11, 30, 8, 59, tzinfo=KST)  # 아직 일요일 거래일 → 지난주
    sun_2300 = datetime(2026, 12, 6, 23, 0, tzinfo=KST)
    assert week_monday(trade_date(mon_0901.astimezone(UTC))) == MONDAY
    assert week_monday(trade_date(mon_0859.astimezone(UTC))) == MONDAY - timedelta(days=7)
    assert week_monday(trade_date(sun_2300.astimezone(UTC))) == MONDAY
    assert decision_day(MONDAY) == SUNDAY


def test_daily_closes_uses_sunday_bar_and_ignores_later_bars() -> None:
    closes = series(40)
    bars = daily_bars(closes) + daily_bars([Decimal(1), Decimal(2)], last=MONDAY + timedelta(days=1))
    got, why = daily_closes(bars, MONDAY, 29)
    assert why == "ok" and got == closes[-29:]


def test_daily_closes_rejects_missing_sunday_gap_and_short_history() -> None:
    closes = series(40)
    got, why = daily_closes(daily_bars(closes, last=SUNDAY - timedelta(days=1)), MONDAY, 29)
    assert got is None and "판단일" in why
    bars = daily_bars(closes)
    del bars[-5]
    got, why = daily_closes(bars, MONDAY, 29)
    assert got is None and "이어지지" in why
    # 이어지지만 짧으면 있는 만큼 (전략이 판단할 수 없음으로 기록한다)
    got, why = daily_closes(daily_bars(closes[-10:]), MONDAY, 29)
    assert got == closes[-10:] and "부족" in why
    assert Momentum28().target(got).weight is None


# ── 수량 ─────────────────────────────────────────────────────────────

EQ = Decimal(10_000_000)
HALF = Decimal("0.5")


def p(**kw: object) -> object:
    base: dict[str, object] = {
        "target": Decimal(1),
        "held": Decimal(0),
        "price": Decimal(100_000_000),
        "buy_ref": Decimal(100_050_000),
        "equity": EQ,
        "allocation": HALF,
        "commission_buy": Decimal("0.0005"),
        "band": BAND,
    }
    base.update(kw)
    return plan(**base)  # type: ignore[arg-type]


def test_buy_fills_slot_without_exceeding_it() -> None:
    r = p()
    assert r.action == "BUY" and r.qty is not None  # type: ignore[attr-defined]
    cost = r.qty * Decimal(100_050_000) * Decimal("1.0005")  # type: ignore[attr-defined]
    assert cost <= EQ * HALF
    assert cost > EQ * HALF * Decimal("0.999")


def test_inside_band_holds_and_target_zero_sells_everything() -> None:
    # 칸 500만원 중 460만원 보유 (92%) → 목표 100% 와 8%p 차이 — 밴드 안
    held = Decimal("0.046")
    assert p(held=held).action == "HOLD"  # type: ignore[attr-defined]
    r = p(target=Decimal(0), held=held)
    assert r.action == "SELL" and r.qty == held  # type: ignore[attr-defined]
    # 보유 없음 + 목표 0 → 할 일 없음
    assert p(target=Decimal(0)).action == "HOLD"  # type: ignore[attr-defined]


def test_dust_is_not_traded() -> None:
    dust = Decimal("0.00004")  # 4,000원 — 최소 주문 금액 미만
    r = p(target=Decimal(0), held=dust, equity=Decimal(8_000))
    assert r.action == "HOLD"  # type: ignore[attr-defined]
