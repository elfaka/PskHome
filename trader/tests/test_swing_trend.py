"""지수 추세 전략 (`trader swing trend`) — 월말 판단·다음 날 시가 실행·비용·통과 기준. 네트워크·DB 없이."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest

from trader.ml.labels import LabelParams
from trader.swing.daily import Daily
from trader.swing.trend import (
    SMA_DAYS,
    buy_and_hold,
    month_ends,
    run_trend,
    save,
    simulate,
    sma,
    stats,
    target_position,
    verdict,
)

NO_COST = LabelParams(
    commission_buy=Decimal(0), commission_sell=Decimal(0), sell_tax=Decimal(0), slippage_bps=Decimal(0)
)
ETF = LabelParams(
    commission_buy=Decimal("0.00015"),
    commission_sell=Decimal("0.00015"),
    sell_tax=Decimal("0"),
    slippage_bps=Decimal("10"),
)


def weekdays(n: int, start: date = date(2010, 1, 1)) -> np.ndarray:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(int(d.strftime("%Y%m%d")))
        d += timedelta(days=1)
    return np.array(out, dtype=np.int32)


def etf(close: np.ndarray, open_: np.ndarray | None = None) -> Daily:
    o = close.copy() if open_ is None else open_
    n = len(close)
    return Daily(
        "069500", weekdays(n), o, np.maximum(o, close), np.minimum(o, close), close, np.full(n, 1000.0)
    )


def test_sma_and_month_ends() -> None:
    np.testing.assert_allclose(sma(np.arange(1.0, 6.0), 3)[2:], [2, 3, 4])
    assert np.isnan(sma(np.arange(1.0, 6.0), 3)[:2]).all()
    d = np.array([20100128, 20100129, 20100201, 20100226, 20100301], dtype=np.int32)
    assert month_ends(d).tolist() == [False, True, False, True, False]  # 마지막 행은 판단일이 아니다


def test_monthly_rule_decides_only_on_month_end_and_trades_next_open() -> None:
    n = SMA_DAYS + 80
    close = np.full(n, 100.0)
    close[SMA_DAYS + 20 :] = 120.0  # 이동평균 위로
    open_ = close.copy()
    open_[1:] = close[:-1] + 1  # 시가는 전날 종가 + 1 (실행 가격 확인용)
    d = etf(close, open_)
    tgt = target_position(d, "monthly")
    decided = np.flatnonzero(tgt >= 0)
    assert all(month_ends(d.date)[i] for i in decided)
    first_buy = next(i for i in decided if tgt[i] == 1)
    r = simulate(d, tgt, SMA_DAYS - 1, NO_COST, 0, 1_000_000)
    # 판단일까지는 현금, 다음 날 시가(전날 종가 + 1)에 산다
    assert not r.held[first_buy] and r.held[first_buy + 1]
    units = 1_000_000 / open_[first_buy + 1]
    assert r.equity[first_buy + 1] == pytest.approx(units * close[first_buy + 1])
    assert r.trades == 1


def test_costs_and_future_independence() -> None:
    rng = np.random.default_rng(1)
    n = 700
    close = 100 * np.cumprod(1 + rng.normal(0.0004, 0.012, n))
    d = etf(close)
    tgt = target_position(d, "monthly")
    # 뒷날 값을 바꿔도 앞날 판단은 같다
    changed = close.copy()
    changed[500:] *= 0.5
    np.testing.assert_array_equal(tgt[:500], target_position(etf(changed), "monthly")[:500])
    # 비용이 있으면 덜 남는다, 단순 보유는 한 번만 산다
    free = simulate(d, tgt, SMA_DAYS - 1, NO_COST, 0, 1e6).equity[-1]
    paid = simulate(d, tgt, SMA_DAYS - 1, ETF, 10, 1e6).equity[-1]
    assert paid < free
    assert buy_and_hold(d, SMA_DAYS - 1, ETF, 10, 1e6).trades == 1


def test_stats_drawdown_and_verdict_thresholds() -> None:
    dates = weekdays(5)
    eq = np.array([100.0, 120, 90, 108, 130])
    s = stats(dates, eq, np.ones(5, dtype=bool), int(dates[0]), int(dates[-1]) + 1)
    assert s["ret"] == pytest.approx(0.3) and s["mdd"] == pytest.approx(90 / 120 - 1)
    bh = {"cagr": 0.10, "mdd": -0.60}
    assert verdict({"cagr": 0.085, "mdd": -0.39}, bh)[0]  # 낙폭 65% · 연평균 −1.5%p
    assert not verdict({"cagr": 0.085, "mdd": -0.41}, bh)[0]  # 낙폭 68%
    assert not verdict({"cagr": 0.079, "mdd": -0.30}, bh)[0]  # 연평균 −2.1%p
    assert not verdict({"days": 1}, bh)[0]


def test_run_trend_end_to_end(tmp_path: Path) -> None:
    rng = np.random.default_rng(2)
    n = 1500
    close = 100 * np.cumprod(1 + rng.normal(0.0003, 0.013, n))
    r = run_trend(etf(close), ETF, split=int(weekdays(n)[900]), end_before=int(weekdays(n)[-1]))
    assert r.dates[-1] < weekdays(n)[-1]  # 오늘(덜 찬 날)은 뺀다
    assert set(r.periods) == {"all", "early", "late"}
    assert r.trades[("bh", 10.0)] == 1
    assert all(sw["at"] > sw["decided"] for sw in r.switches)
    out = save(tmp_path, r)
    report = (out / "report.md").read_text(encoding="utf-8")
    assert "## 결론" in report and "통과 기준" in report and "-00)" not in report
    assert (out / "equity.csv").read_text(encoding="utf-8").startswith("date,close,trend,buy_and_hold\n")
    with pytest.raises(ValueError):
        run_trend(etf(close[:100]), ETF)
