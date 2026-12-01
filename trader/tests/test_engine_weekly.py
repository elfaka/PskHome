"""엔진 주간 리밸런싱 시점·재시도·데이터 확인 (MySQL 없이 — store·주문은 가짜).

실제 DB·가상 체결까지 거치는 흐름은 tests/test_weekly_mysql.py.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import count
from typing import Any
from unittest.mock import MagicMock

from trader.clock import KST, SimClock
from trader.domain import AccountBalance, Bar, Position, Quote
from trader.engine import Engine, EngineConfig, WeeklySlot
from trader.execution.gateway import OrderIntent
from trader.market import day_start
from trader.risk.manager import RiskLimits
from trader.strategy.weekly import Momentum28, Trend200

BTC, ETH = "KRW-BTC", "KRW-ETH"
MONDAY = date(2026, 11, 30)
MON_0900 = datetime(2026, 11, 30, 9, 0, tzinfo=KST)


def daily(closes_by_sym: dict[str, list[Decimal]], last: date = MONDAY - timedelta(days=1)) -> Any:
    calls: list[str] = []

    async def fetch(sym: str, need: int) -> list[Bar]:
        calls.append(sym)
        closes = closes_by_sym[sym]
        first = last - timedelta(days=len(closes) - 1)
        return [
            Bar(sym, 86400, day_start(first + timedelta(days=i)), c, c, c, c, Decimal(1))
            for i, c in enumerate(closes)
        ]

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


UP = [Decimal(100_000_000)] * 59 + [Decimal(110_000_000)]
DOWN = [Decimal(5_000_000)] * 59 + [Decimal(4_000_000)]


def make_engine(start: datetime, fetch: Any, *, outcome: str = "SENT", shadow: bool = True) -> Engine:
    store = MagicMock()
    ids = count(1)
    store.insert_decision.side_effect = lambda **kw: next(ids)
    store.load_balance.return_value = AccountBalance(Decimal(10_000_000))
    store.list_open_orders.return_value = []
    risk = MagicMock()
    risk.limits = RiskLimits(
        max_order_value=Decimal(6_000_000),
        max_position_value=Decimal(6_000_000),
        daily_loss_limit=Decimal(300_000),
        max_quote_age=timedelta(seconds=5),
        approval_ttl=timedelta(seconds=5),
        slippage_bps=Decimal(5),
        commission_rate_buy=Decimal("0.0005"),
    )
    weekly = [WeeklySlot(Momentum28(), False)]
    if shadow:
        weekly.append(WeeklySlot(Trend200(), True))
    eng = Engine(
        cfg=EngineConfig(
            symbols=[BTC, ETH],
            bar_interval_s=60,
            max_missing_bars=2,
            quote_flush_size=10_000,
            killswitch_poll_s=1,
            health_check_s=60,
        ),
        store=store,
        broker=MagicMock(),
        clock=SimClock(start),
        lock=None,
        strategies=[],
        risk=risk,
        account_id=1,
        weekly=weekly,
        daily=fetch,
    )
    sent: list[OrderIntent] = []

    async def submit(intent: OrderIntent, decision_id: int | None, action: str) -> str | None:
        sent.append(intent)
        return outcome

    async def noop(*a: Any, **k: Any) -> None:
        return None

    eng._submit = submit  # type: ignore[method-assign]
    eng._poll_killswitch = noop  # type: ignore[method-assign]
    eng._rule_exits = noop  # type: ignore[method-assign]
    eng._update_day_baseline = lambda: None  # type: ignore[method-assign]
    eng.sent = sent  # type: ignore[attr-defined]
    return eng


async def feed(eng: Engine, start: datetime, minutes: int) -> None:
    for i in range(minutes * 2):
        t = start + timedelta(seconds=30 * i + 1)
        await eng._on_quote(Quote(BTC, t, Decimal(110_000_000), Decimal(1), source="test"))
        await eng._on_quote(Quote(ETH, t, Decimal(4_000_000), Decimal(1), source="test"))


def decisions(eng: Engine) -> list[dict[str, Any]]:
    return [c.kwargs for c in eng.store.insert_decision.call_args_list]  # type: ignore[attr-defined]


async def test_monday_rebalance_buys_up_coin_once_with_week_signal_ts() -> None:
    fetch = daily({BTC: UP, ETH: DOWN})
    eng = make_engine(MON_0900, fetch)
    await feed(eng, MON_0900, 20)
    sent: list[OrderIntent] = eng.sent  # type: ignore[attr-defined]
    assert len(sent) == 1
    o = sent[0]
    assert o.symbol == BTC and o.side.value == "BUY" and o.rebalance and o.strategy_id == "c2_momentum"
    assert o.signal_ts == day_start(MONDAY)
    # 칸 = 1,000만원 × 50%, 매수 비용이 칸을 넘지 않는다
    assert o.qty * Decimal(110_000_000) * Decimal("1.0005") * Decimal("1.0005") <= Decimal(5_000_000)
    rows = decisions(eng)
    c2 = [r for r in rows if r["strategy_id"] == "c2_momentum"]
    assert {(r["symbol"], r["action"]) for r in c2} == {(BTC, "BUY"), (ETH, "HOLD")}
    assert all(r["bar_ts"] == day_start(MONDAY - timedelta(days=1)) for r in rows)
    assert all(r["inputs"]["late"] is False for r in c2)
    shadow = [r for r in rows if r["strategy_id"] == "c1_trend"]
    assert len(shadow) == 2  # 일봉이 60개뿐이라 C1(200일)은 판단할 수 없다 → WAIT 기록
    assert all(r["action"] == "WAIT" for r in shadow)
    # 일봉은 종목마다 한 번만 받는다
    assert sorted(fetch.calls) == [BTC, ETH]


async def test_sunday_close_is_not_used_before_monday_0900_kst() -> None:
    # 월요일 08:50 ~ 08:59 는 아직 일요일 거래일 — 지난주(11-23 주) 판단을 그 주 판단일(11-22) 종가로 한다.
    # 이번 주 일요일(11-29) 봉의 급등으로 미리 사지 않고, 09:00 이 지나야 이번 주 판단으로 산다
    start = datetime(2026, 11, 30, 8, 50, tzinfo=KST)
    eng = make_engine(start, daily({BTC: UP, ETH: DOWN}), shadow=False)
    await feed(eng, start, 9)
    assert eng.sent == []  # type: ignore[attr-defined]
    rows = decisions(eng)
    assert {(r["symbol"], r["action"], r["inputs"]["decision_day"]) for r in rows} == {
        (BTC, "HOLD", "2026-11-22"),
        (ETH, "HOLD", "2026-11-22"),
    }
    await feed(eng, MON_0900, 3)
    assert [(o.symbol, o.side.value) for o in eng.sent] == [(BTC, "BUY")]  # type: ignore[attr-defined]


async def test_catch_up_later_in_week_is_marked_late() -> None:
    wed = datetime(2026, 12, 2, 15, 0, tzinfo=KST)
    eng = make_engine(wed, daily({BTC: UP, ETH: DOWN}))
    await feed(eng, wed, 3)
    assert len(eng.sent) == 1  # type: ignore[attr-defined]
    c2 = [r for r in decisions(eng) if r["strategy_id"] == "c2_momentum"]
    assert all(r["inputs"]["late"] is True and r["inputs"]["week"] == "2026-11-30" for r in c2)
    assert eng.sent[0].signal_ts == day_start(MONDAY)  # type: ignore[attr-defined]


async def test_risk_rejection_retries_after_five_minutes_with_same_signal() -> None:
    eng = make_engine(MON_0900, daily({BTC: UP, ETH: DOWN}), outcome="REJECTED", shadow=False)
    await feed(eng, MON_0900, 12)
    sent: list[OrderIntent] = eng.sent  # type: ignore[attr-defined]
    # 09:01 첫 시도, 이후 5분 간격 (09:06, 09:11)
    assert len(sent) == 3
    assert len({(o.signal_ts, o.side, o.symbol) for o in sent}) == 1


async def test_strategy_off_blocks_buy_but_sell_goes() -> None:
    eng = make_engine(MON_0900, daily({BTC: UP, ETH: DOWN}), shadow=False)
    eng.controls = MagicMock()
    eng.controls.enabled.return_value = False
    eng.store.load_balance.return_value = AccountBalance(  # type: ignore[attr-defined]
        Decimal(5_000_000),
        {ETH: Position(ETH, Decimal(1), Decimal(4_000_000))},
    )
    await feed(eng, MON_0900, 3)
    sent: list[OrderIntent] = eng.sent  # type: ignore[attr-defined]
    assert [(o.symbol, o.side.value, o.qty) for o in sent] == [(ETH, "SELL", Decimal(1))]


async def test_gap_in_daily_bars_blocks_decision() -> None:
    fetch = daily({BTC: UP, ETH: DOWN})

    async def gappy(sym: str, need: int) -> list[Bar]:
        bars: list[Bar] = await fetch(sym, need)
        if sym == BTC:
            del bars[45]  # 최근 29일 안에서 하루 빠짐 → 이어지지 않는다
        return bars

    eng = make_engine(MON_0900, gappy, shadow=False)
    await feed(eng, MON_0900, 3)
    assert eng.sent == []  # type: ignore[attr-defined]
    assert [r["symbol"] for r in decisions(eng)] == [ETH]
    gaps = [c for c in eng.store.record_risk_event.call_args_list if c.args[0] == "DATA_GAP"]  # type: ignore[attr-defined]
    assert len(gaps) == 1 and gaps[0].kwargs["symbol"] == BTC
