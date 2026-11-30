"""라벨 — "이 봉이 끝난 뒤 사면 손절가보다 목표가에 먼저 닿는가" 와 비용 차감 수익률.

엔진이 실제로 하는 매매를 그대로 따라간다:
- 판단은 봉이 끝날 때, 매수는 다음 봉 시가(+슬리피지)
- 손절·목표가 = 매수 기준가 ∓ ATR × 배수 (위험 관리와 같다: 손절 올림·목표 내림, 원 단위)
- 이후 봉에서 먼저 닿는 쪽으로 판다 (슬리피지). 한 봉에서 둘 다 닿으면 손절로 본다 (보수적)
  시가가 이미 손절가 아래(목표가 위)로 열리면 그 시가에 판다
- 장마감 청산 시각의 봉이 오면 그 시가에 판다. 그날 봉이 먼저 끝나면 마지막 종가로 본다
가격 계산은 Decimal. 수익률만 float 로 돌려준다 (모델 평가용).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Literal

from trader.clock import to_kst
from trader.domain import Bar

BPS = Decimal(10000)
WON = Decimal(1)

Exit = Literal["take", "stop", "eod", "end"]


@dataclass(frozen=True, slots=True)
class LabelParams:
    commission_buy: Decimal
    commission_sell: Decimal
    sell_tax: Decimal
    slippage_bps: Decimal
    atr_stop_mult: Decimal = Decimal("1.5")
    atr_take_mult: Decimal = Decimal("3")
    entry_cutoff: time = time(15, 0)
    eod_exit: time = time(15, 15)

    def as_dict(self) -> dict[str, str]:
        return {k: str(getattr(self, k)) for k in self.__dataclass_fields__}


@dataclass(frozen=True, slots=True)
class Outcome:
    exit: Exit
    entry: Decimal
    stop: Decimal
    take: Decimal
    exit_price: Decimal
    exit_ts: datetime
    net_ret: float

    @property
    def win(self) -> bool:
        return self.exit == "take"


def can_enter(decided_at: datetime, p: LabelParams) -> bool:
    """판단 봉의 끝 시각이 신규 매수 마감 전인가 (엔진: 마감 이후 신규 매수 거부)."""
    return to_kst(decided_at).time() < p.entry_cutoff


def label(day: Sequence[Bar], start: int, atr: Decimal, p: LabelParams) -> Outcome | None:
    """day: 그날 정규장 봉 (오래된 것부터), start: 판단한 봉 다음 봉의 위치. 살 수 없으면 None."""
    if start >= len(day) or atr <= 0:
        return None
    first = day[start]
    if to_kst(first.start_ts).time() >= p.eod_exit:
        return None
    slip = p.slippage_bps / BPS
    ref = first.open
    entry = ref * (1 + slip)
    stop = (ref - atr * p.atr_stop_mult).quantize(WON, rounding=ROUND_CEILING)
    take = (ref + atr * p.atr_take_mult).quantize(WON, rounding=ROUND_FLOOR)
    if stop <= 0 or take <= ref:
        return None

    kind: Exit = "end"
    raw_exit = day[-1].close
    exit_ts = day[-1].start_ts
    for i in range(start, len(day)):
        b = day[i]
        if to_kst(b.start_ts).time() >= p.eod_exit:
            kind, raw_exit, exit_ts = "eod", b.open, b.start_ts
            break
        # 매수한 봉(첫 봉)은 시가에 샀으므로 시가 갭은 없다. 다음 봉부터는 시가가 이미 넘었으면 시가에 판다
        if i > start and b.open <= stop:
            kind, raw_exit, exit_ts = "stop", b.open, b.start_ts
            break
        if i > start and b.open >= take:
            kind, raw_exit, exit_ts = "take", b.open, b.start_ts
            break
        if b.low <= stop:
            kind, raw_exit, exit_ts = "stop", stop, b.start_ts
            break
        if b.high >= take:
            kind, raw_exit, exit_ts = "take", take, b.start_ts
            break

    exit_price = raw_exit * (1 - slip)
    cost_in = entry * (1 + p.commission_buy)
    got = exit_price * (1 - p.commission_sell - p.sell_tax)
    return Outcome(kind, entry, stop, take, exit_price, exit_ts, float(got / cost_in - 1))
