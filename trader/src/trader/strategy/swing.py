"""4시간봉 목표 비중 전략 — T2 그림자 (docs/crypto-t2-shadow-plan.md, 2026-12-02 사용자 승인).

검증(`trader research crypto-swing`, W-1 합격)과 같은 규칙이다. 숫자(EMA20·EMA60)는 검증값으로 고정하고 설정으로 바꾸지 않는다.

| id | 규칙 | 역할 |
|---|---|---|
| t2_ema4h | 4시간봉 종가 EMA20 > EMA60 이면 1, 아니면 0 | **그림자만** (설정 검증이 주문 전략 지정을 거부한다) |

4시간봉은 UTC 4시간 경계(KST 01·05·09·13·17·21시 시작). EMA 는 검증 코드와 같은 함수(첫 값에서 시작하는 지수 평균, float)로
최근 600봉(약 100일)에서 계산한다 — 2018년부터 계산한 값과 판단이 같다 (tests/test_swing.py).
전략은 목표 비중만 돌려준다 (브로커·DB·게이트웨이를 import 하지 않는다).
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Protocol

import numpy as np

from trader.research.crypto_ml import ema
from trader.strategy.weekly import WeeklyTarget

FAST, SLOW = 20, 60
BAR_SECONDS = 4 * 3600
NEED_BARS = 600


class SwingStrategy(Protocol):
    id: str
    bar_seconds: int
    # 판단에 쓰는 봉 수 (판단 봉 포함)
    need_bars: int

    def target(self, closes: Sequence[Decimal]) -> WeeklyTarget:
        """closes: 판단 봉까지 이어진 4시간봉 종가, 오래된 것부터. 마지막이 방금 끝난 봉."""
        ...


def _q(v: float) -> Decimal:
    return Decimal(repr(v)).quantize(Decimal("0.0001"))


class EmaTrend4h:
    """T2 — 4시간봉 EMA20 > EMA60 이면 보유, 아니면 현금 (그림자)."""

    id = "t2_ema4h"
    bar_seconds = BAR_SECONDS
    need_bars = NEED_BARS

    def target(self, closes: Sequence[Decimal]) -> WeeklyTarget:
        if len(closes) <= SLOW:
            return WeeklyTarget(None, f"4시간봉 부족 {len(closes)}/{self.need_bars}", {"target_weight": None})
        # 그림자 기록용 평가 — 주문 금액 계산이 아니다 (검증 코드와 같은 float 계산)
        arr = np.array([float(c) for c in closes[-self.need_bars :]], dtype=np.float64)
        fast, slow = float(ema(arr, FAST)[-1]), float(ema(arr, SLOW)[-1])
        weight = Decimal(1) if fast > slow else Decimal(0)
        inputs = {
            "close": closes[-1],
            "ema20": _q(fast),
            "ema60": _q(slow),
            "bars": len(arr),
            "target_weight": weight,
        }
        word = "보유" if weight else "현금"
        return WeeklyTarget(weight, f"4시간 EMA20 {'>' if weight else '<='} EMA60 → {word}", inputs)


SWING: dict[str, type[EmaTrend4h]] = {"t2_ema4h": EmaTrend4h}
