"""주간 목표 비중 전략 (코인 P3, 2026-12-01 사용자 승인).

검증(`trader research crypto`, K-0)과 같은 규칙이다. 숫자(28일·200일·σ20·365일)는 검증값으로 고정하고 설정으로 바꾸지 않는다.
판단은 일요일 일봉(KST 일 09:00 ~ 월 08:59) 종가까지의 일봉 종가로 하고, 엔진이 월요일 09:00 KST 이후 리밸런싱한다.

| id | 규칙 | 역할 |
|---|---|---|
| c2_momentum | 직전 28일 수익률 > 0 이면 1, 아니면 0 | 주문 |
| c1_trend    | 종가 > 200일 이동평균이면 1, 아니면 0 | 그림자 (기록만) |
| c3_vol      | clip(365일 평균 σ20 / 최근 σ20, 0.5~1) | 그림자 (기록만) |

전략은 목표 비중만 돌려준다. 주문 여부·수량·위험 검사는 엔진과 위험 관리가 한다
(브로커·DB·게이트웨이를 import 하지 않는다 — tests/test_no_bypass.py).
C1·C3 는 검증 코드의 계산 함수를 그대로 쓴다 (같은 값이 나오게). C2 는 주문에 쓰므로 Decimal 로 계산하고, 테스트가 검증 코드와 같은지 본다.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

import numpy as np

from trader.research.crypto import MOM_DAYS, SMA_DAYS, TARGET_DAYS, VOL_DAYS, trend_weight, vol_weight

# 목표 비중과 지금 비중의 차이가 이만큼 이상일 때만 매매한다 (검증값)
BAND = Decimal("0.10")


@dataclass(frozen=True, slots=True)
class WeeklyTarget:
    # 0~1. None 이면 판단할 수 없다 (일봉 부족 등)
    weight: Decimal | None
    reason: str
    inputs: dict[str, Any] = field(default_factory=dict)


class WeeklyStrategy(Protocol):
    id: str
    # 판단에 필요한 일봉 수 (판단일 포함)
    need_days: int

    def target(self, closes: Sequence[Decimal]) -> WeeklyTarget:
        """closes: 판단일(일요일)까지 이어진 일봉 종가, 오래된 것부터. 마지막이 판단일 종가."""
        ...


class Momentum28:
    """C2 시계열 모멘텀 — 28일 수익률 > 0 이면 보유, 아니면 현금."""

    id = "c2_momentum"
    need_days = MOM_DAYS + 1

    def target(self, closes: Sequence[Decimal]) -> WeeklyTarget:
        if len(closes) < self.need_days:
            return WeeklyTarget(None, f"일봉 부족 {len(closes)}/{self.need_days}")
        now, then = closes[-1], closes[-1 - MOM_DAYS]
        if then <= 0:
            return WeeklyTarget(None, "28일 전 종가가 0 이하")
        ret = now / then - 1
        weight = Decimal(1) if ret > 0 else Decimal(0)
        inputs = {
            "close": now,
            "close_28d_ago": then,
            "return_28d": ret.quantize(Decimal("0.000001")),
            "target_weight": weight,
        }
        word = "보유" if weight else "현금"
        return WeeklyTarget(weight, f"28일 수익률 {ret * 100:+.2f}% → {word}", inputs)


def _float_closes(closes: Sequence[Decimal]) -> np.ndarray[Any, np.dtype[np.float64]]:
    # 그림자 기록용 평가 — 주문 금액 계산이 아니다 (검증 코드와 같은 float 계산)
    return np.array([float(c) for c in closes], dtype=np.float64)


def _last_weight(w: np.ndarray[Any, np.dtype[np.float64]]) -> Decimal | None:
    v = float(w[-1]) if len(w) else float("nan")
    if not np.isfinite(v):
        return None
    return Decimal(repr(v)).quantize(Decimal("0.0001"))


class Trend200:
    """C1 추세 — 종가 > 200일 이동평균이면 보유 (그림자)."""

    id = "c1_trend"
    need_days = SMA_DAYS

    def target(self, closes: Sequence[Decimal]) -> WeeklyTarget:
        if len(closes) < self.need_days:
            return WeeklyTarget(None, f"일봉 부족 {len(closes)}/{self.need_days}")
        arr = _float_closes(closes)
        weight = _last_weight(trend_weight(arr))
        sma = Decimal(repr(float(arr[-SMA_DAYS:].mean()))).quantize(Decimal("0.0001"))
        inputs = {"close": closes[-1], "sma200": sma, "target_weight": weight}
        return WeeklyTarget(weight, f"종가 {'>' if weight else '<='} 200일선 → 목표 {weight}", inputs)


class VolTarget:
    """C3 변동성 타깃 — clip(365일 평균 σ20 / 최근 σ20, 0.5~1) (그림자)."""

    id = "c3_vol"
    # σ20 첫 값(21번째 종가)부터 365개가 있어야 평균을 낸다
    need_days = VOL_DAYS + TARGET_DAYS

    def target(self, closes: Sequence[Decimal]) -> WeeklyTarget:
        if len(closes) < self.need_days:
            return WeeklyTarget(None, f"일봉 부족 {len(closes)}/{self.need_days}")
        weight = _last_weight(vol_weight(_float_closes(closes)))
        if weight is None:
            return WeeklyTarget(None, "변동성을 계산할 수 없다")
        return WeeklyTarget(
            weight, f"변동성 타깃 → 목표 {weight}", {"close": closes[-1], "target_weight": weight}
        )


WEEKLY: dict[str, type[Momentum28] | type[Trend200] | type[VolTarget]] = {
    c.id: c for c in (Momentum28, Trend200, VolTarget)
}
