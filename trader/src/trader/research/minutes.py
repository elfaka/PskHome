"""코인 1분봉 수집 (분봉 ML 시험 M-1, docs/crypto-ml-plan.md) — `trader research crypto-minutes-collect`.

- 백엔드 `/api/crypto/:market/candles?to=` (업비트 공개 1분봉, 200개씩, 키 없음)를 과거로 이어 받는다.
  개발 PC 가 거래소에 직접 붙지 않는다 (엔진과 같은 원칙).
- **운영 엔진 시세 보호**: 운영 백엔드의 업비트 호출 한도를 엔진과 함께 쓰므로 요청 간격을 `min_interval` 이상 둔다
  (기본 0.34초 = 초당 3회 이하). 실패하면 점점 길게 기다렸다 다시 시도한다.
- **이어받기**: 받는 중에는 `<마켓>.parts.csv` 에 페이지를 덧붙인다. 중단 뒤 다시 실행하면 그 파일의 가장 오래된 봉 이전부터 계속한다.
  다 받으면 정렬·중복 제거해 `<마켓>.csv.gz` 로 쓰고 parts 를 지운다.
- **갱신**: 완성 파일이 있으면 지금부터 그 파일의 마지막 봉까지만 받아 합친다.
- 업비트는 거래가 없던 분의 봉을 주지 않는다 — 빈 분은 채우지 않고 그대로 둔다 (점검 보고서에 빠진 분 비율을 남긴다).

저장 형식: time(KST ISO, 봉 시작),open,high,low,close,volume — 오래된 것부터, 같은 분은 한 줄. 값은 백엔드가 준 문자열 그대로.
"""

from __future__ import annotations

import asyncio
import csv
import gzip
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

from trader.marketdata.backend_client import BackendError, parse_ts

log = logging.getLogger(__name__)

FIELDS = ("time", "open", "high", "low", "close", "volume")
MINUTE = timedelta(minutes=1)

Fetch = Callable[[str, str | None], Awaitable[tuple[list[dict[str, Any]], str | None]]]
Row = tuple[str, str, str, str, str, str]


def _row(c: dict[str, Any]) -> Row:
    return (str(c["time"]), *(str(c[k]) for k in FIELDS[1:]))  # type: ignore[return-value]


def _read_rows(path: Path) -> list[Row]:
    if not path.exists():
        return []
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", newline="") as f:
        r = csv.reader(f)
        next(r, None)
        return [tuple(x) for x in r if len(x) == len(FIELDS)]  # type: ignore[misc]


def _merge(rows: Iterable[Row]) -> list[Row]:
    """같은 분(시각)은 뒤의 값으로 한 줄, 시각 순으로."""
    by_time: dict[datetime, Row] = {}
    for r in rows:
        by_time[parse_ts(r[0])] = r
    return [by_time[t] for t in sorted(by_time)]


def _write_gz(path: Path, rows: list[Row]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        w.writerows(rows)
    tmp.replace(path)


@dataclass
class Pacer:
    """요청 사이 간격을 지킨다 (운영 백엔드의 업비트 호출 한도를 엔진과 나눠 쓴다)."""

    min_interval: float
    _last: float = 0.0

    async def wait(self) -> None:
        gap = self.min_interval - (time.monotonic() - self._last)
        if gap > 0:
            await asyncio.sleep(gap)
        self._last = time.monotonic()


async def _page(
    fetch: Fetch, market: str, to: str | None, pacer: Pacer, *, retries: int = 6
) -> tuple[list[Row], str | None]:
    delay = 2.0
    for attempt in range(retries + 1):
        await pacer.wait()
        try:
            raw, nxt = await fetch(market, to)
            return [_row(c) for c in raw], nxt
        except BackendError as e:
            if attempt == retries:
                raise
            log.warning(
                "candles page failed — retry", extra={"fields": {"to": to, "err": str(e), "wait_s": delay}}
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60.0)
    raise AssertionError("unreachable")


@dataclass(frozen=True)
class CollectResult:
    market: str
    rows: int
    first: str | None
    last: str | None
    pages: int


async def collect_minutes(
    fetch: Fetch,
    market: str,
    out_dir: Path,
    *,
    min_interval: float = 0.34,
    max_pages: int | None = None,
    progress_every: int = 200,
) -> CollectResult:
    """1분봉을 처음까지(또는 완성 파일의 마지막 봉까지) 받는다. max_pages 에서 멈추면 다음 실행이 이어받는다."""
    out_dir.mkdir(parents=True, exist_ok=True)
    final = out_dir / f"{market}.csv.gz"
    parts = out_dir / f"{market}.parts.csv"
    pacer = Pacer(min_interval)
    existing = _read_rows(final)
    stop_at = parse_ts(existing[-1][0]) if existing else None  # 갱신: 완성 파일의 마지막 봉까지

    pending = _read_rows(parts)
    to: str | None = None
    if pending and stop_at is None:
        oldest = min(parse_ts(r[0]) for r in pending)
        to = oldest.astimezone(UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )  # 그 봉 이전부터 (to 는 그 시각 미만, 백엔드 nextTo 와 같은 형식)
        log.info("resume", extra={"fields": {"market": market, "from": to, "rows": len(pending)}})

    pages = 0
    done = False
    new_parts = not parts.exists()
    with parts.open("a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if new_parts:
            w.writerow(FIELDS)
        while not done:
            rows, nxt = await _page(fetch, market, to, pacer)
            pages += 1
            if stop_at is not None:
                rows = [r for r in rows if parse_ts(r[0]) > stop_at]
                done = len(rows) == 0 or nxt is None
            if rows:
                w.writerows(rows)
                f.flush()
            if not rows and stop_at is None:
                done = True  # 더 과거 봉이 없다 (마켓 시작)
            if nxt is None:
                done = True
            to = nxt
            if pages % progress_every == 0:
                log.info(
                    "collecting",
                    extra={
                        "fields": {"market": market, "pages": pages, "oldest": rows[0][0] if rows else None}
                    },
                )
            if max_pages is not None and pages >= max_pages and not done:
                log.info(
                    "paused — run again to continue", extra={"fields": {"market": market, "pages": pages}}
                )
                return CollectResult(market, len(_read_rows(parts)), None, None, pages)

    merged = _merge([*existing, *_read_rows(parts)])
    _write_gz(final, merged)
    parts.unlink()
    return CollectResult(
        market, len(merged), merged[0][0] if merged else None, merged[-1][0] if merged else None, pages
    )


@dataclass(frozen=True)
class Coverage:
    market: str
    rows: int
    first: str | None
    last: str | None
    expected_minutes: int
    missing_ratio: float
    duplicates: int
    longest_gap_minutes: int
    longest_gap_at: str | None
    missing_by_year: dict[int, float]


def coverage(path: Path, market: str) -> Coverage:
    """빠진 분 비율·가장 긴 공백·중복 (거래가 없던 분은 업비트가 봉을 주지 않는다)."""
    rows = _read_rows(path)
    times = [parse_ts(r[0]) for r in rows]
    dup = len(times) - len(set(times))
    if not times:
        return Coverage(market, 0, None, None, 0, 1.0, dup, 0, None, {})
    times = sorted(set(times))
    expected = int((times[-1] - times[0]) / MINUTE) + 1
    gap, gap_at = 0, None
    have_by_year: dict[int, int] = {}
    for a, b in pairwise(times):
        g = int((b - a) / MINUTE) - 1
        if g > gap:
            gap, gap_at = g, a.isoformat()
    for t in times:
        have_by_year[t.year] = have_by_year.get(t.year, 0) + 1
    by_year: dict[int, float] = {}
    for y, n in have_by_year.items():
        start = max(times[0], datetime(y, 1, 1, tzinfo=times[0].tzinfo))
        end = min(times[-1], datetime(y, 12, 31, 23, 59, tzinfo=times[0].tzinfo))
        total = int((end - start) / MINUTE) + 1
        by_year[y] = round(1 - n / total, 4) if total > 0 else 0.0
    return Coverage(
        market,
        len(rows),
        rows[0][0],
        rows[-1][0],
        expected,
        round(1 - len(times) / expected, 4),
        dup,
        gap,
        gap_at,
        by_year,
    )
