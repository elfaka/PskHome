"""시장 규칙 — 업비트 원화(KRW) 마켓 (코인 전환 P1, 2026-12-01).

엔진·위험 관리·가상 체결이 같은 규칙을 쓰도록 한곳에 모은다.

- 24시간·주말 포함 항상 열려 있다 (장 시간·진입 마감·장마감 청산이 없다)
- 하루 경계는 KST 09:00 — 업비트 일봉이 09:00 에 시작한다. 하루 손실 기준·DAY 주문 만료·VWAP·그림자 보유 초기화가 이 경계를 쓴다
- 수량은 소수 8자리까지, 최소 주문 금액은 5,000원 (매수·매도 모두)
- 가격은 원화 호가 단위 표를 따른다 (아래 TICKS). **실계좌 전에 업비트 공식 문서로 다시 확인한다**
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, Decimal

from trader.clock import KST, ensure_utc, to_kst

DAY_START = time(9, 0)  # KST
_DAY_OFFSET = timedelta(hours=DAY_START.hour, minutes=DAY_START.minute)

QTY_DECIMALS = 8
QTY_STEP = Decimal(1).scaleb(-QTY_DECIMALS)
MIN_ORDER_VALUE = Decimal(5000)  # 원

SYMBOL_PATTERN = re.compile(r"^KRW-[A-Z0-9]{2,10}$")

# (이 가격 이상, 호가 단위) — 높은 가격부터. 업비트 원화 마켓 호가 단위 (2026-12 착수 시점 공개 정보, 확인 필요)
TICKS: tuple[tuple[Decimal, Decimal], ...] = (
    (Decimal(2_000_000), Decimal(1000)),
    (Decimal(1_000_000), Decimal(500)),
    (Decimal(500_000), Decimal(100)),
    (Decimal(100_000), Decimal(50)),
    (Decimal(10_000), Decimal(10)),
    (Decimal(1_000), Decimal(1)),
    (Decimal(100), Decimal("0.1")),
    (Decimal(10), Decimal("0.01")),
    (Decimal(1), Decimal("0.001")),
    (Decimal("0.1"), Decimal("0.0001")),
    (Decimal(0), Decimal("0.00001")),
)


def trade_date(ts: datetime) -> date:
    """거래일 — KST 09:00 에 바뀐다 (그 전 시각은 전날 거래일)."""
    return (to_kst(ts) - _DAY_OFFSET).date()


def day_start(d: date) -> datetime:
    """거래일 d 가 시작하는 시각 (tz-aware UTC)."""
    return ensure_utc(datetime.combine(d, DAY_START, KST))


def tick_size(price: Decimal) -> Decimal:
    for floor, tick in TICKS:
        if price >= floor:
            return tick
    return TICKS[-1][1]


def round_to_tick(price: Decimal, *, up: bool) -> Decimal:
    """호가 단위로 올림(up) 또는 내림. 손절은 올림, 목표는 내림 — 둘 다 보수적으로."""
    tick = tick_size(price)
    n = (price / tick).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)
    # 내림으로 아래 구간에 들어가도 그 구간 단위가 더 촘촘하므로 이미 그 단위의 배수다
    return n * tick


def price_against_us(price: Decimal, *, buying: bool) -> Decimal:
    """가상 체결가를 호가 단위로 맞출 때 내게 불리하게 (매수는 올림, 매도는 내림)."""
    return round_to_tick(price, up=buying)


def floor_qty(qty: Decimal) -> Decimal:
    """소수 8자리로 내림."""
    return qty.quantize(QTY_STEP, rounding=ROUND_DOWN)


def valid_qty(qty: Decimal) -> bool:
    return qty > 0 and qty == floor_qty(qty)


def valid_symbol(symbol: str) -> bool:
    return bool(SYMBOL_PATTERN.match(symbol))
