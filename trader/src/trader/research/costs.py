"""검증용 거래 비용 — 수수료·세금·슬리피지 (모두 인자로 받는다, 기본값 없음)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class CostParams:
    commission_buy: Decimal
    commission_sell: Decimal
    sell_tax: Decimal
    slippage_bps: Decimal

    def as_dict(self) -> dict[str, str]:
        return {
            k: str(getattr(self, k))
            for k in ("commission_buy", "commission_sell", "sell_tax", "slippage_bps")
        }
