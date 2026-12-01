from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from tests.fakes import T0, ListFeed, quote
from trader.broker.base import BrokerError, OrderNotFound
from trader.broker.paper import FeeSchedule, PaperBroker
from trader.clock import SimClock
from trader.domain import (
    AccountBalance,
    ExecKind,
    ExecutionEvent,
    OrderRequest,
    OrderStatus,
    OrderType,
    Position,
    Quote,
    Side,
)
from trader.risk.approval import ApprovalError, RiskApproval, _issue

FEES = FeeSchedule(
    commission_rate_buy=Decimal("0.0001"),
    commission_rate_sell=Decimal("0.0001"),
    sell_tax_rate=Decimal("0.002"),
    rounding="down",
)
BTC = "KRW-BTC"
P = 100_000_000  # 1 BTC = 1억 원 (호가 단위 1,000원)


def make_broker(
    quotes: list[Quote],
    *,
    cash: str = "10000000",
    slip: str = "0",
    part: str = "1",
    positions: dict[str, Position] | None = None,
) -> tuple[PaperBroker, SimClock]:
    clock = SimClock(T0)
    b = PaperBroker(
        feed=ListFeed(quotes),
        clock=clock,
        fees=FEES,
        slippage_bps=Decimal(slip),
        participation_rate=Decimal(part),
    )
    b.restore(AccountBalance(Decimal(cash), positions or {}), [])
    return b, clock


def req(coid: str, side: Side = Side.BUY, qty: str = "0.01", limit: int | None = None) -> OrderRequest:
    return OrderRequest(
        client_order_id=coid,
        symbol=BTC,
        side=side,
        order_type=OrderType.LIMIT if limit else OrderType.MARKET,
        qty=Decimal(qty),
        limit_price=Decimal(limit) if limit else None,
    )


def ok(r: OrderRequest, clock: SimClock) -> RiskApproval:
    return _issue(r, clock.now(), timedelta(seconds=5))


async def drain(b: PaperBroker, symbols: list[str] | None = None) -> list[ExecutionEvent]:
    """시세를 끝까지 흘리고 그동안 나온 실행 이벤트를 모은다."""
    async for _ in b.subscribe_quotes(symbols or [BTC]):
        pass
    return [ev async for ev in b.subscribe_executions()]


async def prime(b: PaperBroker, clock: SimClock, q: Quote) -> None:
    """주문 전에 마지막 시세를 하나 넣어 둔다."""
    b._last[q.symbol] = q
    clock.advance_to(q.ts)


# ── 승인 ─────────────────────────────────────────────────────────────────


async def test_order_without_approval_is_refused() -> None:
    b, clock = make_broker([])
    await prime(b, clock, quote(P))
    r = req("a")
    with pytest.raises(ApprovalError):
        await b.place_order(r, None)  # type: ignore[arg-type]
    with pytest.raises(ApprovalError):
        RiskApproval("x", "a", clock.now(), timedelta(seconds=5), b"forged-key-00000")
    # 다른 주문의 승인으로는 안 된다
    with pytest.raises(ApprovalError):
        await b.place_order(r, ok(req("a", qty="0.011"), clock))
    # 만료된 승인
    stale = ok(r, clock)
    clock.advance(timedelta(seconds=6))
    with pytest.raises(ApprovalError):
        await b.place_order(r, stale)


async def test_duplicate_client_order_id_refused() -> None:
    b, clock = make_broker([])
    await prime(b, clock, quote(P))
    r = req("a")
    await b.place_order(r, ok(r, clock))
    with pytest.raises(BrokerError):
        await b.place_order(r, ok(r, clock))


# ── 체결 ─────────────────────────────────────────────────────────────────


async def test_market_buy_fills_on_next_quote_with_slippage_and_fees() -> None:
    b, clock = make_broker([quote(P, sec=1, ask=100_100_000)], slip="10")  # 10bp
    await prime(b, clock, quote(99_000_000))
    r = req("a", qty="0.01")
    st = await b.place_order(r, ok(r, clock))
    assert st.status is OrderStatus.NEW
    evs = await drain(b)
    assert [e.kind for e in evs] == [ExecKind.ACCEPTED, ExecKind.FILL]
    f = evs[1].fill
    assert f is not None
    # 매도호가 100,100,000 × 1.001 = 100,200,100 → 호가 단위(1,000원) 불리하게 올림 100,201,000
    assert f.price == Decimal(100_201_000)
    assert f.commission == Decimal("100.201")  # 1,002,010 × 0.0001 → 원 미만 4자리 절사
    assert f.tax == 0
    assert f.slippage == Decimal(1010)  # (100,201,000 - 100,100,000) × 0.01
    bal = await b.get_balance()
    assert bal.cash == Decimal(10_000_000) - Decimal(1_002_010) - Decimal("100.201")
    assert bal.positions[BTC].qty == Decimal("0.01")


async def test_market_sell_charges_fees_and_configured_tax() -> None:
    b, clock = make_broker(
        [quote(101_000_000, sec=1, bid=100_900_000)],
        slip="0",
        positions={BTC: Position(BTC, Decimal("0.01"), Decimal(P))},
    )
    await prime(b, clock, quote(101_000_000))
    r = req("s", Side.SELL, qty="0.01")
    await b.place_order(r, ok(r, clock))
    evs = await drain(b)
    f = evs[-1].fill
    assert f is not None and f.price == Decimal(100_900_000)
    assert f.commission == Decimal("100.9")  # 1,009,000 × 0.0001
    assert f.tax == Decimal(2018)  # 1,009,000 × 0.002 (계산 확인용 세율 — 코인은 설정값 0)
    bal = await b.get_balance()
    assert BTC not in bal.positions
    assert bal.cash == Decimal(10_000_000) + Decimal(1_009_000) - Decimal("100.9") - 2018


async def test_partial_fills_by_participation_with_fractional_volume() -> None:
    quotes = [quote(P, sec=i, volume="0.008") for i in range(1, 4)]  # 틱당 0.008 × 0.5 = 0.004 BTC
    b, clock = make_broker(quotes, part="0.5")
    await prime(b, clock, quote(P))
    r = req("a", qty="0.01")
    await b.place_order(r, ok(r, clock))
    evs = await drain(b)
    fills = [e for e in evs if e.kind is ExecKind.FILL]
    assert [f.fill.qty for f in fills if f.fill] == [Decimal("0.004"), Decimal("0.004"), Decimal("0.002")]
    assert [f.order.status for f in fills] == [
        OrderStatus.PARTIALLY_FILLED,
        OrderStatus.PARTIALLY_FILLED,
        OrderStatus.FILLED,
    ]
    assert len({f.fill.exec_id for f in fills if f.fill}) == 3


async def test_tiny_tick_volume_still_fills_in_8_decimals() -> None:
    """정수 주식 시절에는 0.0012 같은 체결량이 0 으로 버려져 영영 체결되지 않았다."""
    b, clock = make_broker([quote(P, sec=1, volume="0.0012")], part="0.5")
    await prime(b, clock, quote(P))
    r = req("a", qty="0.001")
    await b.place_order(r, ok(r, clock))
    evs = await drain(b)
    fills = [e.fill for e in evs if e.fill]
    assert [f.qty for f in fills] == [Decimal("0.0006")]


async def test_limit_buy_waits_until_price_reaches_limit() -> None:
    quotes = [quote(100_500_000, sec=1), quote(100_200_000, sec=2), quote(99_900_000, sec=3)]
    b, clock = make_broker(quotes, slip="50")
    await prime(b, clock, quote(100_500_000))
    r = req("a", qty="0.001", limit=P)
    await b.place_order(r, ok(r, clock))
    evs = await drain(b)
    fills = [e.fill for e in evs if e.fill]
    assert len(fills) == 1
    assert fills[0].ts == T0 + timedelta(seconds=3)
    # 99,900,000 × 1.005 = 100,399,500 이지만 지정가를 넘지 않는다
    assert fills[0].price == Decimal(P)


async def test_cancel_open_order() -> None:
    b, clock = make_broker([quote(100_500_000, sec=1)])
    await prime(b, clock, quote(100_500_000))
    r = req("a", qty="0.001", limit=60_000_000)
    await b.place_order(r, ok(r, clock))
    st = await b.cancel_order("a")
    assert st.status is OrderStatus.CANCELED
    assert await b.list_open_orders() == []
    evs = await drain(b)
    assert [e.kind for e in evs] == [ExecKind.ACCEPTED, ExecKind.CANCELED]
    with pytest.raises(OrderNotFound):
        await b.cancel_order("nope")


async def test_rejects_insufficient_cash_position_and_bad_qty() -> None:
    b, clock = make_broker([], cash="100000")
    await prime(b, clock, quote(P))
    r = req("a", qty="0.002")  # 200,000원
    st = await b.place_order(r, ok(r, clock))
    assert st.status is OrderStatus.REJECTED and st.reject_reason == "주문 가능 현금 부족"
    s = req("s", Side.SELL, qty="0.001")
    st = await b.place_order(s, ok(s, clock))
    assert st.status is OrderStatus.REJECTED and st.reject_reason == "매도 가능 수량 부족"
    nine = OrderRequest("f", BTC, Side.BUY, OrderType.MARKET, Decimal("0.000000001"))
    st = await b.place_order(nine, ok(nine, clock))
    assert st.status is OrderStatus.REJECTED


async def test_buy_fills_only_affordable_qty_and_cancels_rest() -> None:
    # 접수 시점엔 충분했지만 체결 시점 가격이 뛰었다
    b, clock = make_broker([quote(P, sec=1)], cash="300000")
    await prime(b, clock, quote(70_000_000))
    r = req("a", qty="0.004")
    await b.place_order(r, ok(r, clock))
    evs = await drain(b)
    fill_ev = next(e for e in evs if e.fill)
    # 300,000 / (1억 × 1.0001) = 0.0029997… → 소수 8자리 내림
    assert fill_ev.fill is not None and fill_ev.fill.qty == Decimal("0.0029997")
    assert evs[-1].kind is ExecKind.CANCELED
    assert (await b.get_balance()).cash >= 0


async def test_day_order_expires_at_the_next_0900_kst() -> None:
    """거래일은 KST 09:00 에 바뀐다 — 08:30 에 낸 DAY 주문은 같은 날 09:30 시세에서 만료된다."""
    before = T0 - timedelta(hours=1)  # KST 08:30 (전날 거래일)
    b, clock = make_broker([quote(P, sec=0)])  # T0 = KST 09:30
    clock._now = before  # 주문 시각을 경계 앞으로
    await prime(b, clock, quote(P, base=before))
    r = req("a", qty="0.001", limit=60_000_000)
    await b.place_order(r, ok(r, clock))
    evs = await drain(b)
    assert evs[-1].kind is ExecKind.CANCELED
    assert evs[-1].order.reject_reason == "DAY 주문 만료"


async def test_day_order_survives_midnight_within_the_trading_day() -> None:
    late = T0 + timedelta(hours=15)  # 다음 날 KST 00:30 — 아직 같은 거래일
    b, clock = make_broker([quote(P, sec=0, base=late)])
    await prime(b, clock, quote(P))
    r = req("a", qty="0.001", limit=60_000_000)
    await b.place_order(r, ok(r, clock))
    evs = await drain(b)
    assert [e.kind for e in evs] == [ExecKind.ACCEPTED]


async def test_quotes_for_other_symbols_ignored() -> None:
    b, _ = make_broker([quote(1, symbol="KRW-ETH"), quote(P, sec=1)])
    seen = [q.symbol async for q in b.subscribe_quotes([BTC])]
    assert seen == [BTC]


async def test_restore_skips_pending_new() -> None:
    from trader.domain import OrderState

    clock = SimClock(T0)
    b = PaperBroker(
        feed=ListFeed([]), clock=clock, fees=FEES, slippage_bps=Decimal(0), participation_rate=Decimal(1)
    )
    pending = OrderState(
        "p", BTC, Side.BUY, OrderType.MARKET, Decimal("0.001"), None, OrderStatus.PENDING_NEW
    )
    acked = OrderState("n", BTC, Side.BUY, OrderType.LIMIT, Decimal("0.001"), Decimal(1), OrderStatus.NEW)
    b.restore(AccountBalance(Decimal(1000)), [pending, acked])
    assert [o.client_order_id for o in await b.list_open_orders()] == ["n"]
    with pytest.raises(OrderNotFound):
        await b.get_order("p")
