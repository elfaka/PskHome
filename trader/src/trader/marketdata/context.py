"""시장 맥락 — 엔진·위험 관리가 보는 지연·집계 데이터 자리 (지금은 NullContextProvider 만 있다).

주식 시절의 지수·VIX·수급·상하한가 공급부는 코인 전환(2026-12-01)으로 지웠다 (archive/stock-trader). 자료형은 P1 에서 코인용으로 정리한다.

체결 시세와 달리 **지연·집계 데이터**다. 값마다 데이터 시각을 함께 두고,
쓰는 쪽(점수 전략·위험 관리)이 신선도를 판단한다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True, slots=True)
class FlowPoint:
    at: datetime
    foreigner: Decimal
    institution: Decimal


@dataclass(frozen=True, slots=True)
class SymbolContext:
    # 오늘 장중 누적 순매수 기록 (오래된 순, 최근 몇 개)
    flows: tuple[FlowPoint, ...] = ()
    upper_limit: Decimal | None = None
    lower_limit: Decimal | None = None
    limits_date: date | None = None


@dataclass(frozen=True, slots=True)
class MarketContext:
    kospi_change_rate: Decimal | None = None  # 비율 (0.01 = 1%)
    kospi_ts: datetime | None = None
    vix_value: Decimal | None = None
    vix_level: str | None = None  # CALM / NORMAL / ELEVATED / FEAR
    vix_ts: datetime | None = None
    symbols: dict[str, SymbolContext] = field(default_factory=dict)
    # 이 공급부가 상·하한가를 주는가. 준다면 값이 없을 때 매수를 막는다
    provides_price_limits: bool = False


class ContextProvider(Protocol):
    def snapshot(self) -> MarketContext: ...

    async def run(self) -> None: ...


class NullContextProvider:
    """모의 생성·CSV 재생용 — 맥락 데이터가 없다."""

    def snapshot(self) -> MarketContext:
        return MarketContext()

    async def run(self) -> None:
        return None
