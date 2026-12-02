"""1분봉 수집 (분봉 ML 시험 M-1) — 가짜 백엔드로: 과거로 이어 받기, 중단 뒤 이어받기, 갱신, 재시도, 요청 간격, 빠진 분 점검."""

from __future__ import annotations

import gzip
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from trader.marketdata.backend_client import BackendError, parse_ts
from trader.research.minutes import collect_minutes, coverage

KST_FMT = "%Y-%m-%dT%H:%M:%S+09:00"
START = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)


class FakeBackend:
    """업비트처럼: to 미만의 봉을 최신순으로 최대 page 개 → 오래된 것부터 돌려주고 nextTo = 가장 오래된 봉 시각."""

    def __init__(self, minutes: list[datetime], page: int = 5, fail_times: int = 0) -> None:
        self.minutes = sorted(minutes)
        self.page = page
        self.calls: list[str | None] = []
        self.fail_times = fail_times

    async def fetch(self, market: str, to: str | None) -> tuple[list[dict[str, Any]], str | None]:
        self.calls.append(to)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise BackendError("HTTP 503")
        limit = parse_ts(to) if to else datetime.max.replace(tzinfo=UTC)
        older = [t for t in self.minutes if t < limit][-self.page :]
        candles = [
            {
                "time": (t + timedelta(hours=9)).strftime(KST_FMT),
                "open": "1",
                "high": "2",
                "low": "0.5",
                "close": "1.5",
                "volume": "0.1",
            }
            for t in older
        ]
        nxt = older[0].strftime("%Y-%m-%dT%H:%M:%SZ") if older else None
        return candles, nxt


def minutes_range(n: int, skip: set[int] | None = None) -> list[datetime]:
    return [START + timedelta(minutes=i) for i in range(n) if i not in (skip or set())]


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)

    monkeypatch.setattr("trader.research.minutes.asyncio.sleep", fake_sleep)
    return slept


def rows(path: Path) -> list[list[str]]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return [line.strip().split(",") for line in f][1:]


async def test_collects_back_to_the_start_sorted_without_duplicates(tmp_path: Path) -> None:
    fb = FakeBackend(minutes_range(23), page=5)
    r = await collect_minutes(fb.fetch, "KRW-BTC", tmp_path, min_interval=0)
    got = rows(tmp_path / "KRW-BTC.csv.gz")
    assert r.rows == 23 and len(got) == 23
    times = [parse_ts(x[0]) for x in got]
    assert times == sorted(times) and len(set(times)) == 23
    assert times[0] == START
    assert not (tmp_path / "KRW-BTC.parts.csv").exists()
    assert fb.calls[0] is None  # 처음은 가장 최근부터


async def test_pause_and_resume_continues_from_the_oldest_collected(tmp_path: Path) -> None:
    fb = FakeBackend(minutes_range(30), page=5)
    first = await collect_minutes(fb.fetch, "KRW-BTC", tmp_path, min_interval=0, max_pages=2)
    assert first.rows == 10 and (tmp_path / "KRW-BTC.parts.csv").exists()
    assert not (tmp_path / "KRW-BTC.csv.gz").exists()
    fb.calls.clear()
    await collect_minutes(fb.fetch, "KRW-BTC", tmp_path, min_interval=0)
    # 이어받기는 이미 받은 가장 오래된 봉(20분째) 미만부터
    assert fb.calls[0] == (START + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert len(rows(tmp_path / "KRW-BTC.csv.gz")) == 30


async def test_update_fetches_only_newer_minutes(tmp_path: Path) -> None:
    fb = FakeBackend(minutes_range(12), page=5)
    await collect_minutes(fb.fetch, "KRW-BTC", tmp_path, min_interval=0)
    fb.minutes = minutes_range(20)  # 시간이 흘러 8분이 더 생겼다
    fb.calls.clear()
    r = await collect_minutes(fb.fetch, "KRW-BTC", tmp_path, min_interval=0)
    assert r.rows == 20
    assert len(fb.calls) <= 3  # 처음까지 다시 받지 않는다


async def test_retries_backend_errors_with_backoff(tmp_path: Path, no_sleep: list[float]) -> None:
    fb = FakeBackend(minutes_range(4), page=5, fail_times=2)
    r = await collect_minutes(fb.fetch, "KRW-BTC", tmp_path, min_interval=0)
    assert r.rows == 4
    assert [s for s in no_sleep if s >= 2] == [2.0, 4.0]


async def test_keeps_the_request_interval(tmp_path: Path, no_sleep: list[float]) -> None:
    fb = FakeBackend(minutes_range(15), page=5)
    await collect_minutes(fb.fetch, "KRW-BTC", tmp_path, min_interval=0.34)
    # 연달아 부를 때마다 간격을 채우려고 기다린다 (운영 엔진 시세 보호)
    assert len([s for s in no_sleep if 0 < s <= 0.34]) >= len(fb.calls) - 1


async def test_coverage_reports_missing_minutes_and_longest_gap(tmp_path: Path) -> None:
    fb = FakeBackend(minutes_range(20, skip={5, 6, 7, 12}), page=6)
    await collect_minutes(fb.fetch, "KRW-ETH", tmp_path, min_interval=0)
    cov = coverage(tmp_path / "KRW-ETH.csv.gz", "KRW-ETH")
    assert cov.rows == 16 and cov.expected_minutes == 20 and cov.duplicates == 0
    assert cov.missing_ratio == pytest.approx(0.2)
    assert cov.longest_gap_minutes == 3
