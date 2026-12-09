"""스윙 트레일링 익절 검증 — 청산 규칙·B0 대조·미래 정보 없음·집계 (네트워크·DB 없이)."""

from __future__ import annotations

import itertools
import math
from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pytest

from trader.ml.labels import STOP as L_STOP
from trader.ml.labels import TAKE as L_TAKE
from trader.ml.labels import TIMEOUT as L_TIMEOUT
from trader.ml.labels import LabelParams
from trader.swing.backtest import Index
from trader.swing.daily import Daily, _rolling_mean, indicators
from trader.swing.exits import ExitRule, outcomes
from trader.swing.trailing import (
    RULES,
    STOP,
    TAKE,
    TIMEOUT,
    TRAIL,
    Rule,
    run_trailing,
    simulate,
    stats,
    trades_for,
)

P = LabelParams(
    commission_buy=Decimal("0.00015"),
    commission_sell=Decimal("0.00015"),
    sell_tax=Decimal("0.002"),
    slippage_bps=Decimal("10"),
)
T1 = Rule("T1", 60, None, None, True)


def weekdays(n: int, start: date = date(2010, 1, 4)) -> np.ndarray:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(int(d.strftime("%Y%m%d")))
        d += timedelta(days=1)
    return np.array(out, dtype=np.int32)


def daily(
    close: list[float],
    *,
    open_: list[float] | None = None,
    low: list[float] | None = None,
    high: list[float] | None = None,
) -> Daily:
    c = np.array(close, dtype=np.float64)
    o = np.array(open_ if open_ is not None else close, dtype=np.float64)
    lo = np.array(low if low is not None else np.minimum(o, c), dtype=np.float64)
    hi = np.array(high if high is not None else np.maximum(o, c), dtype=np.float64)
    return Daily("A", weekdays(len(c)), o, hi, lo, c, np.full(len(c), 1000.0))


def no_atr(n: int) -> np.ndarray:
    return np.full(n, np.nan)


def test_trailing_sells_next_open_after_close_breaks_sma5_once_up_10pct() -> None:
    # 매수 100 → 112 까지 오르고 → 5일선 아래 종가 → 다음 날 시가에 판다
    close = [100, 100, 100, 100, 100, 100, 104, 108, 112, 113, 105, 107]
    opens = close[:]
    opens[11] = 106
    d = daily(close, open_=opens)
    sma5 = _rolling_mean(d.close, 5)
    ex = simulate(d, no_atr(len(close)), sma5, 5, T1)  # 판단일 5 → 6 시가(104) 매수
    assert ex is not None and ex.kind == TRAIL and ex.idx == 11 and ex.price == 106
    assert ex.peak == pytest.approx(113 / 104 - 1)
    assert d.close[10] < sma5[10]


def test_low_tier_needs_two_percent_buffer() -> None:
    # 최고 +6% 구간: 5일선 바로 아래 종가는 팔지 않고, 5일선 −2% 아래에서 판다
    close = [100.0] * 6 + [100, 103, 106, 105.5, 104.4, 101, 100]
    d = daily(close)
    sma5 = _rolling_mean(d.close, 5)
    ex = simulate(d, no_atr(len(close)), sma5, 5, T1)
    assert ex is not None and ex.kind == TRAIL
    k = ex.idx - 1  # 판 날 전날 종가에서 결정
    assert d.close[k] < sma5[k] * 0.98
    for j in range(6, k):
        assert not d.close[j] < sma5[j] * 0.98


def test_no_profit_holds_until_timeout_close() -> None:
    close = [100.0] * 5 + [99.0] * 70
    d = daily(close)
    ex = simulate(d, no_atr(len(close)), _rolling_mean(d.close, 5), 4, T1)
    assert ex is not None and ex.kind == TIMEOUT and ex.idx == 5 + 59


def test_stop_gap_and_intraday() -> None:
    close = [100.0] * 20 + [100, 99, 90, 90]
    opens = close[:]
    opens[22] = 90  # 갭 하락 — 시가가 이미 손절 아래
    d = daily(close, open_=opens)
    atr = np.full(len(close), 2.0)
    t2 = Rule("T2", 60, 2.0, None, True)
    ex = simulate(d, atr, _rolling_mean(d.close, 5), 19, t2)  # 매수 100, 손절 96
    assert ex is not None and ex.kind == STOP and ex.idx == 22 and ex.price == 90
    lows = [c - 1 for c in close]
    lows[21] = 95
    d2 = daily(close, low=lows)
    ex2 = simulate(d2, atr, _rolling_mean(d2.close, 5), 19, t2)
    assert ex2 is not None and ex2.kind == STOP and ex2.idx == 21 and ex2.price == 96


def test_open_trade_at_data_end_is_dropped() -> None:
    d = daily([100.0] * 10)
    assert simulate(d, no_atr(10), _rolling_mean(d.close, 5), 5, T1) is None


def test_b0_matches_exits_outcomes() -> None:
    rng = np.random.default_rng(4)
    n = 400
    c = np.round(10000 * np.cumprod(1 + rng.normal(0, 0.03, n)))
    o = np.round(np.concatenate([[c[0]], c[:-1]]) * (1 + rng.normal(0, 0.01, n)))
    hi = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.02, n)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.02, n)))
    d = Daily("A", weekdays(n), o, np.round(hi), np.round(lo), c, np.full(n, 1000.0))
    ind = indicators(d)
    oc = outcomes(d, ind.atr, ExitRule(20, 2.0, 4.0))
    sma5 = _rolling_mean(d.close, 5)
    kind_of = {L_STOP: STOP, L_TAKE: TAKE, L_TIMEOUT: TIMEOUT}
    checked = 0
    for i in range(n):
        if oc.cls[i] < 0:
            continue
        ex = simulate(d, ind.atr, sma5, i, RULES[0])
        assert ex is not None
        assert (
            ex.idx == oc.exit_idx[i]
            and ex.price == pytest.approx(oc.exit[i])
            and ex.kind == kind_of[int(oc.cls[i])]
        )
        checked += 1
    assert checked > 300


def test_later_days_do_not_change_earlier_exits() -> None:
    rng = np.random.default_rng(9)
    c = list(np.round(10000 * np.cumprod(1 + rng.normal(0, 0.03, 300))))
    d = daily(c)
    sma5 = _rolling_mean(d.close, 5)
    ex = simulate(d, no_atr(300), sma5, 100, T1)
    assert ex is not None
    c2 = c[: ex.idx + 1] + [x * 5 for x in c[ex.idx + 1 :]]
    d2 = daily(c2)
    ex2 = simulate(d2, no_atr(300), _rolling_mean(d2.close, 5), 100, T1)
    assert ex2 == ex


def test_trades_do_not_overlap_and_stats_add_up() -> None:
    close = [100.0] * 30 + [90.0] * 40
    d = daily(close)
    idx = Index(d.date, d.close.copy(), d.close.copy(), np.ones(len(close), dtype=bool))
    ts = trades_for(d, np.ones(len(close), dtype=bool), idx, [Rule("H", 5)], start=0)
    # RSI 가 처음 정의되는 날부터 계속 30 미만이 아니다 — 하락 뒤 신호만, 보유 중에는 다시 사지 않는다
    for a, b in itertools.pairwise(ts):
        assert b.entry_date > a.exit_date
    s = stats(ts, P, (10, 20)) if ts else None
    if s is not None:
        assert s.n == len(ts) and math.isclose(sum(s.kinds.values()), 1.0)


def test_run_end_to_end() -> None:
    rng = np.random.default_rng(11)
    n = 900
    days = weekdays(n, date(2012, 1, 2))
    series = []
    for k in range(40):
        c = np.round(10000 * np.cumprod(1 + rng.normal(0, 0.03, n)))
        series.append(Daily(f"{k:06d}", days, c, c * 1.01, c * 0.99, c, np.full(n, 1000.0 + k)))
    etf = np.round(10000 * np.cumprod(1 + rng.normal(0.0003, 0.01, n)))
    index = Index(days, etf, etf, np.ones(n, dtype=bool))
    r = run_trailing(series, index, P, slips=(10, 20), start=20120401, split=20130101, universe_top=20)
    assert set(r.stats) == {"p1", "p2"}
    b0 = r.stats["p1"]["B0"]
    assert b0 is not None and b0.n > 0
    assert set(r.passed) == {"T1", "T2", "T3"}
