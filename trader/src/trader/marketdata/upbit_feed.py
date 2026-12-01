"""업비트 실시세 공급 (feed=upbit) — 백엔드 `/api/crypto/**` 의 최근 체결·호가를 주기적으로 받아 Quote 로 바꾼다.

- 엔진은 거래소에 직접 연결하지 않는다. 백엔드가 업비트 공개 시세를 1초 캐시로 받아 준다 (키 없음).
- 24시간 폴링한다 (코인 시장은 쉬지 않는다).
- 체결 목록은 최근 50건이라, 아주 바쁜 순간에는 폴링 사이 체결 일부를 놓칠 수 있다.
  그만큼 틱 거래량이 실제보다 작게 잡혀 부분 체결 모델은 보수적으로 동작한다.
- 같은 체결은 업비트 체결 번호로 한 번만 낸다. 처음 폴링에서는 과거 체결을 쏟아내지 않고 가장 최근 1건만 낸다.
- 실패하면 그 주기는 건너뛴다. 시세가 끊기면 위험 관리의 시세 신선도 검사가 신규 주문을 막는다.
  모든 마켓이 한꺼번에 실패하면 대기를 늘린다 (최대 30초).
"""

from __future__ import annotations

import asyncio
import logging
import time as _time
from collections import deque
from collections.abc import AsyncIterator
from datetime import datetime
from decimal import Decimal
from typing import Any

from trader.domain import Quote
from trader.marketdata.backend_client import BackendClient, BackendError, dec, parse_ts

log = logging.getLogger(__name__)

MAX_BACKOFF_S = 30.0
SEEN_KEEP = 1000


def best_bid_ask(book: dict[str, Any]) -> tuple[Decimal | None, Decimal | None]:
    """백엔드 호가는 양쪽 다 최우선 호가가 첫 번째다."""
    bids, asks = book.get("bids") or [], book.get("asks") or []
    bid = dec(bids[0]["price"]) if bids else None
    ask = dec(asks[0]["price"]) if asks else None
    return bid, ask


class _Seen:
    """마켓별로 이미 낸 체결 번호를 기억한다 (최근 SEEN_KEEP 개)."""

    def __init__(self) -> None:
        self.ids: set[str] = set()
        self.order: deque[str] = deque()
        self.started = False

    def fresh(
        self, trades: list[tuple[str, datetime, Decimal, Decimal]]
    ) -> list[tuple[str, datetime, Decimal, Decimal]]:
        """trades: 오래된 순. 처음이면 가장 최근 1건만."""
        if not trades:
            return []
        if not self.started:
            self.started = True
            out = trades[-1:]
            for t in trades:
                self._add(t[0])
            return out
        out = [t for t in trades if t[0] not in self.ids]
        for t in out:
            self._add(t[0])
        return out

    def _add(self, tid: str) -> None:
        if tid in self.ids:
            return
        self.ids.add(tid)
        self.order.append(tid)
        while len(self.order) > SEEN_KEEP:
            self.ids.discard(self.order.popleft())


class UpbitFeed:
    source = "upbit"

    def __init__(self, *, client: BackendClient, symbols: list[str], poll_seconds: float) -> None:
        self.client = client
        self.symbols = list(symbols)
        self.poll_seconds = poll_seconds
        self._seen = {s: _Seen() for s in symbols}
        self._last_warn = 0.0
        self._backoff = 0.0

    def start_time(self) -> datetime | None:
        return None  # 실시간 공급

    async def _poll_market(self, sym: str) -> list[Quote] | None:
        """한 마켓의 새 체결. 실패하면 None."""
        try:
            raw, book = await asyncio.gather(self.client.trades(sym), self.client.orderbook(sym))
            trades = sorted(
                ((str(t["id"]), parse_ts(t["time"]), dec(t["price"]), dec(t["volume"])) for t in raw),
                key=lambda x: (x[1], x[0]),
            )
            bid, ask = best_bid_ask(book)
        except (BackendError, KeyError, TypeError, ArithmeticError) as e:
            self._warn(f"upbit poll failed for {sym}: {e}")
            return None
        out: list[Quote] = []
        for _tid, ts, price, volume in self._seen.setdefault(sym, _Seen()).fresh(trades):
            if price <= 0 or volume < 0:
                self._warn(f"잘못된 체결 무시: {sym} {price} {volume}")
                continue
            out.append(Quote(sym, ts, price, volume, bid=bid, ask=ask, source=self.source))
        return out

    async def poll_once(self) -> list[Quote]:
        symbols = list(self.symbols)
        results = await asyncio.gather(*(self._poll_market(s) for s in symbols))
        failed = sum(1 for r in results if r is None)
        if symbols and failed == len(symbols):
            self._backoff = min(MAX_BACKOFF_S, max(self.poll_seconds, self._backoff * 2))
        else:
            self._backoff = 0.0
        out = [q for r in results if r for q in r]
        out.sort(key=lambda q: q.ts)
        return out

    def _warn(self, msg: str) -> None:
        now = _time.monotonic()
        if now - self._last_warn > 30:
            self._last_warn = now
            log.warning(msg)

    async def stream(self) -> AsyncIterator[Quote]:
        try:
            while True:
                for q in await self.poll_once():
                    yield q
                await asyncio.sleep(self.poll_seconds + self._backoff)
        finally:
            await self.client.close()
