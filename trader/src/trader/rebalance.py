"""주간 리밸런싱 계산 (순수 함수) — 엔진이 쓴다.

- 주(week)는 월요일 거래일로 부른다. 거래일은 KST 09:00 에 바뀌므로 판단일인 일요일 일봉은 월요일 08:59 KST 에 끝난다
- 일봉 확인: 판단일(일요일) 봉이 있고, 필요한 만큼 하루도 빠짐없이 이어져야 한다. 진행 중인 봉은 쓰지 않는다
- 수량: 종목 칸(평가금액 × 칸 비중) 안에서 목표 비중과 지금 비중이 밴드 이상 차이 나면 그 차이만큼.
  매수는 위험 관리와 같은 기준가((매도호가 또는 현재가) × (1 + 슬리피지))와 매수 수수료로 나눠 칸을 넘지 않게 한다
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise

from trader.domain import Bar
from trader.market import MIN_ORDER_VALUE, day_start, floor_qty
from trader.money import ZERO

DAY = timedelta(days=1)


def week_monday(d: date) -> date:
    """거래일 d 가 속한 주의 월요일 거래일."""
    return d - timedelta(days=d.weekday())


def decision_day(monday: date) -> date:
    """이 주의 판단일 — 직전 일요일 일봉."""
    return monday - DAY


def daily_closes(bars: Sequence[Bar], monday: date, need: int) -> tuple[list[Decimal] | None, str]:
    """판단일(일요일)까지 이어진 일봉 종가 최근 need 개 (오래된 것부터).

    - 판단일 봉이 없거나, 이어지지 않거나, 종가가 0 이하면 (None, 사유) — 데이터 문제라 판단하지 않는다
    - 이어지지만 need 개보다 적으면 있는 만큼 돌려준다 (사유 "일봉 부족") — 전략이 판단할 수 없음(WAIT)으로 기록한다
    """
    sunday_start = day_start(decision_day(monday))
    done = sorted((b for b in bars if b.start_ts <= sunday_start), key=lambda b: b.start_ts)
    if not done or done[-1].start_ts != sunday_start:
        return None, f"판단일 일봉({decision_day(monday)})이 없다"
    window = done[-need:]
    for a, b in pairwise(window):
        if b.start_ts - a.start_ts != DAY:
            return None, f"일봉이 이어지지 않는다 ({a.start_ts.date()} → {b.start_ts.date()})"
    if any(b.close <= 0 for b in window):
        return None, "종가가 0 이하인 일봉"
    closes = [b.close for b in window]
    return closes, "ok" if len(closes) >= need else f"일봉 부족 {len(closes)}/{need}"


@dataclass(frozen=True, slots=True)
class Plan:
    action: str  # BUY / SELL / HOLD
    qty: Decimal | None
    reason: str
    current_weight: Decimal
    slot_value: Decimal


def plan(
    *,
    target: Decimal,
    held: Decimal,
    price: Decimal,
    buy_ref: Decimal,
    equity: Decimal,
    allocation: Decimal,
    commission_buy: Decimal,
    band: Decimal,
) -> Plan:
    """종목 칸 안에서 목표 비중에 맞추는 주문. held 는 매도 가능 보유 수량."""
    slot = equity * allocation
    if slot <= 0:
        return Plan("HOLD", None, "평가금액이 0 이하", ZERO, slot)
    cur = held * price / slot
    q4 = Decimal("0.0001")
    if abs(target - cur) < band:
        return Plan("HOLD", None, f"목표 {target} · 지금 {cur.quantize(q4)} — 밴드 {band} 안", cur, slot)
    if target > cur:
        room = slot * target - held * buy_ref
        qty = floor_qty(room / (buy_ref * (1 + commission_buy))) if room > 0 else ZERO
        if qty * buy_ref < MIN_ORDER_VALUE:
            return Plan("HOLD", None, "매수할 금액이 최소 주문 금액 미만", cur, slot)
        return Plan("BUY", qty, f"목표 {target} · 지금 {cur.quantize(q4)} → 매수", cur, slot)
    qty = held if target == 0 else floor_qty((held * price - slot * target) / price)
    if qty <= 0 or qty * price < MIN_ORDER_VALUE:
        return Plan("HOLD", None, "매도할 금액이 최소 주문 금액 미만", cur, slot)
    return Plan("SELL", qty, f"목표 {target} · 지금 {cur.quantize(q4)} → 매도", cur, slot)
