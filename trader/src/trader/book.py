"""호가 요약·매수 비용 실측 (측정·학습 데이터용 — 판단·주문과 무관).

- `book_summary`: 1분봉마다 남기는 호가 요약 (book_snapshots 한 행). 1·5·10호가 누적 잔량.
- `buy_cost`: 매수 신호 순간 실제로 샀다면 든 비용. 중간가 = (최우선 매수 + 최우선 매도) / 2,
  반 스프레드 = 최우선 매도 − 중간가, 호가 소진 = 매도호가를 낮은 가격부터 금액만큼 샀을 때 평균가 − 중간가 (모두 중간가 대비 bp).
  잔량이 모자라면 산 만큼의 평균가로 계산하고 full=False.
설정 슬리피지(slippage_bps)는 기준가에서 편도로 불리하게 미는 가정이라, 호가 소진 bp 와 견줄 수 있다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from trader.domain import BookLevel, OrderBook
from trader.money import ZERO

BPS = Decimal(10000)
_BP_Q = Decimal("0.0001")
DEPTHS = (1, 5, 10)


def _qty(levels: tuple[BookLevel, ...], n: int) -> Decimal | None:
    if not levels:
        return None
    return sum((lv.qty for lv in levels[:n]), ZERO)


def book_summary(book: OrderBook) -> dict[str, Decimal | None]:
    """book_snapshots 열 이름 그대로. 한쪽 호가가 비면 그쪽 값은 None."""
    out: dict[str, Decimal | None] = {
        "bid1": book.bids[0].price if book.bids else None,
        "ask1": book.asks[0].price if book.asks else None,
    }
    for n in DEPTHS:
        out[f"bid{n}_qty"] = _qty(book.bids, n)
        out[f"ask{n}_qty"] = _qty(book.asks, n)
    return out


@dataclass(frozen=True, slots=True)
class BuyCost:
    mid: Decimal
    half_spread_bp: Decimal
    sweep_bp: Decimal | None  # 금액이 없으면 None
    full: bool | None  # 호가 잔량으로 금액을 다 채웠는가
    level1: bool | None  # 최우선 매도호가 하나로 다 채웠는가
    levels_used: int | None


def _bp(x: Decimal, mid: Decimal) -> Decimal:
    return (x / mid * BPS).quantize(_BP_Q)


def buy_cost(book: OrderBook, amount: Decimal | None) -> BuyCost | None:
    """호가가 한쪽이라도 비었거나 뒤집혀 있으면 None."""
    if not book.bids or not book.asks:
        return None
    bid, ask = book.bids[0].price, book.asks[0].price
    if bid <= 0 or ask <= 0 or ask < bid:
        return None
    mid = (bid + ask) / 2
    half = _bp(ask - mid, mid)
    if amount is None or amount <= 0:
        return BuyCost(mid, half, None, None, None, None)
    remaining, spent, qty, used = amount, ZERO, ZERO, 0
    for lv in book.asks:
        if remaining <= 0:
            break
        if lv.price <= 0 or lv.qty <= 0:
            continue
        take = min(lv.qty, remaining / lv.price)
        spent += take * lv.price
        qty += take
        remaining -= take * lv.price
        used += 1
    if qty <= 0:
        return None
    avg = spent / qty
    return BuyCost(mid, half, _bp(avg - mid, mid), remaining <= 0, used == 1 and remaining <= 0, used)


def buy_cost_inputs(book: OrderBook, amount: Decimal | None, now: datetime) -> dict[str, Any] | None:
    """판단 기록 inputs.book. 호가 나이는 엔진이 받은 시각 기준 (초)."""
    c = buy_cost(book, amount)
    if c is None:
        return None
    td = now - book.received_at  # float 을 거치지 않는다
    age = (Decimal(td.days * 86400 + td.seconds) + Decimal(td.microseconds) / Decimal(1_000_000)).quantize(
        Decimal("0.001")
    )
    return {
        "bid1": book.bids[0].price,
        "ask1": book.asks[0].price,
        "mid": c.mid,
        "amount": amount,
        "half_spread_bp": c.half_spread_bp,
        "sweep_bp": c.sweep_bp,
        "full": c.full,
        "level1": c.level1,
        "levels_used": c.levels_used,
        "age_s": age,
    }
