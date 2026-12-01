"""코인 시험 C1~C3 — 목표 비중·주 1회 판단·시뮬레이션·수집·판정 (네트워크·DB 없이)."""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import numpy as np
import pytest

from trader.marketdata.backend_client import BackendClient, BackendError
from trader.research.costs import CostParams
from trader.research.crypto import (
    collect_crypto,
    decision_days,
    momentum_weight,
    run_coin,
    simulate,
    trend_weight,
    vol_weight,
)
from trader.research.daily import Daily, read_daily

P = CostParams(
    commission_buy=Decimal("0.0005"),
    commission_sell=Decimal("0.0005"),
    sell_tax=Decimal("0"),
    slippage_bps=Decimal("10"),
)


def days(n: int, start: date = date(2017, 10, 1)) -> np.ndarray:
    return np.array([int((start + timedelta(days=i)).strftime("%Y%m%d")) for i in range(n)], dtype=np.int32)


def coin(close: np.ndarray, sym: str = "KRW-BTC", start: date = date(2017, 10, 1)) -> Daily:
    o = np.concatenate([[close[0]], close[:-1]])
    return Daily(
        sym,
        days(len(close), start),
        o,
        np.maximum(o, close),
        np.minimum(o, close),
        close,
        np.full(len(close), 10.0),
    )


def test_targets_use_only_past_and_have_expected_values() -> None:
    rng = np.random.default_rng(1)
    c = 1e7 * np.cumprod(1 + rng.normal(0.001, 0.03, 700))
    t1, t2, t3 = trend_weight(c), momentum_weight(c), vol_weight(c)
    assert np.isnan(t1[198]) and t1[199] in (0.0, 1.0)
    assert t2[40] == (1.0 if c[40] / c[12] - 1 > 0 else 0.0)
    ok = t3[np.isfinite(t3)]
    assert len(ok) > 0 and ok.min() >= 0.5 and ok.max() <= 1.0
    c2 = c.copy()
    c2[600:] *= 5
    for f in (trend_weight, momentum_weight, vol_weight):
        np.testing.assert_array_equal(np.nan_to_num(f(c)[:600], nan=-1), np.nan_to_num(f(c2)[:600], nan=-1))


def test_decision_days_are_sundays() -> None:
    d = days(14, date(2026, 11, 23))  # 월요일부터 2주
    assert [int(x) for x in d[decision_days(d)]] == [20261129, 20261206]


def test_simulate_moves_to_cash_and_back_at_next_open() -> None:
    c = np.array([100.0] * 10 + [110.0] * 10)
    d = coin(c)
    target = np.array([1.0] * 5 + [0.0] * 15)
    decide = np.zeros(20, dtype=bool)
    decide[7] = True  # 8 번째 봉 시가에 현금으로
    s = simulate(d, target, decide, 0, P, 0, 0.5)
    assert s.weight[5] == pytest.approx(1.0, abs=1e-6)  # 인덱스 6 봉 (시작 다음 봉부터 기록)
    assert s.weight[-1] == 0.0 and s.trades == 2
    # 현금으로 바꾼 뒤 가격이 올라도 가치는 그대로
    assert s.value[-1] == pytest.approx(s.value[8])


def test_buy_and_hold_equals_price_path_minus_entry_cost() -> None:
    c = np.linspace(100, 200, 50)
    d = coin(c)
    s = simulate(d, np.ones(50), np.zeros(50, dtype=bool), 0, P, 10, 0.5)
    cost = 0.0005 + 0.001
    assert s.value[-1] == pytest.approx(c[-1] / d.open[1] / (1 + cost), rel=1e-9)


def test_run_coin_on_a_boom_and_bust_market() -> None:
    rng = np.random.default_rng(7)
    up = rng.normal(0.004, 0.03, 900)
    down = rng.normal(-0.006, 0.05, 300)
    up2 = rng.normal(0.004, 0.03, 900)
    d = coin(1e7 * np.cumprod(1 + np.concatenate([up, down, up2])), start=date(2017, 10, 1))
    r = run_coin(d, P, (10, 20), split=20220401)
    assert set(r.checks) == {"C1", "C2", "C3"}
    bh = r.stats["full"]["BH"]
    assert r.stats["full"]["C1"].mdd > bh.mdd  # 긴 하락에서 추세 규칙은 낙폭이 덜하다
    assert r.trades["BH"] == 1


def test_collect_crypto_pages_back_and_writes_readable_csv(tmp_path: Path) -> None:
    pages = {
        None: (
            [
                {
                    "time": "2026-11-29T09:00:00+09:00",
                    "open": "1",
                    "high": "2",
                    "low": "1",
                    "close": "2",
                    "volume": "0.5",
                }
            ],
            "2026-11-29T00:00:00Z",
        ),
        "2026-11-29T00:00:00Z": (
            [
                {
                    "time": "2026-11-28T09:00:00+09:00",
                    "open": "1",
                    "high": "1",
                    "low": "1",
                    "close": "1",
                    "volume": "3",
                }
            ],
            "2026-11-28T00:00:00Z",
        ),
        "2026-11-28T00:00:00Z": ([], None),
    }

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.method == "GET" and req.url.path.endswith("/crypto/KRW-BTC/history")
        candles, nxt = pages[req.url.params.get("to")]
        return httpx.Response(200, text=json.dumps({"market": "KRW-BTC", "candles": candles, "nextTo": nxt}))

    client = BackendClient("http://be", transport=httpx.MockTransport(handler))
    out = tmp_path / "KRW-BTC.csv"
    assert asyncio.run(collect_crypto(client, "KRW-BTC", out)) == 2
    d = read_daily(out, "KRW-BTC")
    assert d.date.tolist() == [20261128, 20261129] and d.close.tolist() == [1.0, 2.0]


def test_client_rejects_unknown_market_format() -> None:
    client = BackendClient("http://be", transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(BackendError):
        asyncio.run(client.crypto_history("BTC/KRW"))
