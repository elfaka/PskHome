"""시장 맥락 — 체결 시세 밖의 지연·집계 데이터를 전략·위험 관리에 넘기는 자리.

지금은 비어 있다 (NullContextProvider). 주식 시절의 지수·VIX·수급·상하한가 공급부는 코인 전환(2026-12-01)으로 지웠다
(archive/stock-trader). 코인용 맥락(예: 시장 전체 지표)이 필요해지면 값마다 데이터 시각을 함께 두고,
쓰는 쪽이 신선도를 판단하게 넣는다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class MarketContext:
    """맥락 데이터 묶음 (지금은 항목이 없다)."""


class ContextProvider(Protocol):
    def snapshot(self) -> MarketContext: ...

    async def run(self) -> None: ...


class NullContextProvider:
    """맥락 데이터가 없다."""

    def snapshot(self) -> MarketContext:
        return MarketContext()

    async def run(self) -> None:
        return None
