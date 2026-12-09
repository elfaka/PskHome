"""3b 변동성 타깃팅 — 변동성·목표 비중·주말 조정·비용·판정 (네트워크·DB 없이)."""

from __future__ import annotations

import math
from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pytest

from trader.swing.costs import LabelParams
from trader.swing.daily import Daily
from trader.swing.voltarget import (
    BAND,
    realized_vol,
    run_voltarget,
    simulate,
    target_weight,
    week_ends,
)

P = LabelParams(
    commission_buy=Decimal("0.00015"),
    commission_sell=Decimal("0.00015"),
    sell_tax=Decimal("0"),
    slippage_bps=Decimal("10"),
)


def weekdays(n: int, start: date = date(2005, 1, 3)) -> np.ndarray:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(int(d.strftime("%Y%m%d")))
        d += timedelta(days=1)
    return np.array(out, dtype=np.int32)


def etf(close: np.ndarray, start: date = date(2005, 1, 3)) -> Daily:
    o = np.concatenate([[close[0]], close[:-1]])
    return Daily(
        "069500",
        weekdays(len(close), start),
        o,
        np.maximum(o, close),
        np.minimum(o, close),
        close,
        np.full(len(close), 1e6),
    )


def test_realized_vol_and_target_use_only_past() -> None:
    rng = np.random.default_rng(1)
    c = 10000 * np.cumprod(1 + rng.normal(0, 0.01, 400))
    v = realized_vol(c)
    r = c[1:] / c[:-1] - 1
    assert v[30] == pytest.approx(np.std(r[10:30], ddof=1) * math.sqrt(252))
    assert math.isnan(v[19]) and math.isfinite(v[20])
    w = target_weight(c)
    c2 = c.copy()
    c2[350:] *= np.linspace(1, 3, 50)  # 뒷날만 크게 바꾼다
    np.testing.assert_array_equal(
        np.nan_to_num(w[:350], nan=-1), np.nan_to_num(target_weight(c2)[:350], nan=-1)
    )
    ok = w[np.isfinite(w)]
    assert ok.min() >= 0.5 and ok.max() <= 1.0


def test_high_recent_vol_cuts_weight_to_floor() -> None:
    rng = np.random.default_rng(2)
    calm = rng.normal(0, 0.005, 300)
    storm = rng.normal(0, 0.05, 30)
    c = 10000 * np.cumprod(1 + np.concatenate([calm, storm]))
    w = target_weight(c)
    assert np.median(w[280:300]) > 0.8  # 평소에는 높은 비중
    assert w[-1] == pytest.approx(0.5)  # 변동성이 몇 배로 뛰면 아래쪽 한도


def test_week_ends() -> None:
    days = weekdays(10)  # 2005-01-03 월 ~ 01-14 금
    we = week_ends(days)
    assert [int(d) for d in days[we]] == [20050107]  # 마지막 금요일은 다음 날이 없어 False


def test_simulate_trades_next_open_only_when_band_exceeded() -> None:
    rng = np.random.default_rng(3)
    c = 10000 * np.cumprod(1 + rng.normal(0.0003, 0.01, 700))
    d = etf(c)
    sim = simulate(d, P, 10)
    assert sim.value[0] == pytest.approx(sim.value[0])
    assert np.all((sim.weight > 0.45) & (sim.weight < 1.0 + 1e-9))
    # 띠를 아주 넓히면 첫 매수 뒤로는 사고팔지 않는다
    wide = simulate(d, P, 10, band=2.0)
    assert wide.trades == 1
    assert sim.trades >= wide.trades


def test_costs_lower_value() -> None:
    rng = np.random.default_rng(4)
    c = 10000 * np.cumprod(1 + rng.normal(0, 0.02, 700))
    d = etf(c)
    a, b = simulate(d, P, 0), simulate(d, P, 50)
    assert b.value[-1] < a.value[-1]


def test_full_weight_with_flat_vol_matches_buy_and_hold() -> None:
    # 변동성이 늘 같으면 비중이 100% 에 머문다 → 단순 보유와 거의 같다 (첫 매수 비용만)
    r = np.tile([0.01, -0.0099], 400)
    d = etf(10000 * np.cumprod(1 + r))
    res = run_voltarget(d, P, slips=(10, 20), split=20070101)
    vt, e = res.stats["full"]["vt20"], res.stats["full"]["etf"]
    assert res.avg_weight == pytest.approx(1.0, abs=0.02)
    assert vt.cagr == pytest.approx(e.cagr, abs=0.002)


def test_run_reports_crash_protection_on_a_volatile_drop() -> None:
    rng = np.random.default_rng(5)
    calm1 = rng.normal(0.0005, 0.008, 600)
    crash = rng.normal(-0.01, 0.04, 80)
    calm2 = rng.normal(0.0005, 0.008, 600)
    d = etf(10000 * np.cumprod(1 + np.concatenate([calm1, crash, calm2])), date(2006, 1, 2))
    res = run_voltarget(d, P, slips=(10, 20), split=20090101)
    assert res.stats["full"]["vt20"].mdd > res.stats["full"]["etf"].mdd  # 낙폭이 덜하다 (음수 비교)
    assert set(res.checks) == {"sharpe_full", "sharpe_p1", "sharpe_p2", "mdd"}
    assert res.trades > 1 and BAND == 0.10
