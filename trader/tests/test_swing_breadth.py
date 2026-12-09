"""시장 폭 검증 (`trader swing breadth`) — 과매도 비율·진입·비용·계좌·무작위 비교. 네트워크·DB 없이."""

from __future__ import annotations

import itertools
import math
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest

from trader.swing.backtest import Index
from trader.swing.breadth import (
    Costs,
    account_curve,
    entries,
    market_breadth,
    random_means,
    run_breadth,
    save,
    trade_net,
)
from trader.swing.costs import LabelParams
from trader.swing.daily import Daily

ETF = LabelParams(
    commission_buy=Decimal("0.00015"),
    commission_sell=Decimal("0.00015"),
    sell_tax=Decimal("0"),
    slippage_bps=Decimal("10"),
)


def dates(n: int, start: date = date(2014, 1, 1)) -> np.ndarray:
    return np.array([int((start + timedelta(days=i)).strftime("%Y%m%d")) for i in range(n)], dtype=np.int32)


def stock(sym: str, close: np.ndarray, d: np.ndarray) -> Daily:
    return Daily(sym, d, close.copy(), close * 1.001, close * 0.999, close, np.full(len(close), 1000.0))


def index_of(close: np.ndarray, d: np.ndarray, open_: np.ndarray | None = None) -> Index:
    return Index(d, close.copy() if open_ is None else open_, close, np.ones(len(close), dtype=bool))


def test_breadth_counts_oversold_share_using_only_that_day() -> None:
    n = 40
    d = dates(n)
    up = 1000 * 1.01 ** np.arange(n)
    down = 1000 * 0.99 ** np.arange(n)
    series = [stock("U1", up, d), stock("U2", up, d), stock("D1", down, d)]
    br = market_breadth(series, index_of(np.full(n, 2000.0), d), universe_top=0, min_stocks=1)
    # RSI14 는 15번째 날부터 — 그 전은 계산 대상이 없다
    assert np.isnan(br.ratio[:14]).all()
    assert br.ratio[20] == pytest.approx(1 / 3) and br.total[20] == 3 and br.oversold[20] == 1
    # 최소 종목 수에 못 미치면 비율을 내지 않는다
    assert np.isnan(
        market_breadth(series, index_of(np.full(n, 2000.0), d), universe_top=0, min_stocks=4).ratio
    ).all()

    # 뒷날을 바꿔도 앞날 비율은 같다 (미래 정보 없음)
    changed = down.copy()
    changed[30:] = 5000
    br2 = market_breadth(
        [stock("U1", up, d), stock("U2", up, d), stock("D1", changed, d)],
        index_of(np.full(n, 2000.0), d),
        universe_top=0,
        min_stocks=1,
    )
    np.testing.assert_array_equal(br.ratio[:30], br2.ratio[:30])


def test_entries_skip_signals_while_holding_and_need_room_to_exit() -> None:
    sig = np.zeros(20, dtype=bool)
    sig[[2, 3, 6, 7, 16]] = True
    # 보유 4일: 2 매수 → 6 청산일 장 마감부터 다시 → 6. 16 은 16+4 = 20 이 범위 밖
    assert entries(sig, 4).tolist() == [2, 6]


def test_trade_net_and_account_curve_with_costs() -> None:
    d = dates(8)
    close = np.array([100.0, 100, 104, 106, 110, 108, 108, 108])
    open_ = np.array([100.0, 101, 103, 105, 109, 108, 108, 108])
    idx = index_of(close, d, open_)
    c = Costs.of(ETF, 10)
    ent = np.array([1], dtype=np.int64)
    net = trade_net(idx, ent, 3, c)
    assert net[0] == pytest.approx(
        110 * c.sell / (103 * c.buy) - 1
    )  # 판단일 1 → 2일 시가 매수 → 4일 종가 매도
    eq, held = account_curve(idx, ent, 3, c, 1_000_000)
    units = 1_000_000 / (103 * c.buy)
    assert eq[1] == 1_000_000 and eq[2] == pytest.approx(units * 104)
    assert eq[4] == pytest.approx(units * 110 * c.sell) and eq[-1] == eq[4]
    assert held.tolist() == [False, False, True, True, True, False, False, False]
    assert c.sell == pytest.approx((1 - 0.001) * (1 - 0.00015))  # ETF: 거래세 0


def test_random_means_pick_k_non_overlapping_days() -> None:
    net_all = np.arange(100, dtype=np.float64)
    cand = np.arange(100, dtype=np.int64)
    out = random_means(cand, 5, 10, net_all, 30, np.random.default_rng(1))
    assert np.isfinite(out).all() and len(out) == 30
    assert math.isnan(random_means(cand, 0, 10, net_all, 3, np.random.default_rng(1))[0])


def test_run_breadth_end_to_end(tmp_path: Path) -> None:
    rng = np.random.default_rng(11)
    n = 1500
    d = dates(n)
    market = np.cumprod(1 + rng.normal(0.0002, 0.012, n))
    series = []
    for i in range(60):
        c = 10000 * market * np.cumprod(1 + rng.normal(0, 0.015, n))
        series.append(stock(f"S{i:02d}", c, d))
    idx = index_of(2000 * market, d, 2000 * np.concatenate([[market[0]], market[:-1]]))
    r = run_breadth(
        series,
        idx,
        ETF,
        thresholds=(0.1, 0.3),
        holds=(5, 10),
        start=20140301,
        exclude_from=20171201,
        universe_top=0,
        random_runs=5,
    )
    assert set(r.grid) == {(0.1, 5), (0.1, 10), (0.3, 5), (0.3, 10)}
    dev = r.grid[(0.1, 5)]["dev"]
    assert dev["n"] > 0 and dev["base"] == pytest.approx(r.grid[(0.3, 5)]["dev"]["base"])
    # 거래 목록은 겹치지 않는다
    hold = r.shown[1]
    starts = [t["signal"] for t in r.trades]
    assert starts == sorted(starts)
    pos = [int(np.searchsorted(d, s)) for s in starts]
    assert all(b - a >= hold for a, b in itertools.pairwise(pos))
    assert set(r.account) == {"10bp", "20bp"}

    out = save(tmp_path, r)
    report = (out / "report.md").read_text(encoding="utf-8")
    assert "## 결론" in report and "아무 날 평균" in report and "거래 목록" in report
    assert (out / "breadth.csv").read_text(encoding="utf-8").startswith("date,oversold,total,ratio\n")


def test_fixed_combo_is_judged_on_a_period_without_development(tmp_path: Path) -> None:
    rng = np.random.default_rng(12)
    n = 1500
    d = dates(n)
    market = np.cumprod(1 + rng.normal(0.0002, 0.012, n))
    series = [
        stock(f"S{i:02d}", 10000 * market * np.cumprod(1 + rng.normal(0, 0.015, n)), d) for i in range(60)
    ]
    idx = index_of(2000 * market, d, 2000 * np.concatenate([[market[0]], market[:-1]]))
    kw = {
        "thresholds": (0.1, 0.3),
        "holds": (5, 10),
        "start": 20140301,
        "exclude_from": 20171201,
        "universe_top": 0,
    }
    r = run_breadth(series, idx, ETF, random_runs=3, fixed=(0.1, 5), holdout_start=20140301, **kw)  # type: ignore[arg-type]
    assert r.chosen == (0.1, 5) and r.data["fixed"]
    assert r.periods["dev"] == (20140301, 20140301)
    assert r.grid[(0.1, 5)]["dev"]["n"] == 0 and r.grid[(0.1, 5)]["holdout"]["n"] > 0
    report = (save(tmp_path, r) / "report.md").read_text(encoding="utf-8")
    assert (
        "미리 정한 조합" in report and "## 개발 구간" not in report and "## 최종 확인 구간 — 거래당" in report
    )

    with pytest.raises(ValueError, match="미리 정해야"):
        run_breadth(series, idx, ETF, random_runs=1, holdout_start=20140301, **kw)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="목록에 없다"):
        run_breadth(series, idx, ETF, random_runs=1, fixed=(0.2, 5), **kw)  # type: ignore[arg-type]
