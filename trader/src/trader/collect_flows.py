"""일봉 팩터 검증용 투자자 동향·공매도 일별 과거 기록 모으기 (`trader collect --kind flows`).

백엔드 `/stocks/:symbol/investors/history`·`/short-selling/history` 를 과거 쪽으로 한 페이지(최대 100일)씩 이어 불러
종목별 CSV 로 저장한다. 토스가 주는 과거는 2019-04-01 부터다 (2026-12-11 측정).
- 파일: <out>/investors/<종목>.csv, <out>/short/<종목>.csv — 값은 받은 문자열 그대로
- 이어 받기: 파일이 있으면 ① 최신부터 가진 가장 최근 날짜까지 ② 가진 가장 오래된 날짜보다 과거를 받는다
- **수집하는 날(KST) 기록은 저장하지 않는다** — 장중·장 마감 직후 값은 잠정치라 바뀐다
- 일시 실패는 쉬었다가 다시 (collect.RETRY_WAITS). 그래도 안 되면 그 종목을 멈추고 받은 것은 저장한다

엔진 실행 경로와 분리돼 있다. 운영 DB 에 쓰지 않는다. 장 마감 뒤·주말에 돌린다 (토스 한도를 운영과 나눠 쓴다).
"""

from __future__ import annotations

import asyncio
import csv
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from trader.collect import RETRY_WAITS
from trader.marketdata.stocksim_client import StockSimClient, StockSimError

log = logging.getLogger(__name__)

INVESTOR_COLUMNS = (
    "date",
    "ind_buy",
    "ind_sell",
    "ind_net",
    "for_buy",
    "for_sell",
    "for_net",
    "inst_buy",
    "inst_sell",
    "inst_net",
    "oth_net",
    "hold_qty",
    "hold_limit",
    "hold_rate",
)
SHORT_COLUMNS = ("date", "volume", "amount", "volume_rate", "amount_rate")
KIND_DIR = {"investors": "investors", "short-selling": "short"}

FetchPage = Callable[[str | None], Awaitable[tuple[list[dict[str, Any]], str | None]]]


def _s(v: object) -> str:
    """값은 문자열 그대로, 없음은 빈 칸."""
    if v is None:
        return ""
    if isinstance(v, bool):
        raise StockSimError(f"값 형식 오류: {v!r}")
    return str(v)


def _vol(rec: dict[str, Any], key: str) -> tuple[str, str, str]:
    v = rec.get(key)
    if v is None:
        return "", "", ""
    if not isinstance(v, dict):
        raise StockSimError(f"{key} 형식 오류")
    return _s(v.get("buy")), _s(v.get("sell")), _s(v.get("net"))


def investor_row(rec: dict[str, Any]) -> tuple[str, ...]:
    hold = rec.get("foreignerHolding")
    if hold is not None and not isinstance(hold, dict):
        raise StockSimError("foreignerHolding 형식 오류")
    oth = rec.get("otherCorporation")
    return (
        _date(rec),
        *_vol(rec, "individual"),
        *_vol(rec, "foreigner"),
        *_vol(rec, "institution"),
        _s(oth.get("net")) if isinstance(oth, dict) else "",
        _s(hold.get("quantity")) if hold else "",
        _s(hold.get("limit")) if hold else "",
        _s(hold.get("rate")) if hold else "",
    )


def short_row(rec: dict[str, Any]) -> tuple[str, ...]:
    return (
        _date(rec),
        _s(rec.get("volume")),
        _s(rec.get("amount")),
        _s(rec.get("volumeRate")),
        _s(rec.get("amountRate")),
    )


def _date(rec: dict[str, Any]) -> str:
    d = rec.get("date")
    if not isinstance(d, str):
        raise StockSimError(f"date 형식 오류: {d!r}")
    try:
        date.fromisoformat(d)
    except ValueError as e:
        raise StockSimError(f"date 형식 오류: {d!r}") from e
    return d


def columns_for(kind: str) -> tuple[str, ...]:
    return INVESTOR_COLUMNS if kind == "investors" else SHORT_COLUMNS


def file_for(out_dir: Path, symbol: str, kind: str) -> Path:
    return out_dir / KIND_DIR[kind] / f"{symbol}.csv"


def load(path: Path, columns: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if header is None:
            return {}
        if tuple(header) != columns:
            raise ValueError(f"{path}: 열이 다르다 {header}")
        return {r[0]: tuple(r) for r in reader if len(r) == len(columns)}


def save(path: Path, columns: tuple[str, ...], rows: dict[str, tuple[str, ...]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(columns)
        for k in sorted(rows):
            w.writerow(rows[k])
    os.replace(tmp, path)


@dataclass(frozen=True, slots=True)
class FlowResult:
    symbol: str
    kind: str
    added: int
    total: int
    pages: int
    oldest: str | None
    newest: str | None
    stopped: str  # end · max_pages · stalled · error: ...


async def collect_flow_symbol(
    fetch: FetchPage,
    symbol: str,
    kind: str,
    *,
    out_dir: Path,
    today: date,
    max_pages: int = 40,
    pause_s: float = 0.05,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> FlowResult:
    columns = columns_for(kind)
    to_row = investor_row if kind == "investors" else short_row
    path = file_for(out_dir, symbol, kind)
    rows = load(path, columns)
    start = len(rows)
    pages = 0
    stopped = "end"
    cutoff = today.isoformat()

    async def page(until: str | None) -> tuple[list[str], str | None]:
        nonlocal pages
        if pages > 0:
            await sleep(pause_s)
        for wait in (*RETRY_WAITS, None):
            try:
                recs, nxt = await fetch(until)
                break
            except StockSimError as e:
                if wait is None:
                    raise
                log.warning(
                    "collect retry", extra={"fields": {"symbol": symbol, "wait_s": wait, "err": str(e)[:120]}}
                )
                await sleep(wait)
        pages += 1
        got = []
        for rec in recs:
            r = to_row(rec)
            got.append(r[0])
            if r[0] < cutoff:  # 수집하는 날 기록(잠정치)은 저장하지 않는다
                rows[r[0]] = r
        return got, nxt

    try:
        if rows:  # ① 새 기록
            newest = max(rows)
            until: str | None = None
            while True:
                if pages >= max_pages:
                    stopped = "max_pages"
                    break
                got, nxt = await page(until)
                if not got or nxt is None or min(got) <= newest:
                    break
                until = nxt
        if stopped != "max_pages":  # ② 과거
            until = (date.fromisoformat(min(rows)) - timedelta(days=1)).isoformat() if rows else None
            while True:
                if pages >= max_pages:
                    stopped = "max_pages"
                    break
                oldest_before = min(rows) if rows else None
                got, nxt = await page(until)
                if not got or nxt is None:
                    stopped = "end"
                    break
                if oldest_before is not None and min(rows) >= oldest_before:
                    stopped = "stalled"
                    break
                until = nxt
    except (StockSimError, ValueError) as e:
        stopped = f"error: {e}"[:200]
        log.warning("collect failed", extra={"fields": {"symbol": symbol, "kind": kind, "err": str(e)[:200]}})
    finally:
        if rows:
            save(path, columns, rows)
    return FlowResult(
        symbol,
        kind,
        len(rows) - start,
        len(rows),
        pages,
        min(rows) if rows else None,
        max(rows) if rows else None,
        stopped,
    )


async def collect_flows(
    client: StockSimClient,
    *,
    symbols: list[str],
    kinds: tuple[str, ...],
    out_dir: Path,
    today: date,
    max_pages: int,
    pause_s: float,
) -> list[FlowResult]:
    """종류별로 모든 종목을 차례로 받는다 (투자자 동향을 먼저 다 받고 공매도). 동시에 받지 않는다."""
    results = []
    try:
        for kind in kinds:
            for sym in symbols:

                def fetch(until: str | None, sym: str = sym, kind: str = kind) -> Any:
                    return client.flow_history(sym, kind, until)

                r = await collect_flow_symbol(
                    fetch, sym, kind, out_dir=out_dir, today=today, max_pages=max_pages, pause_s=pause_s
                )
                results.append(r)
                print(
                    f"{kind} {r.symbol}: {r.total}일 ({r.oldest or '-'} ~ {r.newest or '-'}) +{r.added} · "
                    f"{r.pages}페이지 · 멈춘 이유 {r.stopped}",
                    flush=True,
                )
    finally:
        await client.close()
    return results
