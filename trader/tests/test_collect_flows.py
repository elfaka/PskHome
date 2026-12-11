"""투자자 동향·공매도 일별 과거 수집 (`trader collect --kind flows`) — 가짜 백엔드로, 네트워크·DB 없이."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from trader.collect_flows import INVESTOR_COLUMNS, collect_flow_symbol, collect_flows, file_for, load
from trader.marketdata.stocksim_client import ALLOWED_PATHS, StockSimClient, StockSimError, allowed_path

TODAY = date(2026, 12, 11)


def investor(d: date, net: int = 5) -> dict[str, Any]:
    return {
        "date": d.isoformat(),
        "updatedAt": f"{d.isoformat()}T18:00:00+09:00",
        "individual": {"buy": "10", "sell": "8", "net": "2"},
        "foreigner": {"buy": "20", "sell": str(20 - net), "net": str(net)},
        "institution": {"buy": "3", "sell": "4", "net": "-1"},
        "otherCorporation": None,
        "foreignerHolding": {"quantity": "100", "limit": "1000", "rate": "0.1"},
    }


class FakeFlows:
    """오늘(TODAY)부터 거꾸로 count 일. until(포함) 이전 100일씩, 오래된 것부터."""

    def __init__(self, count: int) -> None:
        self.days = [TODAY - timedelta(days=i) for i in range(count)]
        self.calls: list[tuple[str, str | None]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        until = request.url.params.get("until")
        self.calls.append((request.url.path, until))
        start = (
            0
            if until is None
            else next((i for i, d in enumerate(self.days) if d <= date.fromisoformat(until)), len(self.days))
        )
        page = self.days[start : start + 100]
        nxt = self.days[start + 100].isoformat() if start + 100 < len(self.days) else None
        if "short-selling" in request.url.path:
            recs = [
                {
                    "date": d.isoformat(),
                    "volume": "7",
                    "amount": "700",
                    "volumeRate": "0.01",
                    "amountRate": None,
                }
                for d in reversed(page)
            ]
        else:
            recs = [investor(d) for d in reversed(page)]
        return httpx.Response(
            200, text=json.dumps({"symbol": "005930", "records": recs, "nextUntil": nxt if page else None})
        )


def client_for(fake: FakeFlows) -> StockSimClient:
    return StockSimClient("http://be", transport=httpx.MockTransport(fake.handler))


async def test_walks_back_to_the_end_and_skips_today(tmp_path: Path) -> None:
    fake = FakeFlows(250)
    c = client_for(fake)

    async def fetch(until: str | None) -> Any:
        return await c.flow_history("005930", "investors", until)

    r = await collect_flow_symbol(fetch, "005930", "investors", out_dir=tmp_path, today=TODAY, pause_s=0)
    assert r.stopped == "end" and r.pages == 3
    rows = load(file_for(tmp_path, "005930", "investors"), INVESTOR_COLUMNS)
    assert len(rows) == 249 and TODAY.isoformat() not in rows  # 오늘(잠정치)은 저장하지 않는다
    assert rows["2026-12-10"] == (
        "2026-12-10",
        "10",
        "8",
        "2",
        "20",
        "15",
        "5",
        "3",
        "4",
        "-1",
        "",
        "100",
        "1000",
        "0.1",
    )
    assert all(p.endswith("/api/stocksim/stocks/005930/investors/history") for p, _ in fake.calls)


async def test_resume_fetches_only_new_days_then_checks_the_past(tmp_path: Path) -> None:
    fake = FakeFlows(150)
    c = client_for(fake)

    async def fetch(until: str | None) -> Any:
        return await c.flow_history("005930", "investors", until)

    await collect_flow_symbol(
        fetch, "005930", "investors", out_dir=tmp_path, today=TODAY - timedelta(days=3), pause_s=0
    )
    fake.calls.clear()
    r = await collect_flow_symbol(fetch, "005930", "investors", out_dir=tmp_path, today=TODAY, pause_s=0)
    assert r.added == 3  # 12-08·09·10 (오늘은 빼고)
    # 최신 1페이지 + 가진 가장 오래된 날 전날부터 과거 1페이지(빈 페이지 → 끝)
    assert [u for _, u in fake.calls] == [None, (TODAY - timedelta(days=150)).isoformat()]


async def test_short_selling_rows_and_both_kinds(tmp_path: Path) -> None:
    fake = FakeFlows(30)
    res = await collect_flows(
        client_for(fake),
        symbols=["005930"],
        kinds=("investors", "short-selling"),
        out_dir=tmp_path,
        today=TODAY,
        max_pages=10,
        pause_s=0,
    )
    assert [r.kind for r in res] == ["investors", "short-selling"]
    short = (tmp_path / "short" / "005930.csv").read_text(encoding="utf-8").splitlines()
    assert short[0] == "date,volume,amount,volume_rate,amount_rate"
    assert short[-1] == "2026-12-10,7,700,0.01,"


async def test_client_rejects_bad_arguments_and_paths_are_allowed() -> None:
    c = StockSimClient("http://be", transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(StockSimError):
        await c.flow_history("005930", "orders")
    with pytest.raises(StockSimError):
        await c.flow_history("../x", "investors")
    with pytest.raises(StockSimError):
        await c.flow_history("005930", "investors", "2026/12/01")
    assert "/stocks/{symbol}/investors/history" in ALLOWED_PATHS
    assert allowed_path("/stocks/005930/short-selling/history")
    assert not allowed_path("/stocks/../short-selling/history")


async def test_failure_keeps_what_was_received(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("trader.collect_flows.RETRY_WAITS", ())
    calls = 0

    async def fetch(until: str | None) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            return [investor(TODAY - timedelta(days=1))], "2026-12-09"
        raise StockSimError("HTTP 503")

    async def no_sleep(_: float) -> None:
        return None

    r = await collect_flow_symbol(fetch, "005930", "investors", out_dir=tmp_path, today=TODAY, sleep=no_sleep)
    assert r.stopped.startswith("error") and r.total == 1
