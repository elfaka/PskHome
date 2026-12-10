"""신호 성과 평가 — 신호 이후 실제 가격 흐름을 기록해 신호가 쓸모 있었는지 사후에 본다.

horizon: 5분·15분·30분 뒤, 그리고 그날 장 마감(session_close). 매수 신호는 "rule"(규칙대로 거래했다면, 아래)과
"rule15m"(같은 평가, 손절·목표 폭만 15분봉 ATR)도.
direction: BUY=+1 (오르면 좋음), SELL/EXIT=-1 (내리면 좋음 — 판 뒤에 떨어졌으면 잘 판 것).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any

from trader.clock import KST, to_kst
from trader.domain import Bar
from trader.indicators import IndicatorBook
from trader.marketdata.bars import bucket_start

PCT = Decimal("0.000001")
HORIZONS: tuple[tuple[str, timedelta], ...] = (
    ("5m", timedelta(minutes=5)),
    ("15m", timedelta(minutes=15)),
    ("30m", timedelta(minutes=30)),
)


def horizons_for(signal_ts: datetime, session_close: time) -> list[tuple[str, datetime]]:
    out = [(name, signal_ts + d) for name, d in HORIZONS]
    close = datetime.combine(to_kst(signal_ts).date(), session_close, KST)
    if close > signal_ts:
        out.append(("close", close))
    return out


def direction_of(action: str) -> int:
    return 1 if action == "BUY" else -1


def evaluate(ref: Decimal, direction: int, bars: list[Bar]) -> dict[str, Any]:
    """bars: 신호 이후 ~ 만기 이전 봉 (오래된 순)."""
    if not bars or ref <= 0:
        return {"status": "NO_DATA"}
    close = bars[-1].close
    hi = max(b.high for b in bars)
    lo = min(b.low for b in bars)

    def pct(x: Decimal) -> Decimal:
        return (x / ref).quantize(PCT)

    if direction > 0:
        ret, mfe, mae = pct(close - ref), pct(hi - ref), pct(lo - ref)
    else:
        ret, mfe, mae = pct(ref - close), pct(ref - lo), pct(ref - hi)
    return {
        "status": "DONE",
        "close_price": close,
        "max_price": hi,
        "min_price": lo,
        "return_pct": ret,
        "mfe_pct": mfe,
        "mae_pct": mae,
    }


# ── 규칙대로 거래했다면 (horizon = "rule") ───────────────────────────────────
#
# 매수 신호마다 위험 관리와 같은 규칙으로 샀다고 보고 따라간다 (측정만, 주문과 무관):
# - 진입: 신호 다음 봉 시가 + 슬리피지 (가상 체결처럼 불리하게)
# - 손절 = 신호 종가 − ATR × 손절 배수 (올림), 목표 = 신호 종가 + ATR × 목표 배수 (내림) — 위험 관리와 같은 계산
# - 이후 봉에서 먼저 닿는 쪽으로 판다 (− 슬리피지). 한 봉에서 둘 다 닿으면 손절, 시가가 이미 넘었으면 그 시가
# - 둘 다 닿지 않으면 만기(장마감 청산 시각, 없으면 장 마감) 직전 봉 종가에 판다
# - 수익률은 수수료·세금·슬리피지를 뺀 순수익. 전략의 매도 신호는 반영하지 않는다
RULE = "rule"


@dataclass(frozen=True, slots=True)
class RuleLevels:
    """신호 시점에 정한 손절·목표가와 비용 비율 (평가 때 그대로 쓴다)."""

    stop: Decimal
    take: Decimal
    cost_buy: Decimal  # 매수 수수료율
    cost_sell: Decimal  # 매도 수수료율 + 거래세율
    slippage: Decimal  # 편도 슬리피지 비율


def rule_due(signal_ts: datetime, eod_exit: time | None, session_close: time) -> datetime | None:
    """규칙 평가 만기 — 그날 장마감 청산 시각(없으면 장 마감). 신호가 그 뒤면 None."""
    due = datetime.combine(to_kst(signal_ts).date(), eod_exit or session_close, KST)
    return due if due > signal_ts else None


def rule_levels(
    ref: Decimal, atr: Decimal, stop_mult: Decimal, take_mult: Decimal, price_decimals: int = 0
) -> tuple[Decimal, Decimal] | None:
    """위험 관리(`RiskManager`)와 같은 손절·목표가. 계산할 수 없으면 None."""
    if atr <= 0 or ref <= 0:
        return None
    exp = Decimal(1).scaleb(-price_decimals)
    stop = (ref - atr * stop_mult).quantize(exp, rounding=ROUND_CEILING)
    take = (ref + atr * take_mult).quantize(exp, rounding=ROUND_FLOOR)
    if stop <= 0 or take <= ref:
        return None
    return stop, take


def evaluate_rule(
    stop: Decimal,
    take: Decimal,
    buy_cost: Decimal,
    sell_cost: Decimal,
    slip: Decimal,
    bars: list[Bar],
) -> dict[str, Any]:
    """bars: 신호 다음 봉 ~ 만기 이전 봉 (오래된 순). buy_cost·sell_cost 는 수수료(+세금) 비율, slip 은 편도 슬리피지 비율."""
    if not bars:
        return {"status": "NO_DATA"}
    entry = bars[0].open * (1 + slip)
    raw_exit = bars[-1].close
    hi, lo = bars[0].open, bars[0].open
    for i, b in enumerate(bars):
        if i > 0 and b.open <= stop:
            raw_exit = b.open  # 시가가 이미 손절가 아래
            lo = min(lo, b.open)
            break
        if i > 0 and b.open >= take:
            raw_exit = b.open
            hi = max(hi, b.open)
            break
        hi, lo = max(hi, b.high), min(lo, b.low)
        if b.low <= stop:
            raw_exit = stop  # 한 봉에서 둘 다 닿아도 손절 (보수적)
            break
        if b.high >= take:
            raw_exit = take
            break
    exit_price = raw_exit * (1 - slip)
    paid = entry * (1 + buy_cost)
    got = exit_price * (1 - sell_cost)
    return {
        "status": "DONE",
        "close_price": exit_price.quantize(Decimal("0.0001")),
        "max_price": hi,
        "min_price": lo,
        "return_pct": (got / paid - 1).quantize(PCT),
        "mfe_pct": (hi / entry - 1).quantize(PCT),
        "mae_pct": (lo / entry - 1).quantize(PCT),
    }


# ── 규칙대로 (15분봉 ATR) — horizon = "rule15m" (보완 5번, 측정만) ─────────────
#
# "rule" 과 같은 평가인데 손절·목표 폭을 15분봉 ATR(14) 로 잡는다. 실제 위험 관리는 1분봉 ATR 그대로다.
# 15분봉은 DB 1분봉을 유닉스 시각 기준 15분 구간(09:00 KST 정렬)으로 묶고, 신호 시각까지 끝난 구간만 쓴다.
RULE_15M = "rule15m"
RULE_HORIZONS: frozenset[str] = frozenset({RULE, RULE_15M})
ATR15_INTERVAL_S = 900
ATR15_BUCKETS = 40  # Wilder 시드 14개 + 다듬기 — 같은 1분봉이면 같은 값 (재시작·채우기에서도)
ATR15_SOURCE_BARS = (ATR15_BUCKETS + 1) * 15  # 1분봉 기준 읽을 개수 (맨 앞 잘린 구간은 버려진다)


def resample(bars: list[Bar], interval_s: int, until: datetime) -> list[Bar]:
    """작은 봉(오래된 순)을 interval_s 구간으로 묶는다. until 까지 끝난 구간만 (진행 중인 구간은 미래 정보라 뺀다)."""
    out: list[Bar] = []
    for b in bars:
        start = bucket_start(b.start_ts, interval_s)
        if start + timedelta(seconds=interval_s) > until:
            continue
        last = out[-1] if out else None
        if last is not None and last.start_ts == start:
            out[-1] = Bar(
                symbol=last.symbol,
                interval_s=interval_s,
                start_ts=start,
                open=last.open,
                high=max(last.high, b.high),
                low=min(last.low, b.low),
                close=b.close,
                volume=last.volume + b.volume,
            )
        else:
            out.append(
                Bar(
                    symbol=b.symbol,
                    interval_s=interval_s,
                    start_ts=start,
                    open=b.open,
                    high=b.high,
                    low=b.low,
                    close=b.close,
                    volume=b.volume,
                )
            )
    return out


def atr_15m(bars: list[Bar], until: datetime) -> Decimal | None:
    """1분봉(오래된 순)으로 until 시점의 15분봉 ATR(14, 엔진 지표와 같은 Wilder 계산). 구간이 모자라면 None."""
    buckets = resample(bars, ATR15_INTERVAL_S, until)[-ATR15_BUCKETS:]
    if len(buckets) < 15:
        return None
    book = IndicatorBook()
    for b in buckets:
        book.add(b)
    return book.last.atr14 if book.last is not None else None
