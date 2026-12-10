"""결합 규칙 — 가격·맥락·이슈 점수를 합쳐 신호를 정한다. 규칙 코드이며 AI 가 아니다.

| 조건 | 보유 없음 | 보유 중 |
|---|---|---|
| 이슈 거부권(악재) | WAIT | EXIT |
| 합계 ≥ buy_threshold + 가격 점수 있음 + VWAP 위 + 거래량 비율 ≥ min_volume_ratio + 이슈가 매수를 막지 않음 | BUY | HOLD |
| 합계 ≥ watch_threshold | WAIT (매수 관찰) | HOLD |
| 합계 ≤ exit_threshold | WAIT (매도 관찰) | EXIT |
| 그 외 | WAIT | HOLD |

데이터가 없는 항목은 0점이다 (있는 항목만으로 환산하지 않는다).
예외: `rescale_unconfigured_issue` 면 이슈 공급부가 **없을 때(NOT_CONFIGURED)만** 이슈 만점을 빼고 100점으로 환산한다
(합계 × 전체 만점 / (전체 만점 − 이슈 만점), 지금 90 → 100). 실패·지연(FAILED/STALE)은 환산하지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Literal

from trader.indicators import IndicatorSnapshot
from trader.scoring.types import ComponentScore, IssueAssessment, IssueStatus

Verdict = Literal["BUY", "WAIT", "HOLD", "EXIT"]
SCORE_Q = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class CombinationRule:
    buy_threshold: Decimal = Decimal(80)
    watch_threshold: Decimal = Decimal(65)
    exit_threshold: Decimal = Decimal(30)
    min_volume_ratio: Decimal = Decimal("1.5")
    # 이슈 공급부가 없을 때 만점을 100 으로 환산 (그림자 비교용, intraday_score_norm)
    rescale_unconfigured_issue: bool = False


@dataclass(frozen=True, slots=True)
class Combined:
    verdict: Verdict
    total: Decimal
    reason: str
    invalidation: tuple[str, ...] = ()
    raw_total: Decimal | None = None  # 환산 전 합계 (환산했을 때만)


def combine(
    rule: CombinationRule,
    *,
    price: ComponentScore,
    context: ComponentScore,
    issue: IssueAssessment,
    indicators: IndicatorSnapshot | None,
    holding: bool,
    can_add: bool,
    now: datetime,
) -> Combined:
    raw = price.points + context.points + issue.points
    scale = _scale(rule, price, context, issue)
    total = raw if scale is None else (raw * scale).quantize(SCORE_Q)
    result = _decide(rule, total, price, issue, indicators, holding=holding, can_add=can_add)
    return result if scale is None else replace(result, raw_total=raw)


def _scale(
    rule: CombinationRule, price: ComponentScore, context: ComponentScore, issue: IssueAssessment
) -> Decimal | None:
    """환산 배율 (전체 만점 / 이슈 뺀 만점). 환산하지 않으면 None."""
    if not rule.rescale_unconfigured_issue or issue.status is not IssueStatus.NOT_CONFIGURED:
        return None
    full = price.max_points + context.max_points + issue.max_points
    rest = full - issue.max_points
    return full / rest if rest > 0 else None


def _decide(
    rule: CombinationRule,
    total: Decimal,
    price: ComponentScore,
    issue: IssueAssessment,
    indicators: IndicatorSnapshot | None,
    *,
    holding: bool,
    can_add: bool,
) -> Combined:
    if issue.veto:
        why = f"이슈 거부권: {', '.join(issue.reasons) or '악재'}"
        return Combined("EXIT" if holding else "WAIT", total, why)

    if holding:
        if total <= rule.exit_threshold:
            return Combined("EXIT", total, f"합계 {total} ≤ {rule.exit_threshold}", ("합계 45 이상 회복",))
        return Combined("HOLD", total, f"합계 {total}")

    if not price.available or indicators is None:
        return Combined("WAIT", total, "가격 점수 없음 (지표 준비 중 또는 모델 실패)")

    if total >= rule.buy_threshold and can_add:
        blockers = []
        if indicators.vwap is None or indicators.close <= indicators.vwap:
            blockers.append("VWAP 아래")
        if indicators.volume_ratio is None or indicators.volume_ratio < rule.min_volume_ratio:
            blockers.append("거래량 부족")
        if issue.blocks_entry:
            blockers.append(f"이슈 점수 {issue.status.value}")
        if not blockers:
            return Combined(
                "BUY",
                total,
                f"합계 {total} ≥ {rule.buy_threshold}, VWAP 위, 거래량 {indicators.volume_ratio:.1f}배",
                ("VWAP 하회", "외국인·기관 순매도 전환", "거래량 감소", "악재 공시"),
            )
        return Combined("WAIT", total, f"합계 {total} 이지만 매수 보류: {', '.join(blockers)}")

    if issue.status in (IssueStatus.FAILED, IssueStatus.STALE):
        return Combined("WAIT", total, f"합계 {total}, 이슈 점수 {issue.status.value}")
    label = (
        "매수 관찰"
        if total >= rule.watch_threshold
        else "매도 관찰"
        if total <= rule.exit_threshold
        else "관망"
    )
    return Combined("WAIT", total, f"합계 {total} {label}")
