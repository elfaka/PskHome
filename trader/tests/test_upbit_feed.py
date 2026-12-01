"""업비트 실시세 공급 (feed=upbit) — 백엔드 응답 → Quote, 중복 제거, 실패·대기 (네트워크 없이 MockTransport)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from trader.clock import SimClock
from trader.domain import Bar
from trader.engine import Engine, EngineConfig, StrategySlot
from trader.marketdata.backend_client import BackendClient, BackendError
from trader.marketdata.upbit_feed import MAX_BACKOFF_S, UpbitFeed
from trader.strategy.ma_cross import MovingAverageCross

T = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)


def trade(i: int, sec: int, price: int = 100_000_000, volume: str = "0.001") -> dict[str, Any]:
    return {
        "id": str(i),
        "time": (T + timedelta(seconds=sec)).isoformat().replace("+00:00", "Z"),
        "price": str(price),
        "volume": volume,
        "side": "BUY",
    }


class Backend:
    """백엔드 /api/crypto 흉내 — 호출마다 다음 체결 묶음을 준다."""

    def __init__(self) -> None:
        self.rounds: dict[str, list[list[dict[str, Any]]]] = {"KRW-BTC": [], "KRW-ETH": []}
        self.fail: set[str] = set()
        self.paths: list[str] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        assert req.method == "GET"
        self.paths.append(req.url.path)
        market = req.url.path.split("/")[3]
        if market in self.fail:
            return httpx.Response(503)
        if req.url.path.endswith("/trades"):
            rounds = self.rounds[market]
            trades = rounds.pop(0) if rounds else []
            return httpx.Response(200, text=json.dumps({"market": market, "trades": trades}))
        if req.url.path.endswith("/orderbook"):
            book = {
                "market": market,
                "time": T.isoformat(),
                "bids": [{"price": "99999000", "size": "1"}],
                "asks": [{"price": "100001000", "size": "2"}],
            }
            return httpx.Response(200, text=json.dumps(book))
        if req.url.path.endswith("/candles"):
            candles = [
                {
                    "time": (T + timedelta(minutes=i)).isoformat(),
                    "open": "1",
                    "high": "2",
                    "low": "1",
                    "close": "2",
                    "volume": "0.5",
                }
                for i in range(3)
            ]
            return httpx.Response(
                200, text=json.dumps({"market": market, "interval": "1m", "candles": candles, "nextTo": None})
            )
        return httpx.Response(404)


def feed(backend: Backend, symbols: tuple[str, ...] = ("KRW-BTC",)) -> UpbitFeed:
    client = BackendClient("http://be", transport=httpx.MockTransport(backend.handler))
    return UpbitFeed(client=client, symbols=list(symbols), poll_seconds=2)


async def test_first_poll_emits_only_the_latest_trade_then_only_new_ones() -> None:
    be = Backend()
    be.rounds["KRW-BTC"] = [
        [trade(1, 0), trade(2, 1), trade(3, 2, price=100_002_000)],
        [trade(2, 1), trade(3, 2), trade(4, 3, volume="0.00012345"), trade(5, 3, volume="0.5")],
        [trade(4, 3), trade(5, 3)],
    ]
    f = feed(be)
    first = await f.poll_once()
    assert [(q.price, q.ts) for q in first] == [(Decimal(100_002_000), T + timedelta(seconds=2))]
    assert (
        first[0].bid == Decimal(99_999_000)
        and first[0].ask == Decimal(100_001_000)
        and first[0].source == "upbit"
    )
    second = await f.poll_once()
    # 같은 초·같은 가격 체결도 체결 번호가 다르면 따로 낸다
    assert [q.volume for q in second] == [Decimal("0.00012345"), Decimal("0.5")]
    assert await f.poll_once() == []
    assert all(p.startswith("/api/crypto/KRW-BTC/") for p in be.paths)


async def test_failures_skip_the_round_and_back_off_when_every_market_fails() -> None:
    be = Backend()
    be.rounds["KRW-ETH"] = [[trade(1, 0)]]
    be.fail = {"KRW-BTC"}
    f = feed(be, ("KRW-BTC", "KRW-ETH"))
    got = await f.poll_once()
    assert [q.symbol for q in got] == ["KRW-ETH"]
    assert f._backoff == 0  # 한 마켓이라도 되면 늘리지 않는다
    be.fail = {"KRW-BTC", "KRW-ETH"}
    for _ in range(10):
        assert await f.poll_once() == []
    assert f._backoff == MAX_BACKOFF_S


async def test_bad_market_codes_never_reach_the_network() -> None:
    be = Backend()
    client = BackendClient("http://be", transport=httpx.MockTransport(be.handler))
    with pytest.raises(BackendError):
        await client.trades("005930")
    with pytest.raises(BackendError):
        await client.orderbook("KRW-BTC/../orders")
    assert be.paths == []


async def test_engine_warms_indicators_from_backend_candles_when_db_is_empty() -> None:
    be = Backend()
    client = BackendClient("http://be", transport=httpx.MockTransport(be.handler))

    async def candles(sym: str) -> list[Bar]:
        raw, _ = await client.candles_1m(sym)
        from trader.marketdata.backend_client import dec, parse_ts

        return [
            Bar(
                sym,
                60,
                parse_ts(c["time"]),
                dec(c["open"]),
                dec(c["high"]),
                dec(c["low"]),
                dec(c["close"]),
                dec(c["volume"]),
            )
            for c in raw
        ]

    store = MagicMock()
    store.recent_bars.return_value = []
    eng = Engine(
        cfg=EngineConfig(
            symbols=["KRW-BTC"],
            bar_interval_s=60,
            max_missing_bars=2,
            quote_flush_size=10,
            killswitch_poll_s=1,
            health_check_s=60,
        ),
        store=store,
        broker=MagicMock(),
        clock=SimClock(T + timedelta(minutes=2, seconds=30)),  # 14:02:30 KST 기준 → 14:02 봉은 진행 중
        lock=None,
        strategies=[StrategySlot(MovingAverageCross(3, 8, Decimal(1_000_000)), False)],
        risk=MagicMock(),
        account_id=1,
        candles=candles,
    )
    await eng._warm_up()
    snap = eng.indicators["KRW-BTC"].last
    assert snap is not None and snap.bars == 2  # 진행 중인 마지막 봉은 쓰지 않는다
    assert be.paths == ["/api/crypto/KRW-BTC/candles"]
