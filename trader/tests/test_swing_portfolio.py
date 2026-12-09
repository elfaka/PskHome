"""스윙 포트폴리오 시뮬레이션 (`trader swing portfolio`) — 자금·동시 보유 한도·우선순위·평가. 네트워크·DB 없이."""

from __future__ import annotations

import math
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest

from trader.ml.labels import LabelParams
from trader.swing.backtest import ALL, Index
from trader.swing.daily import Daily
from trader.swing.exits import ExitRule
from trader.swing.portfolio import (
    RANDOM,
    Signals,
    SimConfig,
    _Closes,
    crowding,
    run_portfolio,
    save,
    segment,
    simulate,
)

NO_COST = LabelParams(
    commission_buy=Decimal("0"),
    commission_sell=Decimal("0"),
    sell_tax=Decimal("0"),
    slippage_bps=Decimal("0"),
)
P = LabelParams(
    commission_buy=Decimal("0.00015"),
    commission_sell=Decimal("0.00015"),
    sell_tax=Decimal("0.0020"),
    slippage_bps=Decimal("10"),
)
DAYS = np.array([20200102, 20200103, 20200106, 20200107, 20200108, 20200109], dtype=np.int32)


def flat(sym: str, price: float, dates: np.ndarray = DAYS) -> Daily:
    n = len(dates)
    p = np.full(n, price)
    return Daily(sym, dates.astype(np.int32), p, p, p, p, np.full(n, 100.0))


def signals(rows: list[tuple[int, int, int, int, float, float, float]]) -> Signals:
    """(종목, 판단일, 매수일, 청산일, 매수가, 청산가, RSI)."""
    a = list(zip(*rows, strict=True))
    return Signals(
        sym=np.array(a[0], dtype=np.int32),
        sig=np.array(a[1], dtype=np.int32),
        ent=np.array(a[2], dtype=np.int32),
        ex=np.array(a[3], dtype=np.int32),
        entry=np.array(a[4], dtype=np.float64),
        exit=np.array(a[5], dtype=np.float64),
        rsi=np.array(a[6], dtype=np.float64),
    )


def test_slots_limit_buys_and_lowest_rsi_goes_first() -> None:
    closes = _Closes([flat("A", 1000), flat("B", 1000), flat("C", 1000)])
    sig = signals(
        [
            (0, 20200102, 20200103, 20200107, 1000, 1100, 25.0),
            (1, 20200102, 20200103, 20200107, 1000, 1100, 10.0),  # 가장 많이 빠짐
            (2, 20200102, 20200103, 20200107, 1000, 1100, 20.0),
        ]
    )
    sim = simulate(sig, closes, DAYS, NO_COST, SimConfig(1_000_000, 2, 0))
    assert sorted(sim.trade_k.tolist()) == [1, 2]
    assert sim.skipped_sig.tolist() == [20200102]

    rand = simulate(sig, closes, DAYS, NO_COST, SimConfig(1_000_000, 2, 0, RANDOM, seed=1))
    assert len(rand.trade_k) == 2 and len(rand.skipped_sig) == 1


def test_sizing_uses_previous_equity_whole_shares_and_costs() -> None:
    closes = _Closes([flat("A", 3000), flat("B", 7000)])
    sig = signals(
        [
            (0, 20200102, 20200103, 20200106, 3000, 3300, 20.0),
            (1, 20200102, 20200103, 20200108, 7000, 6300, 21.0),
        ]
    )
    sim = simulate(sig, closes, DAYS, P, SimConfig(1_000_000, 2, 10))
    slip = 0.001
    unit_a = 3000 * (1 + slip) * 1.00015
    unit_b = 7000 * (1 + slip) * 1.00015
    sh_a, sh_b = int(500_000 // unit_a), int(500_000 // unit_b)  # 총자산 100만 ÷ 2
    keep = (1 - slip) * (1 - 0.00015 - 0.0020)
    cash = 1_000_000 - sh_a * unit_a - sh_b * unit_b + sh_a * 3300 * keep + sh_b * 6300 * keep
    assert math.isclose(sim.equity[-1], cash, rel_tol=1e-12)
    # 매수일(1/3) 종가 평가: 현금 + 주식 × 종가
    day1 = 1_000_000 - sh_a * unit_a - sh_b * unit_b + sh_a * 3000 + sh_b * 7000
    assert math.isclose(sim.equity[1], day1, rel_tol=1e-12)
    assert sorted(round(r, 6) for r in sim.trade_ret.tolist()) == sorted(
        round(v, 6) for v in (3300 * keep / unit_a - 1, 6300 * keep / unit_b - 1)
    )


def test_held_symbol_is_not_rebought_and_sale_money_waits_a_day() -> None:
    closes = _Closes([flat("A", 1000), flat("B", 1000)])
    sig = signals(
        [
            (0, 20200102, 20200103, 20200107, 1000, 1000, 20.0),
            (
                0,
                20200103,
                20200106,
                20200108,
                1000,
                1000,
                15.0,
            ),  # 보유 중 신호 — 다시 안 산다 (놓친 신호도 아님)
            (
                1,
                20200106,
                20200107,
                20200109,
                1000,
                1000,
                25.0,
            ),  # 한도 1: A 가 1/7 에 팔리기 전이라 빈자리 없음
        ]
    )
    sim = simulate(sig, closes, DAYS, NO_COST, SimConfig(100_000, 1, 0))
    assert sim.trade_k.tolist() == [0]
    assert sim.skipped_sig.tolist() == [20200106]


def test_halted_day_is_valued_at_the_last_close() -> None:
    dates = np.array([20200102, 20200103, 20200107], dtype=np.int32)  # 1/6 거래정지
    a = Daily(
        "A",
        dates,
        np.array([1000.0, 1000, 1200]),
        np.array([1000.0, 1000, 1200]),
        np.array([1000.0, 1000, 1200]),
        np.array([1000.0, 1100, 1200]),
        np.full(3, 100.0),
    )
    sig = signals([(0, 20200102, 20200103, 20200109, 1000, 1200, 20.0)])
    sim = simulate(sig, _Closes([a]), DAYS, NO_COST, SimConfig(100_000, 1, 0))
    # 100주 매수, 1/6 은 1/3 종가 1,100 으로 평가
    assert sim.equity[DAYS.tolist().index(20200106)] == pytest.approx(100 * 1100)
    assert sim.equity[-1] == pytest.approx(100 * 1200)


def test_segment_return_drawdown_and_index() -> None:
    sig = signals([(0, 20200102, 20200103, 20200109, 1000, 1000, 20.0)])
    a = Daily(
        "A",
        DAYS,
        np.full(6, 1000.0),
        np.full(6, 1000.0),
        np.full(6, 1000.0),
        np.array([1000.0, 1000, 800, 900, 1200, 1000]),
        np.full(6, 100.0),
    )
    sim = simulate(sig, _Closes([a]), DAYS, NO_COST, SimConfig(100_000, 1, 0))
    kospi = np.array([100.0, 110, 99, 100, 120, 121])
    s = segment(sim, kospi, 100_000, 20200103, 20200109)  # 1/3 ~ 1/8
    assert s["ret"] == pytest.approx(1200 / 1000 - 1)  # 기준 = 1/2 종가 총자산 100,000
    assert s["mdd"] == pytest.approx(800 / 1000 - 1)
    assert s["k_ret"] == pytest.approx(120 / 100 - 1)
    assert s["k_mdd"] == pytest.approx(99 / 110 - 1)
    assert s["trades"] == 1 and s["exposure"] == pytest.approx(1.0)


def test_run_portfolio_end_to_end(tmp_path: Path) -> None:
    rng = np.random.default_rng(5)
    n = 1500
    d0 = date(2014, 1, 1)
    dates = np.array([int((d0 + timedelta(days=i)).strftime("%Y%m%d")) for i in range(n)], dtype=np.int32)
    series = []
    for sym in ("AAA", "BBB", "CCC"):
        c = 10000 * np.cumprod(1 + rng.normal(0.0003, 0.02, n))
        o = np.concatenate([[c[0]], c[:-1]]) * (1 + rng.normal(0, 0.003, n))
        series.append(
            Daily(sym, dates, o, np.maximum(o, c) * 1.01, np.minimum(o, c) * 0.99, c, np.full(n, 1000.0))
        )
    k = 2000 * np.cumprod(1 + rng.normal(0.0002, 0.01, n))
    index = Index(dates, k, k, np.ones(n, dtype=bool))
    r = run_portfolio(
        series,
        index,
        P,
        condition=ALL,
        rule=ExitRule(5),
        capital=10_000_000,
        slots=(1, 2),
        start=20140301,
        exclude_from=20171201,
        universe_top=0,
        random_runs=2,
    )
    assert set(r.table) == {(1, 10.0), (1, 20.0), (2, 10.0), (2, 20.0)}
    for n_slots in (1, 2):
        dev = r.table[(n_slots, 10.0)]["dev"]
        assert dev["trades"] and dev["start"] >= 20140301
        assert r.table[(n_slots, 10.0)]["seen"]["start"] >= 20171201
    assert len(r.random_runs["holdout"]) == 2
    with pytest.raises(ValueError):
        run_portfolio(series, index, P, condition="없는 조건", start=20140301, exclude_from=20171201)

    d = save(tmp_path, r)
    report = (d / "report.md").read_text(encoding="utf-8")
    assert "## 결론" in report and "## 최종 확인 구간" in report and "무작위" in report
    lines = (d / "equity.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "date,kospi,slots1,slots2" and len(lines) == 1 + len(r.days)


def test_crowding_groups_signals_by_how_many_fired_that_day() -> None:
    rows = [(0, 20200102, 20200103, 20200106, 1000, 900, 20.0)]
    rows += [(i, 20200103, 20200106, 20200107, 1000, 1200, 20.0) for i in range(12)]
    sig = signals(rows)
    out = crowding(sig, NO_COST, 0, np.ones(len(sig), dtype=bool))
    assert out[0] == {"label": "1~9개", "days": 1, "n": 1, "net": pytest.approx(-0.1), "win": 0.0}
    assert out[1]["n"] == 12 and out[1]["net"] == pytest.approx(0.2) and out[1]["days"] == 1
    assert out[3]["n"] == 0 and out[3]["net"] is None
