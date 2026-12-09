"""학습·검증용 1분봉·일봉 과거 기록 모으기 (`trader ml collect`, 일봉은 `--interval 1d` → 기본 저장 위치 data/daily).

백엔드 stocksim `history` API 를 과거 쪽으로 한 페이지(최대 200개)씩 이어 불러 종목별 CSV 로 저장한다.
- 파일: <out>/stocks/<종목>.csv, <out>/index/<지수>.csv — 열 time,open,high,low,close,volume (값은 받은 문자열 그대로)
- 이어 받기: 파일이 있으면 ① 최신부터 가진 가장 최근 봉까지 새 봉을 받고 ② 가진 가장 오래된 봉보다 과거를 받는다
- 같은 시각의 봉은 하나만 (새로 받은 값으로). 정규장 밖 봉(NXT)도 원본 그대로 둔다 — 거르기는 학습 단계에서
- 멈춤: 더 과거가 없음(빈 페이지·nextBefore 없음) · since 보다 과거 · 페이지 수 한도 · 진행이 없음
- 일시 실패(백엔드 503·연결 오류)는 쉬었다가 다시 시도한다 (RETRY_WAITS). 그래도 안 되면 그 종목을 멈추고 받은 것은 저장한다

운영 DB 에는 쓰지 않는다. 토스 한도는 백엔드와 운영 엔진이 같이 쓰므로 페이지 사이를 쉰다 (장 마감 뒤에 돌린다).
"""

from __future__ import annotations

import asyncio
import csv
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from trader.clock import KST, kst_trade_date
from trader.marketdata.stocksim_client import StockSimClient, StockSimError, parse_ts

log = logging.getLogger(__name__)

COLUMNS = ("time", "open", "high", "low", "close", "volume")
# 실패 뒤 다시 시도하기 전 쉬는 초 (토스 한도·일시 장애가 풀릴 시간을 준다)
RETRY_WAITS = (5.0, 15.0, 30.0, 60.0)

Row = tuple[str, str, str, str, str, str]
FetchPage = Callable[[str | None], Awaitable[tuple[list[dict[str, Any]], str | None]]]


@dataclass(frozen=True, slots=True)
class CollectResult:
    symbol: str
    index: bool
    path: Path
    added: int
    total: int
    pages: int
    oldest: datetime | None
    newest: datetime | None
    # "end" 더 과거 없음 · "since" 기준일 도달 · "max_pages" · "stalled" · "error: ..."
    stopped: str


def file_for(out_dir: Path, symbol: str, *, index: bool) -> Path:
    return out_dir / ("index" if index else "stocks") / f"{symbol}.csv"


def load_rows(path: Path) -> dict[datetime, Row]:
    if not path.exists():
        return {}
    rows: dict[datetime, Row] = {}
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if header is None:
            return {}
        if tuple(header) != COLUMNS:
            raise ValueError(f"{path}: 열이 다르다 {header}")
        for r in reader:
            if len(r) != len(COLUMNS):
                raise ValueError(f"{path}: 열 개수 오류 {r}")
            rows[parse_ts(r[0])] = (r[0], r[1], r[2], r[3], r[4], r[5])
    return rows


def save_rows(path: Path, rows: dict[datetime, Row]) -> None:
    """임시 파일에 쓰고 바꿔 넣는다 (중간에 끊겨도 기존 파일이 깨지지 않게)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        for k in sorted(rows):
            w.writerow(rows[k])
    os.replace(tmp, path)


def _to_row(c: dict[str, Any]) -> tuple[datetime, Row]:
    try:
        ts = parse_ts(c["time"])
        values = tuple(str(c[k]) for k in COLUMNS[1:])
        for v in values:
            if not Decimal(v).is_finite() or Decimal(v) < 0:
                raise StockSimError(f"값 오류: {c!r}")
    except (KeyError, TypeError, InvalidOperation) as e:
        raise StockSimError(f"봉 형식 오류: {c!r}") from e
    return ts, (str(c["time"]), *values)  # type: ignore[return-value]


async def collect_symbol(
    fetch: FetchPage,
    symbol: str,
    *,
    index: bool,
    out_dir: Path,
    since: date | None = None,
    max_pages: int = 500,
    pause_s: float = 0.3,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> CollectResult:
    path = file_for(out_dir, symbol, index=index)
    rows = load_rows(path)
    start_count = len(rows)
    pages = 0
    stopped = "end"

    def add(candles: list[dict[str, Any]]) -> list[datetime]:
        got = []
        for c in candles:
            ts, row = _to_row(c)
            rows[ts] = row
            got.append(ts)
        return got

    async def page(before: str | None) -> tuple[list[datetime], str | None]:
        nonlocal pages
        if pages > 0:
            await sleep(pause_s)
        for wait in (*RETRY_WAITS, None):
            try:
                candles, nxt = await fetch(before)
                break
            except StockSimError as e:
                if wait is None:
                    raise
                log.warning(
                    "collect retry", extra={"fields": {"symbol": symbol, "wait_s": wait, "err": str(e)[:120]}}
                )
                await sleep(wait)
        pages += 1
        return add(candles), nxt

    try:
        # ① 새 봉 — 최신부터, 가진 가장 최근 봉에 닿을 때까지
        if rows:
            newest = max(rows)
            before: str | None = None
            while True:
                if pages >= max_pages:
                    stopped = "max_pages"
                    break
                got, nxt = await page(before)
                if not got or nxt is None or min(got) <= newest:
                    break
                before = nxt
        # ② 과거 — 가진 가장 오래된 봉보다 이전
        if stopped != "max_pages":
            before = min(rows).astimezone(KST).isoformat() if rows else None
            while True:
                if pages >= max_pages:
                    stopped = "max_pages"
                    break
                oldest_before = min(rows) if rows else None
                got, nxt = await page(before)
                if not got or nxt is None:
                    stopped = "end"
                    break
                if since is not None and kst_trade_date(min(got)) < since:
                    stopped = "since"
                    break
                if oldest_before is not None and min(rows) >= oldest_before:
                    stopped = "stalled"  # 더 과거로 가지 못했다
                    break
                before = nxt
    except (StockSimError, ValueError) as e:
        stopped = f"error: {e}"[:200]
        log.warning("collect failed", extra={"fields": {"symbol": symbol, "err": str(e)[:200]}})
    finally:
        if rows:
            save_rows(path, rows)

    return CollectResult(
        symbol=symbol,
        index=index,
        path=path,
        added=len(rows) - start_count,
        total=len(rows),
        pages=pages,
        oldest=min(rows) if rows else None,
        newest=max(rows) if rows else None,
        stopped=stopped,
    )


def common_stocks(listed: list[dict[str, Any]]) -> list[str]:
    """상장 목록에서 보통주만 (ETF·ETN·리츠 등 STOCK 아닌 것, 우선주, 스팩 제외). 종목 코드 순."""
    out = {
        str(s["symbol"])
        for s in listed
        if s.get("securityType") == "STOCK"
        and s.get("isCommonShare") is True
        and "스팩" not in str(s.get("name", ""))
        and isinstance(s.get("symbol"), str)
    }
    return sorted(out)


async def collect(
    client: StockSimClient,
    *,
    symbols: list[str],
    indexes: list[str],
    out_dir: Path,
    since: date | None,
    max_pages: int,
    pause_s: float,
    interval: str = "1m",
) -> list[CollectResult]:
    """종목·지수를 차례로 받는다 (동시에 받지 않는다 — 토스 한도를 운영과 나눠 쓴다)."""
    results = []
    try:
        for sym, is_index in [(s, False) for s in symbols] + [(s, True) for s in indexes]:

            def fetch(before: str | None, sym: str = sym, is_index: bool = is_index) -> Any:
                return client.history(sym, before, index=is_index, interval=interval)

            r = await collect_symbol(
                fetch, sym, index=is_index, out_dir=out_dir, since=since, max_pages=max_pages, pause_s=pause_s
            )
            results.append(r)
            print(format_result(r), flush=True)
            await asyncio.sleep(pause_s)
    finally:
        await client.close()
    return results


def format_result(r: CollectResult) -> str:
    def k(ts: datetime | None) -> str:
        return ts.astimezone(KST).strftime("%Y-%m-%d %H:%M") if ts else "-"

    days = len({kst_trade_date(t) for t in load_rows(r.path)}) if r.total else 0
    kind = "지수" if r.index else "종목"
    return (
        f"{kind} {r.symbol}: {r.total}봉 ({days}일, {k(r.oldest)} ~ {k(r.newest)}) "
        f"+{r.added} · {r.pages}페이지 · 멈춘 이유 {r.stopped}"
    )
