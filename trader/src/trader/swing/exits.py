"""스윙 청산 규칙과 결과 계산.

판단일 i 장 마감 뒤 → 다음 거래일 i+1 시가에 산다 (매수 기준가 = 그 시가, 슬리피지 전).
- 손절 = 매수가 − ATR(i) × 손절 배수 (원 단위 올림), 목표 = 매수가 + ATR(i) × 목표 배수 (원 단위 내림) — 엔진 위험 관리와 같은 방향
- 매수한 날부터 장중 저가가 손절에 닿으면 손절가, 고가가 목표에 닿으면 목표가에 판다. **같은 날 둘 다 닿으면 손절** (보수적)
- 다음 날부터는 시가가 이미 손절 아래(목표 위)로 열리면 그 시가에 판다
- 최대 보유일(매수일 포함 거래일 수)까지 닿지 않으면 그날 종가에 판다 (시간 만료)
- 손절·목표 배수가 없으면 보유일만으로 판다
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

from trader.swing.costs import STOP, TAKE, TIMEOUT
from trader.swing.daily import Daily

F = npt.NDArray[np.float64]


@dataclass(frozen=True)
class ExitRule:
    hold: int  # 최대 보유 거래일 (매수일 포함)
    stop_mult: float | None = None
    take_mult: float | None = None

    @property
    def name(self) -> str:
        if self.stop_mult is None or self.take_mult is None:
            return f"보유 {self.hold}일"
        return f"손절 {self.stop_mult:g}·목표 {self.take_mult:g} ATR, 최대 {self.hold}일"


@dataclass(frozen=True)
class Outcomes:
    """판단일 i 마다: 매수가·청산가·결과(0 손절·1 목표·2 만료, −1 살 수 없음)·청산일 위치."""

    entry: F
    exit: F
    cls: npt.NDArray[np.int8]
    exit_idx: npt.NDArray[np.int64]


def outcomes(d: Daily, atr: F, rule: ExitRule) -> Outcomes:
    n, hold = len(d), rule.hold
    entry = np.full(n, np.nan)
    exit_ = np.full(n, np.nan)
    cls = np.full(n, -1, dtype=np.int8)
    exit_idx = np.full(n, -1, dtype=np.int64)
    m = n - hold  # i + hold ≤ n - 1 인 판단일만 (보유일만큼 미래가 있어야 한다)
    if m <= 0:
        return Outcomes(entry, exit_, cls, exit_idx)
    idx = np.arange(m)
    ent = d.open[idx + 1]
    win = idx[:, None] + 1 + np.arange(hold)[None, :]  # [m, hold] 매수일 ~ 마지막 보유일
    o, h, lo, c = d.open[win], d.high[win], d.low[win], d.close[win]
    if rule.stop_mult is None or rule.take_mult is None:
        stop = np.full(m, -np.inf)
        take = np.full(m, np.inf)
        ok = np.isfinite(ent)
    else:
        a = atr[idx]
        # 원 단위 올림·내림 (float 오차로 정수가 한 칸 밀리지 않게 아주 작은 값을 둔다)
        stop = np.ceil(ent - a * rule.stop_mult - 1e-9)
        take = np.floor(ent + a * rule.take_mult + 1e-9)
        ok = np.isfinite(ent) & np.isfinite(a) & (a > 0)
    later = np.arange(hold)[None, :] > 0
    gap_stop = later & (o <= stop[:, None])
    gap_take = later & (o >= take[:, None]) & ~gap_stop
    hit_stop = lo <= stop[:, None]
    hit_take = h >= take[:, None]
    event = gap_stop | gap_take | hit_stop | hit_take
    any_ = event.any(axis=1)
    first = event.argmax(axis=1)
    r = np.arange(m)
    gs, gt, hs = gap_stop[r, first], gap_take[r, first], hit_stop[r, first]
    px = np.where(gs | gt, o[r, first], np.where(hs, stop, take))
    ev_cls = np.where(gs | hs, STOP, TAKE)
    entry[idx] = np.where(ok, ent, np.nan)
    exit_[idx] = np.where(ok, np.where(any_, px, c[:, -1]), np.nan)
    cls[idx] = np.where(ok, np.where(any_, ev_cls, TIMEOUT), -1).astype(np.int8)
    exit_idx[idx] = np.where(ok, np.where(any_, idx + 1 + first, idx + hold), -1)
    return Outcomes(entry, exit_, cls, exit_idx)
