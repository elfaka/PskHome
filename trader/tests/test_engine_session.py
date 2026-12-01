"""24시간 시장 — 밤·주말·거래일 경계(KST 09:00)에도 시세·봉·판단이 이어진다 (MySQL 없이 — store 는 가짜).

주식 시절에는 정규장(09:00~15:30) 밖 체결을 버렸다. 코인에서 그렇게 하면 밤·주말에 손절·목표 규칙 청산이 돌지 않는다.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

from trader.clock import KST, SimClock
from trader.domain import Bar, Quote
from trader.engine import Engine, EngineConfig, StrategySlot
from trader.strategy.ma_cross import MovingAverageCross

BTC = "KRW-BTC"
SAT = datetime(2026, 11, 28, tzinfo=KST)  # 토요일


def make_engine(start: datetime = SAT) -> Engine:
    eng = Engine(
        cfg=EngineConfig(
            symbols=[BTC],
            bar_interval_s=60,
            max_missing_bars=2,
            quote_flush_size=10_000,
            killswitch_poll_s=1,
            health_check_s=60,
        ),
        store=MagicMock(),
        broker=MagicMock(),
        clock=SimClock(start),
        lock=None,
        strategies=[StrategySlot(MovingAverageCross(3, 8, Decimal(1_000_000)), False)],
        risk=MagicMock(),
        account_id=1,
    )
    events: list[tuple[str, Any]] = []
    judged: list[datetime] = []
    exits: list[datetime] = []

    def record(kind: str, detail: Any, symbol: str | None = None) -> None:
        events.append((kind, detail))

    async def noop(*a: Any, **k: Any) -> None:
        return None

    async def rule_exits(q: Quote) -> None:
        exits.append(q.ts)

    def stop(sym: str) -> Any:
        judged.append(eng.clock.now())
        raise RuntimeError("판단 전에서 멈춘다 — 이 테스트는 봉·판단 시점만 본다")

    eng._safe_risk_event = record  # type: ignore[method-assign]
    eng._poll_killswitch = noop  # type: ignore[method-assign]
    eng._rule_exits = rule_exits  # type: ignore[method-assign]
    eng._update_day_baseline = lambda: None  # type: ignore[method-assign]
    eng._portfolio_view = stop  # type: ignore[method-assign]
    eng._db_failed = lambda *a, **k: None  # type: ignore[method-assign]
    eng.events = events  # type: ignore[attr-defined]
    eng.judged = judged  # type: ignore[attr-defined]
    eng.exits_checked = exits  # type: ignore[attr-defined]
    return eng


def quote(ts: datetime, price: int = 100_000_000) -> Quote:
    return Quote(BTC, ts, Decimal(price), Decimal("0.01"), bid=None, ask=None, source="test")


async def test_night_and_weekend_quotes_make_bars_and_reach_rule_exits() -> None:
    eng = make_engine()
    ts = [SAT.replace(hour=3) + timedelta(minutes=i, seconds=3) for i in range(5)]  # 토요일 새벽 3시
    for t in ts:
        await eng._on_quote(quote(t))
    assert eng.stats["quotes"] == 5
    assert eng.stats["bars"] == 4
    assert eng.exits_checked == ts  # type: ignore[attr-defined]  # 손절·목표 검사가 밤에도 돈다
    assert eng.judged == ts[1:]  # type: ignore[attr-defined]


async def test_day_boundary_at_0900_does_not_drop_or_skip_bars() -> None:
    eng = make_engine(SAT.replace(hour=8, minute=58))
    ts = [SAT.replace(hour=8, minute=58) + timedelta(minutes=i, seconds=3) for i in range(5)]  # 08:58 ~ 09:02
    for t in ts:
        await eng._on_quote(quote(t))
    assert [k for k, _ in eng.events if k == "DATA_GAP"] == []  # type: ignore[attr-defined]
    # 08:59 봉은 09:00 첫 시세 때 완성되고, 경계를 넘었어도 판단한다 (연속 시장이다)
    assert eng.judged == ts[1:]  # type: ignore[attr-defined]


async def test_a_real_gap_is_still_caught() -> None:
    eng = make_engine()
    ts = [SAT.replace(hour=1) + timedelta(minutes=i, seconds=3) for i in range(3)]
    ts += [SAT.replace(hour=1, minute=10) + timedelta(minutes=i, seconds=3) for i in range(3)]
    for t in ts:
        await eng._on_quote(quote(t))
    gaps = [d for k, d in eng.events if k == "DATA_GAP"]  # type: ignore[attr-defined]
    assert len(gaps) == 1 and gaps[0]["missing"] == 7
    assert eng.health.data_issues[BTC] == "봉 누락 7개"


async def test_a_bar_that_ended_long_ago_is_not_traded() -> None:
    """시세가 한참 끊겼다가 이어지면 그 앞 봉은 지표에만 이어 붙이고 판단하지 않는다."""
    eng = make_engine()
    first = SAT.replace(hour=2, second=3)
    await eng._on_quote(quote(first))
    eng.clock = SimClock(first + timedelta(minutes=30))
    await eng._on_quote(quote(first + timedelta(minutes=30)))
    assert eng.judged == []  # type: ignore[attr-defined]
    last = eng.indicators[BTC].last
    assert last is not None and last.bars == 1


def test_warm_up_uses_every_bar() -> None:
    eng = make_engine()

    def bar(start: datetime, price: int) -> Bar:
        p = Decimal(price)
        return Bar(BTC, 60, start, p, p, p, p, Decimal("0.01"))

    night = [bar(SAT.replace(hour=2) + timedelta(minutes=i), 100_000_000) for i in range(3)]
    eng._feed_history(BTC, night)
    snap = eng.indicators[BTC].last
    assert snap is not None and snap.bars == 3
