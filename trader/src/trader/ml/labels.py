"""라벨 — 이 봉이 끝난 뒤 사면 **목표 도달 / 손절 도달 / 시간 만료** 중 무엇이 되는가, 그리고 비용 차감 수익률.

엔진이 실제로 하는 매매를 그대로 따라간다:
- 판단은 봉이 끝날 때, 매수는 다음 봉 시가(+슬리피지). 신규 매수는 `entry_start`(장 초반 제외) 이후 `entry_cutoff` 전까지
- 손절·목표가 = 매수 기준가(다음 봉 시가) ∓ ATR × 배수 (위험 관리와 같다: 손절 올림·목표 내림, 원 단위).
  ATR 은 판단 시점까지 끝난 봉만으로 계산한 값 (1분봉 또는 15분봉 — 호출하는 쪽이 정한다)
- 이후 봉에서 먼저 닿는 쪽으로 판다 (−슬리피지). **한 봉에서 둘 다 닿으면 손절** (보수적)
  시가가 이미 손절가 아래(목표가 위)로 열리면 그 시가에 판다
- 둘 다 닿지 않으면 **시간 만료**: 장마감 청산 시각 봉의 시가에 판다 (그날 봉이 먼저 끝나면 마지막 종가)

`label` 은 Decimal 로 계산하는 기준 구현이고, `scan` 은 같은 규칙을 원 단위 정수 배열로 빠르게 계산한다
(학습 데이터는 표본 × 배수 조합이 많아서). 둘이 같은지는 테스트가 확인한다.
수익률은 `net_return` 한 곳에서 비용·슬리피지를 뺀다 (슬리피지를 바꿔 다시 계산할 수 있게 기준가·청산가를 남긴다).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Literal

import numpy as np
import numpy.typing as npt

from trader.clock import to_kst
from trader.domain import Bar

BPS = Decimal(10000)
WON = Decimal(1)

Exit = Literal["take", "stop", "timeout"]
# 학습 라벨 번호
STOP, TAKE, TIMEOUT = 0, 1, 2
CLASS_OF: dict[Exit, int] = {"stop": STOP, "take": TAKE, "timeout": TIMEOUT}
CLASS_NAMES = ("손절 도달", "목표 도달", "시간 만료")


@dataclass(frozen=True, slots=True)
class LabelParams:
    commission_buy: Decimal
    commission_sell: Decimal
    sell_tax: Decimal
    slippage_bps: Decimal
    atr_stop_mult: Decimal = Decimal("1.5")
    atr_take_mult: Decimal = Decimal("3")
    # 장 초반은 변동성·슬리피지가 커서 이 시각 전(판단 봉이 끝난 시각 기준)에는 사지 않는다
    entry_start: time = time(9, 10)
    entry_cutoff: time = time(15, 0)
    eod_exit: time = time(15, 15)
    # 손절·목표가를 정하는 ATR 의 봉 주기 (1 = 엔진 위험 관리와 같은 1분봉, 15 = 15분봉)
    atr_minutes: int = 1

    def as_dict(self) -> dict[str, str]:
        return {k: str(getattr(self, k)) for k in self.__dataclass_fields__}


@dataclass(frozen=True, slots=True)
class Outcome:
    exit: Exit
    ref: Decimal  # 매수 기준가 (다음 봉 시가, 슬리피지 전)
    stop: Decimal
    take: Decimal
    raw_exit: Decimal  # 청산 기준가 (슬리피지 전)
    exit_ts: datetime
    net_ret: float

    @property
    def cls(self) -> int:
        return CLASS_OF[self.exit]

    @property
    def win(self) -> bool:
        return self.exit == "take"


def can_enter(decided_at: datetime, p: LabelParams) -> bool:
    """판단 봉이 끝난 시각이 신규 매수 시간(장 초반 제외 ~ 마감 전) 안인가."""
    t = to_kst(decided_at).time()
    return p.entry_start <= t < p.entry_cutoff


def levels(ref: Decimal, atr: Decimal, stop_mult: Decimal, take_mult: Decimal) -> tuple[Decimal, Decimal]:
    """위험 관리와 같은 손절(올림)·목표(내림) 가격."""
    stop = (ref - atr * stop_mult).quantize(WON, rounding=ROUND_CEILING)
    take = (ref + atr * take_mult).quantize(WON, rounding=ROUND_FLOOR)
    return stop, take


def net_return(ref: Decimal, raw_exit: Decimal, p: LabelParams, slippage_bps: Decimal | None = None) -> float:
    slip = (p.slippage_bps if slippage_bps is None else slippage_bps) / BPS
    cost_in = ref * (1 + slip) * (1 + p.commission_buy)
    got = raw_exit * (1 - slip) * (1 - p.commission_sell - p.sell_tax)
    return float(got / cost_in - 1)


def net_return_array(
    ref: npt.NDArray[np.float64], raw_exit: npt.NDArray[np.float64], p: LabelParams, slippage_bps: float
) -> npt.NDArray[np.float64]:
    """평가용 (같은 식, 배열). 주문 금액 계산이 아니라 성과 집계에만 쓴다."""
    slip = slippage_bps / 10000
    cost_in = ref * (1 + slip) * (1 + float(p.commission_buy))
    got = raw_exit * (1 - slip) * (1 - float(p.commission_sell) - float(p.sell_tax))
    return got / cost_in - 1


def eod_index(day: Sequence[Bar], p: LabelParams) -> int:
    """그날 장마감 청산 시각 봉의 위치 (없으면 len(day))."""
    for i, b in enumerate(day):
        if to_kst(b.start_ts).time() >= p.eod_exit:
            return i
    return len(day)


def label(day: Sequence[Bar], start: int, atr: Decimal, p: LabelParams) -> Outcome | None:
    """기준 구현. day: 그날 정규장 봉, start: 판단한 봉 다음 봉의 위치. 살 수 없으면 None."""
    end = eod_index(day, p)
    if start >= end or atr <= 0:
        return None
    ref = day[start].open
    stop, take = levels(ref, atr, p.atr_stop_mult, p.atr_take_mult)
    if stop <= 0 or take <= ref:
        return None
    kind: Exit = "timeout"
    if end < len(day):
        raw_exit, exit_ts = day[end].open, day[end].start_ts
    else:
        raw_exit, exit_ts = day[-1].close, day[-1].start_ts
    for i in range(start, end):
        b = day[i]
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
    return Outcome(kind, ref, stop, take, raw_exit, exit_ts, net_return(ref, raw_exit, p))


@dataclass(frozen=True, slots=True)
class DayArrays:
    """하루 봉의 원 단위 정수 배열 (빠른 계산용)."""

    open: npt.NDArray[np.int64]
    high: npt.NDArray[np.int64]
    low: npt.NDArray[np.int64]
    close: npt.NDArray[np.int64]
    end: int  # 장마감 청산 봉 위치

    @classmethod
    def of(cls, day: Sequence[Bar], p: LabelParams) -> DayArrays | None:
        """가격이 모두 원 단위 정수일 때만 (아니면 None — 기준 구현을 쓴다)."""
        cols = []
        for attr in ("open", "high", "low", "close"):
            vals = [getattr(b, attr) for b in day]
            if any(v != v.to_integral_value() for v in vals):
                return None
            cols.append(np.array([int(v) for v in vals], dtype=np.int64))
        return cls(cols[0], cols[1], cols[2], cols[3], eod_index(day, p))


def scan(d: DayArrays, start: int, stop: int, take: int) -> tuple[int, int]:
    """`label` 과 같은 규칙 — (라벨 번호, 청산 기준가)."""
    if start >= d.end:
        raise ValueError("start >= end")
    lo, hi, op = d.low[start : d.end], d.high[start : d.end], d.open[start : d.end]
    hit = np.flatnonzero((lo <= stop) | (hi >= take))
    if len(hit) == 0:
        if d.end < len(d.open):
            return TIMEOUT, int(d.open[d.end])
        return TIMEOUT, int(d.close[-1])
    j = int(hit[0])
    if j > 0 and op[j] <= stop:
        return STOP, int(op[j])
    if j > 0 and op[j] >= take:
        return TAKE, int(op[j])
    if lo[j] <= stop:
        return STOP, stop
    return TAKE, take
