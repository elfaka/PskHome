"""정규장 밖 체결·봉을 봉·지표에 섞지 않는다 (MySQL 없이 — store 는 가짜).

- 토스 시세에는 NXT 프리마켓(08:00~08:50) 체결이 섞여 온다 (오늘 VWAP 에 섞이면 안 된다).
- 종가 단일가(15:20~15:30) 뒤 종가 체결이 15:30~15:33 에 찍힌다. 15:35 까지 폴링하면 그 체결로 봉이 생기고,
  봉은 다음 체결이 와야 완성되므로 다음 날 09:00 첫 체결 때 15:19 봉과 비교돼 "봉 누락 10~12개" 가
  장 시작마다 잡혔다 (2026-11-30·12-01 운영. 11-30 에는 프리마켓 탓으로 보고 장 전만 걸렀다).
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

DAY = datetime(2026, 11, 30, tzinfo=KST)  # 월요일


def make_engine() -> tuple[Engine, list[tuple[str, Any]]]:
    eng = Engine(
        cfg=EngineConfig(
            symbols=["005930"],
            bar_interval_s=60,
            max_missing_bars=2,
            quote_flush_size=10_000,
            killswitch_poll_s=1,
            health_check_s=60,
        ),
        store=MagicMock(),
        broker=MagicMock(),
        clock=SimClock(DAY.replace(hour=8)),
        lock=None,
        strategies=[StrategySlot(MovingAverageCross(3, 8, Decimal(1_000_000)), False)],
        risk=MagicMock(),
        account_id=1,
    )
    events: list[tuple[str, Any]] = []

    def record(kind: str, detail: Any, symbol: str | None = None) -> None:
        events.append((kind, detail))

    async def noop(*a: Any, **k: Any) -> None:
        return None

    judged: list[datetime] = []

    def stop(sym: str) -> Any:
        judged.append(eng.clock.now())
        raise RuntimeError("판단 전에서 멈춘다 — 이 테스트는 봉·누락 감지만 본다")

    eng._safe_risk_event = record  # type: ignore[method-assign]
    eng._poll_killswitch = noop  # type: ignore[method-assign]
    eng._rule_exits = noop  # type: ignore[method-assign]
    eng._update_day_baseline = lambda: None  # type: ignore[method-assign]
    eng._portfolio_view = stop  # type: ignore[method-assign]
    eng._db_failed = lambda *a, **k: None  # type: ignore[method-assign]
    eng.judged = judged  # type: ignore[attr-defined]
    return eng, events


def quote(ts: datetime, price: int = 70000) -> Quote:
    return Quote("005930", ts, Decimal(price), Decimal(10), bid=None, ask=None, source="test")


async def test_pre_market_trades_do_not_make_a_gap_at_the_open() -> None:
    eng, events = make_engine()
    pre = [DAY.replace(hour=8, minute=34, second=5), DAY.replace(hour=8, minute=49, second=40)]
    regular = [DAY.replace(hour=9) + timedelta(minutes=i, seconds=3) for i in range(6)]
    for t in pre + regular:
        await eng._on_quote(quote(t))

    assert [k for k, _ in events if k == "DATA_GAP"] == []
    assert "005930" not in eng.health.data_issues
    assert eng.stats["off_session_skipped"] == 2
    # 시세 기록·현재가에도 넣지 않는다 (quotes 테이블 건수 = stats["quotes"])
    assert eng.stats["quotes"] == 6
    assert eng.quotes["005930"].ts == regular[-1]
    # 09:00~09:04 봉 5개만 (09:05 는 아직 만드는 중)
    assert eng.stats["bars"] == 5


async def test_closing_auction_trade_does_not_make_a_gap_at_the_next_open() -> None:
    eng, events = make_engine()
    prev_day = DAY.replace(day=27)  # 금요일
    eng.clock = SimClock(prev_day.replace(hour=15))
    day1 = [prev_day.replace(hour=15, minute=18, second=3), prev_day.replace(hour=15, minute=19, second=3)]
    closing = [prev_day.replace(hour=15, minute=32, second=10)]  # 종가 단일가 체결 (운영 005930: 15:32)
    day2 = [DAY.replace(hour=9) + timedelta(minutes=i, seconds=3) for i in range(3)]
    for t in day1 + closing + day2:
        await eng._on_quote(quote(t))

    assert [k for k, _ in events if k == "DATA_GAP"] == []
    assert "005930" not in eng.health.data_issues
    assert eng.stats["off_session_skipped"] == 1
    # 봉: 15:18(금) · 15:19(금, 월요일 09:00 에 완성) · 09:00 · 09:01
    assert eng.stats["bars"] == 4
    # 전날 15:19 봉은 월요일 첫 체결 때 완성되지만 판단하지 않는다 — 판단은 15:18 봉(금)과 09:00·09:01 봉뿐
    assert eng.judged == [day1[1], day2[1], day2[2]]  # type: ignore[attr-defined]
    # 지표에는 이어 붙인다
    last = eng.indicators["005930"].last
    assert last is not None and last.bars == 4


async def test_a_real_gap_during_the_session_is_still_caught() -> None:
    eng, events = make_engine()
    ts = [DAY.replace(hour=9) + timedelta(minutes=i, seconds=3) for i in range(3)]
    ts += [DAY.replace(hour=9, minute=10) + timedelta(minutes=i, seconds=3) for i in range(3)]
    for t in ts:
        await eng._on_quote(quote(t))
    gaps = [d for k, d in events if k == "DATA_GAP"]
    assert len(gaps) == 1 and gaps[0]["missing"] == 7
    assert eng.health.data_issues["005930"] == "봉 누락 7개"


def test_warm_up_uses_regular_session_bars_only() -> None:
    eng, _ = make_engine()

    def bar(start: datetime, price: int) -> Bar:
        p = Decimal(price)
        return Bar("005930", 60, start, p, p, p, p, Decimal(10))

    # 백엔드 1분봉에는 NXT 프리마켓(08:00~08:50)·애프터마켓(15:30 이후) 봉도 있다
    pre = [bar(DAY.replace(hour=8) + timedelta(minutes=i), 90000) for i in range(50)]
    after = [bar(DAY.replace(hour=15, minute=40) + timedelta(minutes=i), 90000) for i in range(5)]
    eng._feed_history("005930", pre + after)
    assert eng.indicators["005930"].last is None

    regular = [bar(DAY.replace(hour=9) + timedelta(minutes=i), 70000) for i in range(3)]
    eng._feed_history("005930", pre + regular)
    snap = eng.indicators["005930"].last
    assert snap is not None and snap.vwap == Decimal(70000)  # 프리마켓 90,000 원이 섞이지 않았다


def book_quote(ts: datetime, price: int = 70000) -> Quote:
    from trader.domain import BookLevel, OrderBook

    book = OrderBook(
        received_at=ts,
        bids=(BookLevel(Decimal(price - 100), Decimal(50)),),
        asks=(BookLevel(Decimal(price + 100), Decimal(50)),),
    )
    return Quote("005930", ts, Decimal(price), Decimal(10), source="test", book=book)


async def test_book_snapshot_is_recorded_per_completed_bar() -> None:
    eng, _ = make_engine()
    store: Any = eng.store
    for i in range(3):
        await eng._on_quote(book_quote(DAY.replace(hour=9) + timedelta(minutes=i, seconds=3)))
    calls = store.record_book_snapshot.call_args_list
    # 봉 2개 완성 (09:00·09:01) — 각 봉을 완성한 체결의 호가
    assert [c.args[:3] for c in calls] == [
        ("005930", 60, DAY.replace(hour=9)),
        ("005930", 60, DAY.replace(hour=9, minute=1)),
    ]


async def test_book_snapshot_failure_does_not_stop_the_bar() -> None:
    eng, _ = make_engine()
    store: Any = eng.store
    store.record_book_snapshot.side_effect = RuntimeError("db down")
    for i in range(3):
        await eng._on_quote(book_quote(DAY.replace(hour=9) + timedelta(minutes=i, seconds=3)))
    assert len(eng.judged) == 2  # type: ignore[attr-defined]  # 판단 단계까지 갔다


async def test_buy_decision_records_book_cost() -> None:
    from trader.strategy.base import Decision

    eng, _ = make_engine()
    store: Any = eng.store
    t = DAY.replace(hour=9, minute=5, second=3)
    eng.clock.advance_to(t)  # type: ignore[attr-defined]
    eng.quotes["005930"] = book_quote(t)
    store.insert_decision.side_effect = RuntimeError("여기서 멈춘다")
    slot = eng.strategies[0]
    bar_ts = DAY.replace(hour=9, minute=4)
    await eng._run_strategy(
        slot,
        bar_ts,
        bar_ts + timedelta(minutes=1),
        "005930",
        Decimal(70000),
        Decision("BUY", "t", qty=Decimal(10)),
    )
    inputs = store.insert_decision.call_args.kwargs["inputs"]
    assert inputs["signal_qty"] == Decimal(10)
    b = inputs["book"]
    assert b["amount"] == Decimal(700_000) and b["half_spread_bp"] == Decimal("14.2857")
    assert b["full"] is True and b["level1"] is True and b["age_s"] == Decimal("0.000")

    # 매수가 아니면 호가 비용을 넣지 않는다
    await eng._run_strategy(
        slot, bar_ts, bar_ts + timedelta(minutes=1), "005930", Decimal(70000), Decision("HOLD", "t")
    )
    assert "book" not in store.insert_decision.call_args.kwargs["inputs"]
