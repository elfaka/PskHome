"""F-1 가격 팩터 검증 — 정의·미래 정보 없음·매매 시점·비용·통계 (네트워크·DB 없이)."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pytest

from trader.swing.costs import LabelParams
from trader.swing.daily import Daily
from trader.swing.factors import (
    HISTORY,
    Book,
    Period,
    calendar,
    cross_section,
    factor_values,
    net_return,
    nw_t,
    period_return,
    periods,
    quantile_of,
    run_factors,
)

P = LabelParams(
    commission_buy=Decimal("0.00015"),
    commission_sell=Decimal("0.00015"),
    sell_tax=Decimal("0.002"),
    slippage_bps=Decimal("10"),
)


def weekdays(n: int, start: date = date(2010, 1, 1)) -> np.ndarray:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(int(d.strftime("%Y%m%d")))
        d += timedelta(days=1)
    return np.array(out, dtype=np.int32)


def stock(symbol: str, days: np.ndarray, close: np.ndarray, volume: float = 1000.0) -> Daily:
    o = np.concatenate([[close[0]], close[:-1]])  # 시가 = 전날 종가
    return Daily(
        symbol,
        days,
        o,
        np.maximum(o, close),
        np.minimum(o, close),
        close.astype(np.float64),
        np.full(len(days), volume),
    )


def test_factor_definitions() -> None:
    days = weekdays(300)
    close = np.linspace(100, 399, 300)
    d = stock("A", days, close)
    f = factor_values(d)
    i = 280
    assert f.values["momentum"][i] == pytest.approx(close[i - 21] / close[i - 252] - 1)
    assert f.values["reversal"][i] == pytest.approx(-(close[i] / close[i - 21] - 1))
    rets = close[1:] / close[:-1] - 1
    assert f.values["low_vol"][i] == pytest.approx(-np.std(rets[i - 60 : i], ddof=1))
    assert f.values["high52"][i] == pytest.approx(close[i] / d.high[i - 251 : i + 1].max())
    assert f.tv[i] == pytest.approx(np.mean(close[i - 59 : i + 1] * 1000))
    assert math.isnan(f.values["momentum"][HISTORY - 1]) and math.isfinite(f.values["momentum"][HISTORY])


def test_values_do_not_use_later_days() -> None:
    days = weekdays(400)
    rng = np.random.default_rng(1)
    close = 1000 * np.cumprod(1 + rng.normal(0, 0.02, 400))
    a = factor_values(stock("A", days, close))
    changed = close.copy()
    changed[300:] *= 3
    b = factor_values(stock("A", days, changed))
    for k in a.values:
        np.testing.assert_array_equal(a.values[k][:300], b.values[k][:300])
    np.testing.assert_array_equal(a.tv[:300], b.tv[:300])


def test_periods_are_month_end_to_next_day() -> None:
    cal = np.array(
        [20200130, 20200131, 20200203, 20200227, 20200228, 20200302, 20200331, 20200401], dtype=np.int32
    )
    ps = periods(cal, 20200101)
    assert ps == [Period(20200131, 20200203, 20200302), Period(20200228, 20200302, 20200401)]


def test_period_return_open_to_open_and_halted_exit() -> None:
    days = np.array([20200102, 20200103, 20200106, 20200107], dtype=np.int32)
    d = Daily(
        "A",
        days,
        np.array([10.0, 11, 12, 13]),
        np.array([10.0, 11, 12, 13]),
        np.array([10.0, 11, 12, 13]),
        np.array([10.5, 11.5, 12.5, 13.5]),
        np.ones(4),
    )
    f = factor_values(d)
    assert period_return(f, 20200103, 20200107) == pytest.approx(13 / 11 - 1)
    # 판 날 거래하지 않았으면 그 전 마지막 종가
    assert period_return(f, 20200103, 20200108) == pytest.approx(13.5 / 11 - 1)
    assert period_return(f, 20200105, 20200107) != period_return(
        f, 20200105, 20200107
    )  # 산 날 거래 없음 → nan


def test_quantiles_split_evenly_and_skip_nan() -> None:
    v = np.array([5.0, np.nan, 1, 2, 3, 4, 6, 7, 8, 9, 10])
    q = quantile_of(v)
    assert q[1] == -1
    assert q[2] == 0 and q[10] == 4
    assert np.bincount(q[q >= 0]).tolist() == [2, 2, 2, 2, 2]


def test_book_turnover_and_costs() -> None:
    b = Book()
    g, buys, sells = b.step(["A", "B"], np.array([0.1, -0.1]))
    assert g == pytest.approx(0.0) and buys == pytest.approx(1.0) and sells == 0
    # 오른 A 는 비중이 커져 있다 → 같은 두 종목으로 되돌리면 A 를 조금 판다
    _, buys2, sells2 = b.step(["A", "B"], np.array([0.0, 0.0]))
    assert sells2 == pytest.approx(0.55 - 0.5) and buys2 == pytest.approx(0.05)
    # 모두 바꾸면 판 비중 1, 산 비중 1
    _, buys3, sells3 = b.step(["C"], np.array([0.0]))
    assert buys3 == pytest.approx(1.0) and sells3 == pytest.approx(1.0)
    net = net_return(0.0, 1.0, 1.0, P, 20)
    assert net == pytest.approx(-(0.00015 + 0.002 + 0.00015 + 2 * 0.002))


def test_newey_west_matches_plain_t_without_lags() -> None:
    x = np.random.default_rng(2).normal(0.01, 0.05, 200)
    plain = x.mean() / (x.std(ddof=0) / math.sqrt(len(x)))
    assert nw_t(x, lags=0) == pytest.approx(plain)
    assert math.isnan(nw_t(np.array([1.0])))


def test_cross_section_uses_liquidity_rank_at_rebalance() -> None:
    days = weekdays(320)
    flat = np.full(320, 100.0)
    stocks = [factor_values(stock(f"S{i}", days, flat, volume=1000 * (i + 1))) for i in range(5)]
    p = Period(int(days[300]), int(days[301]), int(days[310]))
    cs = cross_section(stocks, p, top=3)
    assert cs.symbols == ["S4", "S3", "S2"]
    halted = replace(
        stocks[4],
        date=np.delete(stocks[4].date, 301),
        open=np.delete(stocks[4].open, 301),
        close=np.delete(stocks[4].close, 301),
        tv=np.delete(stocks[4].tv, 301),
        values={k: np.delete(v, 301) for k, v in stocks[4].values.items()},
    )
    cs2 = cross_section([*stocks[:4], halted], p, top=3)
    assert cs2.symbols == ["S3", "S2"]  # 산 날 거래하지 않은 종목은 빠진다 (자리를 채우지 않는다)


def test_run_finds_a_planted_momentum_effect() -> None:
    """과거 1년 많이 오른 종목이 다음 달에도 오르게 만든 시장 — 모멘텀이 통과하고 계산이 끝까지 돈다."""
    rng = np.random.default_rng(7)
    n_days, n_stocks = 1400, 60
    days = weekdays(n_days, date(2008, 1, 1))
    drift = rng.normal(0, 0.002, n_stocks)
    series = []
    for i in range(n_stocks):
        r = rng.normal(drift[i], 0.01, n_days)  # 종목마다 꾸준한 추세 → 과거 수익이 미래 수익을 예측
        series.append(stock(f"{i:06d}", days, 10000 * np.cumprod(1 + r), volume=1000 + i))
    etf = stock("069500", days, 10000 * np.cumprod(1 + rng.normal(0.0003, 0.01, n_days)))
    res = run_factors(series, etf, P, slips=(10, 20), start=20090101, split=20120101, universe_top=50)
    mom = next(f for f in res.factors if f.factor == "momentum")
    assert mom.full.spread_t > 3 and mom.full.excess > 0 and mom.passed
    assert len(res.periods) > 40 and min(res.universe_sizes) == 50
    assert mom.full.quantile_mean[-1] > mom.full.quantile_mean[0]


def test_calendar_drops_sparse_days_and_today() -> None:
    days = weekdays(10)
    a = factor_values(stock("A", days, np.full(10, 1.0)))
    b = factor_values(stock("B", days[:5], np.full(5, 1.0)))
    cal = calendar([a, b], end_before=int(days[8]))
    assert cal.tolist() == days[:8].tolist()
