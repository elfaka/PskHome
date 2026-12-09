"""스윙 검증의 비용·청산 기준 (수수료·세금·슬리피지, ATR 배수, 청산 사유 번호).

예전 ML 라벨 모듈(`ml/labels.py`)에서 스윙 검증이 쓰던 부분만 옮겼다 (ML 학습은 2026-12-09 삭제).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from decimal import Decimal

# 청산 사유 번호 (손절·목표·시간 만료)
STOP, TAKE, TIMEOUT = 0, 1, 2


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
