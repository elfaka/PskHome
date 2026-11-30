"""학습용 1분봉 수집 (`trader ml collect`) — 가짜 백엔드로, 네트워크·DB 없이."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from trader.clock import KST
from trader.marketdata.stocksim_client import StockSimClient, StockSimError
from trader.ml.collect import collect, collect_symbol, file_for, load_rows

END = datetime(2026, 11, 27, 15, 29, tzinfo=KST)


class FakeHistory:
    """최신순 분봉 `count` 개를 갖고, before(포함) 이전 200개씩 준다. 백엔드처럼 오래된 것부터 돌려준다."""

    def __init__(self, count: int, *, end: datetime = END, price: str = "70000") -> None:
        self.times = [end - timedelta(minutes=i) for i in range(count)]
        self.price = price
        self.calls: list[tuple[str, str | None]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        before = request.url.params.get("before")
        self.calls.append((request.url.path, before))
        start = (
            0
            if before is None
            else next(
                (i for i, t in enumerate(self.times) if t <= datetime.fromisoformat(before)), len(self.times)
            )
        )
        page = self.times[start : start + 200]
        nxt = self.times[start + 200].isoformat() if start + 200 < len(self.times) else None
        candles = [
            {
                "time": t.isoformat(),
                "open": self.price,
                "high": self.price,
                "low": self.price,
                "close": self.price,
                "volume": "10",
            }
            for t in reversed(page)
        ]
        symbol = (
            request.url.path.split("/")[-1]
            if "/history/" in request.url.path
            else request.url.path.split("/")[-2]
        )
        return httpx.Response(
            200,
            text=json.dumps(
                {"symbol": symbol, "interval": "1m", "candles": candles, "nextBefore": nxt if page else None}
            ),
        )

    def client(self) -> StockSimClient:
        return StockSimClient("http://be", transport=httpx.MockTransport(self.handler))


async def nosleep(_: float) -> None:
    return None


async def run(fake: FakeHistory, tmp: Path, **kw: object) -> object:
    client = fake.client()
    try:
        return await collect_symbol(
            lambda b: client.history_1m("005930", b),
            "005930",
            index=False,
            out_dir=tmp,
            sleep=nosleep,
            **kw,  # type: ignore[arg-type]
        )
    finally:
        await client.close()


async def test_walks_back_until_there_is_no_more_history(tmp_path: Path) -> None:
    fake = FakeHistory(450)
    r = await run(fake, tmp_path)
    assert r.total == 450 and r.added == 450 and r.pages == 3 and r.stopped == "end"  # type: ignore[attr-defined]
    rows = load_rows(file_for(tmp_path, "005930", index=False))
    assert set(rows) == set(fake.times)  # 시각 비교는 시간대와 무관
    # 값은 받은 문자열 그대로 (float 을 거치지 않는다)
    assert all(Decimal(v[4]) == Decimal("70000") for v in rows.values())


async def test_resume_gets_only_new_bars_then_older_ones(tmp_path: Path) -> None:
    await run(FakeHistory(300), tmp_path, max_pages=1)  # 최신 200개만
    assert len(load_rows(file_for(tmp_path, "005930", index=False))) == 200

    # 그사이 새 봉 30개가 생겼다 — 이어 받기: 새 봉은 최신 1페이지로, 과거는 가진 가장 오래된 봉 이전부터
    fake = FakeHistory(330, end=END + timedelta(minutes=30))
    r = await run(fake, tmp_path)
    assert r.total == 330 and r.added == 130 and r.stopped == "end"  # type: ignore[attr-defined]
    assert fake.calls[0][1] is None  # 새 봉
    oldest_kept = END - timedelta(minutes=199)
    assert datetime.fromisoformat(fake.calls[1][1] or "") == oldest_kept  # 과거는 가진 가장 오래된 봉부터


async def test_stops_at_since_and_max_pages(tmp_path: Path) -> None:
    # 하루 = 1440분이라 5000분이면 3일 넘게 과거
    r = await run(FakeHistory(5000), tmp_path / "a", since=date(2026, 11, 27))
    assert r.stopped == "since"  # type: ignore[attr-defined]
    r = await run(FakeHistory(5000), tmp_path / "b", max_pages=2)
    assert r.stopped == "max_pages" and r.total == 400  # type: ignore[attr-defined]


async def test_saves_what_it_got_when_the_backend_fails(tmp_path: Path) -> None:
    fake = FakeHistory(600)
    n = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        n["calls"] += 1
        return fake.handler(request) if n["calls"] == 1 else httpx.Response(503)

    client = StockSimClient("http://be", transport=httpx.MockTransport(handler))
    r = await collect_symbol(
        lambda b: client.history_1m("005930", b), "005930", index=False, out_dir=tmp_path, sleep=nosleep
    )
    await client.close()
    assert r.stopped.startswith("error") and r.total == 200
    assert len(load_rows(file_for(tmp_path, "005930", index=False))) == 200


async def test_index_uses_market_path_and_keeps_decimals(tmp_path: Path) -> None:
    fake = FakeHistory(10, price="2650.31")
    results = await collect(
        fake.client(), symbols=[], indexes=["KOSPI"], out_dir=tmp_path, since=None, max_pages=5, pause_s=0
    )
    assert fake.calls[0][0] == "/api/stocksim/market/KOSPI/history"
    assert results[0].index and results[0].total == 10
    rows = load_rows(file_for(tmp_path, "KOSPI", index=True))
    assert {v[4] for v in rows.values()} == {"2650.31"}


async def test_client_rejects_bad_symbols_and_payloads() -> None:
    client = FakeHistory(1).client()
    with pytest.raises(StockSimError):
        await client.history_1m("../orders")
    await client.close()
    bad = StockSimClient(
        "http://be", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"candles": "x"}))
    )
    with pytest.raises(StockSimError):
        await bad.history_1m("005930")
    await bad.close()
