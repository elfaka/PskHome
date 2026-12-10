"""가격 점수 · 이슈 점수 · 결합 규칙."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from tests.fakes import T0
from tests.test_performance_and_score import FLAT, bar, full_ctx, strong_ind
from trader.indicators import IndicatorSnapshot
from trader.scoring.issue import safe_latest
from trader.scoring.price import RulePriceScorer
from trader.scoring.types import ComponentScore, IssueAssessment, IssueStatus, ScorePart
from trader.strategy.base import MarketView, PortfolioView
from trader.strategy.intraday_score import IntradayScore

HOLDING = PortfolioView(Decimal(10), Decimal(0), Decimal(0))


class FixedIssue:
    source = "test-llm"
    model_version = "fake-1"

    def __init__(self, a: IssueAssessment) -> None:
        self.a = a

    def latest(self, symbol: str, now: datetime) -> IssueAssessment:
        return self.a


class BrokenIssue:
    source = "test-llm"
    model_version = "fake-1"

    def latest(self, symbol: str, now: datetime) -> IssueAssessment:
        raise TimeoutError("llm timeout")


class FakeMlPrice:
    """4단계 ML 공급부 자리 — 같은 0~30 점 척도."""

    source = "ml"
    model_version = "lgbm-2026-11-test"

    def __init__(self, points: int, fail: bool = False) -> None:
        self.points, self.fail = points, fail

    def score(self, symbol: str, indicators: IndicatorSnapshot | None, now: datetime) -> ComponentScore:
        if self.fail:
            raise RuntimeError("model file missing")
        return ComponentScore(
            "price",
            (ScorePart("ml", Decimal(self.points), Decimal(30), "모델 예측"),),
            self.source,
            self.model_version,
        )


def run(strategy: IntradayScore, view: PortfolioView = FLAT) -> object:
    return strategy.on_bar(
        bar(0, 70_000), view, MarketView(now=T0, indicators=strong_ind(), context=full_ctx(T0))
    )


def good_issue(points: int = 10, veto: bool = False) -> IssueAssessment:
    return IssueAssessment(
        IssueStatus.OK, Decimal(points), veto=veto, reasons=("반도체 수출 호조",), source="test-llm"
    )


def test_issue_points_add_to_total_and_are_recorded() -> None:
    d = run(IntradayScore(Decimal(1_000_000), issue=FixedIssue(good_issue(10))))
    assert d.score == Decimal(100) and d.action == "BUY"  # type: ignore[attr-defined]
    comp = d.inputs["components"]  # type: ignore[attr-defined]
    assert comp["issue"]["status"] == "OK" and comp["issue"]["source"] == "test-llm"
    assert comp["price"]["source"] == "rules" and comp["price"]["model_version"] == "rules-v1"


def test_veto_blocks_buy_and_exits_holding() -> None:
    bad = IssueAssessment(IssueStatus.OK, Decimal(0), veto=True, reasons=("횡령 공시",))
    s = IntradayScore(Decimal(1_000_000), issue=FixedIssue(bad))
    flat = run(s)
    assert flat.action == "WAIT" and "거부권" in flat.reason  # type: ignore[attr-defined]
    held = run(s, HOLDING)
    assert held.action == "EXIT" and held.qty == Decimal(10)  # type: ignore[attr-defined]


def test_ai_failure_or_stale_blocks_new_entries_only() -> None:
    for scorer in (BrokenIssue(), FixedIssue(IssueAssessment(IssueStatus.STALE))):
        s = IntradayScore(Decimal(1_000_000), issue=scorer)  # type: ignore[arg-type]
        d = run(s)
        assert d.action == "WAIT" and "매수 보류" in d.reason  # type: ignore[attr-defined]
        # 보유분은 실패 때문에 강제 청산하지 않는다
        assert run(s, HOLDING).action == "HOLD"  # type: ignore[attr-defined]


def test_safe_latest_rejects_malformed_assessment() -> None:
    weird = IssueAssessment(IssueStatus.OK, Decimal(50))  # 만점(10) 초과
    assert safe_latest(FixedIssue(weird), "005930", T0).status is IssueStatus.FAILED
    assert safe_latest(BrokenIssue(), "005930", T0).status is IssueStatus.FAILED


def test_price_scorer_is_swappable_and_failure_means_no_buy() -> None:
    ml = IntradayScore(Decimal(1_000_000), price=FakeMlPrice(30))
    d = run(ml)
    assert d.action == "BUY"  # type: ignore[attr-defined]
    assert d.inputs["components"]["price"]["model_version"] == "lgbm-2026-11-test"  # type: ignore[attr-defined]
    broken = IntradayScore(Decimal(1_000_000), price=FakeMlPrice(30, fail=True))
    d = run(broken)
    assert d.action == "WAIT" and "가격 점수 없음" in d.reason  # type: ignore[attr-defined]


def test_rule_price_scorer_without_indicators_is_unavailable() -> None:
    s = RulePriceScorer().score("005930", None, T0)
    assert not s.available and s.points == 0 and s.max_points == 30


def test_engine_restores_shadow_positions_from_today_signals() -> None:
    """재시작 시 그림자 가상 보유를 오늘 기록에서 되살린다 (수량은 inputs.signal_qty)."""
    from trader.clock import SimClock
    from trader.engine import Engine, StrategySlot

    class Store:
        def shadow_signals_since(
            self, ids: list[str], since: datetime
        ) -> list[tuple[str, str, str, Decimal | None]]:
            assert ids == ["intraday_score"]
            return [
                ("intraday_score", "005930", "BUY", Decimal(10)),
                ("intraday_score", "000660", "BUY", Decimal(3)),
                ("intraday_score", "000660", "EXIT", Decimal(3)),
                ("intraday_score", "005930", "BUY", None),  # 수량 없는 기록은 무시
            ]

    eng = Engine.__new__(Engine)
    eng.strategies = [StrategySlot(IntradayScore(Decimal(1)), shadow=True)]
    eng.store = Store()  # type: ignore[assignment]
    eng.clock = SimClock(T0)
    eng.shadow_pos = {}
    eng._restore_shadow_positions()
    assert eng.shadow_pos == {("intraday_score", "005930"): Decimal(10)}


# ── 100점 환산 (보완 4번, intraday_score_norm) ─────────────────────────────


def _parts(price: int, context: int) -> tuple[ComponentScore, ComponentScore]:
    return (
        ComponentScore("price", (ScorePart("p", Decimal(price), Decimal(30), ""),), "rules", "v"),
        ComponentScore("context", (ScorePart("c", Decimal(context), Decimal(60), ""),), "rules", "v"),
    )


def _combine(rule: object, price: int, context: int, issue: IssueAssessment, holding: bool = False) -> object:
    from trader.scoring.combine import combine

    p, c = _parts(price, context)
    return combine(
        rule,  # type: ignore[arg-type]
        price=p,
        context=c,
        issue=issue,
        indicators=strong_ind(),
        holding=holding,
        can_add=True,
        now=T0,
    )


NONE = IssueAssessment(IssueStatus.NOT_CONFIGURED)


def test_rescale_turns_90_point_scale_into_100_only_without_issue_supplier() -> None:
    from trader.scoring.combine import CombinationRule

    norm, base = CombinationRule(rescale_unconfigured_issue=True), CombinationRule()
    r = _combine(norm, 24, 48, NONE)  # 72 / 90 → 80
    assert r.total == Decimal("80.00") and r.raw_total == Decimal(72) and r.verdict == "BUY"  # type: ignore[attr-defined]
    b = _combine(base, 24, 48, NONE)
    assert b.total == Decimal(72) and b.raw_total is None and b.verdict == "WAIT"  # type: ignore[attr-defined]
    # 이슈 공급부가 실패·지연이면 환산하지 않고 매수를 막는다
    for status in (IssueStatus.STALE, IssueStatus.FAILED):
        s = _combine(norm, 30, 60, IssueAssessment(status))
        assert s.total == Decimal(90) and s.raw_total is None and s.verdict == "WAIT"  # type: ignore[attr-defined]
    # 공급부가 정상이면 이미 100점 척도 — 환산하지 않는다
    ok = _combine(norm, 24, 48, IssueAssessment(IssueStatus.OK, Decimal(5)))
    assert ok.total == Decimal(77) and ok.raw_total is None  # type: ignore[attr-defined]


def test_rescale_applies_to_exit_threshold_too() -> None:
    from trader.scoring.combine import CombinationRule

    norm = CombinationRule(rescale_unconfigured_issue=True)
    assert _combine(norm, 9, 18, NONE, holding=True).verdict == "EXIT"  # type: ignore[attr-defined]  # 27 → 30.00
    held = _combine(norm, 10, 18, NONE, holding=True)  # 28 → 31.11
    assert held.verdict == "HOLD" and held.total == Decimal("31.11")  # type: ignore[attr-defined]
    assert _combine(CombinationRule(), 10, 18, NONE, holding=True).verdict == "EXIT"  # type: ignore[attr-defined]


def test_rescaled_strategy_records_raw_total() -> None:
    from trader.scoring.combine import CombinationRule

    norm = IntradayScore(
        Decimal(1_000_000), "intraday_score_norm", rule=CombinationRule(rescale_unconfigured_issue=True)
    )
    d = run(norm)
    assert d.inputs["rescale"]["scaled"] == d.score  # type: ignore[attr-defined]
    assert d.inputs["rescale"]["raw"] < d.score  # type: ignore[attr-defined]
    assert "rescale" not in run(IntradayScore(Decimal(1_000_000))).inputs  # type: ignore[attr-defined]


def test_default_settings_run_rescaled_strategy_as_shadow() -> None:
    from tests.conftest import make_settings
    from trader.app import build_strategies

    slots = {slot.strategy.id: slot for slot in build_strategies(make_settings())}
    assert set(slots) == {"ma_cross", "intraday_score", "intraday_score_norm"}
    assert slots["intraday_score_norm"].shadow and slots["intraday_score"].shadow
    assert not slots["ma_cross"].shadow
    norm = slots["intraday_score_norm"].strategy
    assert norm.rule.rescale_unconfigured_issue  # type: ignore[attr-defined]
