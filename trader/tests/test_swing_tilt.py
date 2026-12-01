"""3a 저변동성 기울이기 — 점수·비중·회전율·대상 고르기·수집·전체 실행 (네트워크·DB 없이)."""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import numpy as np
import pytest

from trader.marketdata.stocksim_client import StockSimClient
from trader.ml.labels import LabelParams
from trader.swing.daily import Daily
from trader.swing.factors import Period, factor_values
from trader.swing.tilt import (
    WeightBook,
    collect_shares,
    cross_section,
    read_shares,
    run_tilt,
    tilt_scores,
    tilted,
)

P = LabelParams(
    commission_buy=Decimal("0.00015"),
    commission_sell=Decimal("0.00015"),
    sell_tax=Decimal("0.002"),
    slippage_bps=Decimal("10"),
)


def weekdays(n: int, start: date = date(2008, 1, 1)) -> np.ndarray:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(int(d.strftime("%Y%m%d")))
        d += timedelta(days=1)
    return np.array(out, dtype=np.int32)


def stock(sym: str, days: np.ndarray, close: np.ndarray) -> Daily:
    o = np.concatenate([[close[0]], close[:-1]])
    return Daily(sym, days, o, np.maximum(o, close), np.minimum(o, close), close, np.full(len(days), 1000.0))


def test_scores_span_minus_one_to_one_and_nan_is_neutral() -> None:
    s = tilt_scores(np.array([-0.3, np.nan, -0.1, -0.2]))
    assert s.tolist() == [-1.0, 0.0, 1.0, 0.0]


def test_tilted_weights_stay_within_half_and_one_and_half_of_cap_weight() -> None:
    cap = np.array([600.0, 300.0, 100.0])
    s = np.array([-1.0, 0.0, 1.0])
    w = tilted(cap, s)
    assert w.sum() == pytest.approx(1.0)
    raw = cap / cap.sum() * np.array([0.5, 1.0, 1.5])
    np.testing.assert_allclose(w, raw / raw.sum())
    np.testing.assert_allclose(tilted(cap, np.zeros(3)), cap / cap.sum())


def test_weight_book_turnover() -> None:
    b = WeightBook()
    g, buys, sells = b.step(["A", "B"], np.array([0.6, 0.4]), np.array([0.1, 0.0]))
    assert g == pytest.approx(0.06) and buys == pytest.approx(1.0) and sells == 0
    # A 가 올라 0.66/1.06 → 다시 0.6 으로 맞추면 조금 판다
    _, buys2, sells2 = b.step(["A", "B"], np.array([0.6, 0.4]), np.array([0.0, 0.0]))
    assert sells2 == pytest.approx(0.66 / 1.06 - 0.6) and buys2 == pytest.approx(sells2)


def test_cross_section_takes_kospi_top_cap_with_enough_history() -> None:
    days = weekdays(300)
    stocks = [factor_values(stock(f"S{i}", days, np.full(300, 100.0 + i))) for i in range(4)]
    shares = {"S0": ("KOSPI", 10.0), "S1": ("KOSDAQ", 1e9), "S2": ("KOSPI", 30.0), "S3": ("KOSPI", 20.0)}
    per = Period(int(days[280]), int(days[281]), int(days[290]))
    cs = cross_section(stocks, shares, per, top=2)
    assert cs.symbols == ["S2", "S3"]  # 코스닥은 빼고 시총 순
    assert cs.cap.tolist() == [102.0 * 30, 103.0 * 20]
    early = Period(int(days[100]), int(days[101]), int(days[110]))
    assert cross_section(stocks, shares, early, top=2).symbols == []  # 252일 기록 전


def test_collect_shares_writes_csv(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/universe"):
            stocks = [
                {"symbol": "005930", "name": "삼성전자", "securityType": "STOCK", "isCommonShare": True},
                {"symbol": "005935", "name": "삼성전자우", "securityType": "STOCK", "isCommonShare": False},
                {"symbol": "069500", "name": "KODEX 200", "securityType": "ETF", "isCommonShare": True},
            ]
            return httpx.Response(200, json={"count": 3, "stocks": stocks})
        assert req.url.path.endswith("/shares") and req.method == "GET"
        assert req.url.params["symbols"] == "005930"
        body = {
            "stocks": [{"symbol": "005930", "market": "KOSPI", "sharesOutstanding": "5919637922"}],
            "missing": [],
        }
        return httpx.Response(200, text=json.dumps(body))

    client = StockSimClient("http://be", transport=httpx.MockTransport(handler))
    out = tmp_path / "shares.csv"
    n = asyncio.run(collect_shares(client, out, pause_s=0))
    assert n == 1
    assert read_shares(out) == {"005930": ("KOSPI", 5919637922.0)}


def test_run_tilt_finds_a_planted_low_vol_effect() -> None:
    """변동성이 낮은 종목이 꾸준히 더 오르는 시장 — 기울임이 기준을 이긴다."""
    rng = np.random.default_rng(3)
    n = 1300
    days = weekdays(n)
    series, shares = [], {}
    for i in range(30):
        vol = 0.005 + 0.002 * i
        drift = 0.0008 - 0.00003 * i
        c = 10000 * np.cumprod(1 + rng.normal(drift, vol, n))
        series.append(stock(f"{i:06d}", days, c))
        shares[f"{i:06d}"] = ("KOSPI", 1e6 * (1 + i % 5))
    etf = stock("069500", days, 10000 * np.cumprod(1 + rng.normal(0.0003, 0.01, n)))
    r = run_tilt(series, shares, etf, P, slips=(10, 20), start=20090101, split=20110101, top=20)
    assert r.segs["full"].excess > 0 and r.segs["full"].ir > 0
    assert set(r.checks) == {"excess_full", "excess_p1", "excess_p2", "ir"}
    assert max(r.sizes) == 20
