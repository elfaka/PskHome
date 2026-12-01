from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tests.fakes import T0, quote
from trader.domain import AccountBalance, OrderRequest, OrderState, OrderStatus, OrderType, Position, Side
from trader.risk.approval import verify
from trader.risk.health import TradingHealth
from trader.risk.manager import RiskContext, RiskLimits, RiskManager

BTC = "KRW-BTC"
PRICE = 100_000_000  # 1 BTC = 1억 원 (호가 단위 1,000원)

LIMITS = RiskLimits(
    max_order_value=Decimal(1_000_000),
    max_position_value=Decimal(1_500_000),
    daily_loss_limit=Decimal(100_000),
    max_quote_age=timedelta(seconds=5),
    approval_ttl=timedelta(seconds=5),
    slippage_bps=Decimal(0),
    commission_rate_buy=Decimal("0.0001"),
)
RM = RiskManager(LIMITS)


def ctx(**kw: object) -> RiskContext:
    base: dict[str, object] = {
        "now": T0,
        "halted": False,
        "health": TradingHealth(),
        "balance": AccountBalance(Decimal(10_000_000)),
        "open_orders": [],
        "quotes": {BTC: quote(PRICE)},
        "day_start_equity": Decimal(10_000_000),
        "atr": {BTC: Decimal(1_000_000)},
    }
    base.update(kw)
    return RiskContext(**base)  # type: ignore[arg-type]


def buy(qty: str = "0.01", coid: str = "c1") -> OrderRequest:
    return OrderRequest(coid, BTC, Side.BUY, OrderType.MARKET, Decimal(qty))


def sell(qty: str = "0.01") -> OrderRequest:
    return OrderRequest("s1", BTC, Side.SELL, OrderType.MARKET, Decimal(qty))


def held(qty: str, avg: int = PRICE, cash: int = 0) -> AccountBalance:
    return AccountBalance(Decimal(cash), {BTC: Position(BTC, Decimal(qty), Decimal(avg))})


def test_approves_normal_order_and_approval_is_bound_to_request() -> None:
    d = RM.evaluate(buy(), ctx())
    assert d.approved and d.approval is not None
    verify(buy(), d.approval, T0)
    with pytest.raises(Exception, match="내용이 다르다"):
        verify(buy("0.011"), d.approval, T0)


@pytest.mark.parametrize(
    "kw, code",
    [
        ({"halted": True}, "HALTED"),
        ({"health": TradingHealth(engine_error="feed failed")}, "ENGINE_ERROR"),
        ({"health": TradingHealth(db_ok=False)}, "DB_UNHEALTHY"),
        ({"health": TradingHealth(data_issues={BTC: "gap"})}, "DATA_UNHEALTHY"),
        ({"quotes": {}}, "NO_QUOTE"),
        ({"now": T0 + timedelta(seconds=6)}, "STALE_QUOTE"),
        ({"now": T0 - timedelta(seconds=6)}, "STALE_QUOTE"),
        ({"day_start_equity": None}, "NO_DAY_BASELINE"),
    ],
)
def test_blocking_conditions(kw: dict[str, object], code: str) -> None:
    d = RM.evaluate(buy(), ctx(**kw))
    assert not d.approved and d.code == code and d.approval is None


@pytest.mark.parametrize(
    "when",
    [
        datetime(2026, 11, 28, 15, 0, tzinfo=UTC),  # 일요일 KST 00:00
        datetime(2026, 11, 29, 3, 0, tzinfo=UTC),  # 일요일 KST 12:00
        datetime(2026, 11, 26, 17, 30, tzinfo=UTC),  # 금요일 새벽 KST 02:30
    ],
)
def test_open_around_the_clock(when: datetime) -> None:
    """24시간 시장 — 밤·주말에도 장 시간으로 막지 않는다."""
    d = RM.evaluate(buy(), ctx(now=when, quotes={BTC: quote(PRICE, base=when)}))
    assert d.approved, d.code


def test_quantity_must_be_positive_with_at_most_8_decimals() -> None:
    assert RM.evaluate(buy("0.00012345"), ctx()).code != "INVALID_QTY"
    assert RM.evaluate(buy("0.000000001"), ctx()).code == "INVALID_QTY"


def test_min_order_value_for_buys_and_sells() -> None:
    assert RM.evaluate(buy("0.00004"), ctx()).code == "BELOW_MIN_ORDER"  # 4,000원
    assert RM.evaluate(buy("0.00005"), ctx()).approved  # 5,000원 = 최소
    c = ctx(balance=held("0.001", cash=10_000_000))
    assert RM.evaluate(sell("0.00004"), c).code == "BELOW_MIN_ORDER"  # 먼지는 팔 수 없다
    assert RM.evaluate(sell("0.00005"), c).approved


def test_max_order_value() -> None:
    assert RM.evaluate(buy("0.01"), ctx()).approved  # 1,000,000 = 한도
    assert RM.evaluate(buy("0.0101"), ctx()).code == "MAX_ORDER_VALUE"


def test_max_order_value_uses_slippage_and_ask() -> None:
    rm = RiskManager(replace(LIMITS, slippage_bps=Decimal(100)))
    q = {BTC: quote(PRICE, ask=PRICE)}
    assert rm.evaluate(buy("0.01"), ctx(quotes=q)).code == "MAX_ORDER_VALUE"  # 0.01 × 1.01억


def test_position_limit_counts_holdings_and_open_buys() -> None:
    bal = held("0.008", cash=10_000_000)
    assert RM.evaluate(buy("0.007"), ctx(balance=bal)).approved  # (0.008+0.007) × 1억 = 1.5M
    assert RM.evaluate(buy("0.0071"), ctx(balance=bal)).code == "MAX_POSITION_VALUE"
    pending = OrderState("o", BTC, Side.BUY, OrderType.MARKET, Decimal("0.001"), None, OrderStatus.NEW)
    assert RM.evaluate(buy("0.007"), ctx(balance=bal, open_orders=[pending])).code == "MAX_POSITION_VALUE"


def test_cash_check_reserves_open_buys() -> None:
    bal = AccountBalance(Decimal(1_000_000))
    start = Decimal(1_000_000)
    assert RM.evaluate(buy("0.0099"), ctx(balance=bal, day_start_equity=start)).approved
    pending = OrderState(
        "o", "KRW-ETH", Side.BUY, OrderType.LIMIT, Decimal("0.1"), Decimal(5_000_000), OrderStatus.NEW
    )
    assert (
        RM.evaluate(buy("0.0099"), ctx(balance=bal, open_orders=[pending], day_start_equity=start)).code
        == "INSUFFICIENT_CASH"
    )


def test_no_short_selling() -> None:
    ctx_ = ctx(balance=held("0.01"), day_start_equity=Decimal(1_000_000))
    assert RM.evaluate(sell("0.01"), ctx_).approved
    assert RM.evaluate(sell("0.011"), ctx_).code == "INSUFFICIENT_POSITION"
    pending = OrderState("o", BTC, Side.SELL, OrderType.MARKET, Decimal("0.005"), None, OrderStatus.NEW)
    assert RM.evaluate(sell("0.006"), replace(ctx_, open_orders=[pending])).code == "INSUFFICIENT_POSITION"


def test_daily_loss_limit_includes_unrealized() -> None:
    bal = held("0.01", cash=9_000_000)
    # 평가 = 9,000,000 + 0.01 × 9,000만 = 9,900,000 → 손실 100,000 = 한도
    q = {BTC: quote(90_000_000)}
    assert RM.evaluate(buy("0.0001"), ctx(balance=bal, quotes=q)).code == "DAILY_LOSS_LIMIT"
    q = {BTC: quote(90_001_000)}
    assert RM.evaluate(buy("0.0001"), ctx(balance=bal, quotes=q)).approved


def test_reducing_sell_passes_loss_limit_and_order_size() -> None:
    """보유분을 줄이는 매도는 손실 한도·1회 금액으로 막지 않는다 (청산을 막으면 더 위험하다)."""
    bal = held("0.05", avg=200_000_000)
    d = RM.evaluate(
        sell("0.05"), ctx(balance=bal, day_start_equity=Decimal(100_000_000))
    )  # 손실 큼, 500만 원어치
    assert d.approved and d.reason == "reducing"
    # 데이터 이상이어도 청산은 된다. 단 킬스위치·DB 오류·오래된 시세는 막는다
    assert RM.evaluate(
        sell("0.001"), ctx(balance=bal, health=TradingHealth(data_issues={BTC: "gap"}))
    ).approved
    assert RM.evaluate(sell("0.001"), ctx(balance=bal, halted=True)).code == "HALTED"
    assert (
        RM.evaluate(sell("0.001"), ctx(balance=bal, health=TradingHealth(db_ok=False))).code == "DB_UNHEALTHY"
    )
    assert RM.evaluate(sell("0.001"), ctx(balance=bal, now=T0 + timedelta(seconds=9))).code == "STALE_QUOTE"


def test_atr_levels_and_risk_reward() -> None:
    d = RM.evaluate(buy(), ctx())
    assert d.approved
    assert d.levels["entry_price"] == Decimal(PRICE)
    assert d.levels["stop_loss"] == Decimal(98_500_000)  # 1억 - 1.5 × 100만
    assert d.levels["take_profit"] == Decimal(103_000_000)  # 1억 + 3 × 100만
    assert Decimal("1.9") < d.levels["risk_reward"] < Decimal(2)
    # 비용이 크면 손익비가 기준 아래로 → 거부하되 계산값은 남긴다
    costly = RiskManager(
        replace(LIMITS, commission_rate_sell=Decimal("0.003"), sell_tax_rate=Decimal("0.002"))
    )
    d = costly.evaluate(buy(), ctx(atr={BTC: Decimal(300_000)}))
    assert d.code == "LOW_RISK_REWARD" and "stop_loss" in d.levels
    assert RM.evaluate(buy(), ctx(atr={})).code == "NO_STOP"
    assert RiskManager(replace(LIMITS, require_atr_stop=False)).evaluate(buy(), ctx(atr={})).approved


def test_wide_spread_blocks_buys() -> None:
    wide = {BTC: quote(PRICE, bid=99_000_000, ask=101_000_000)}  # 200bp
    assert RM.evaluate(buy(), ctx(quotes=wide)).code == "WIDE_SPREAD"


def test_stop_and_take_are_rounded_conservatively_to_upbit_ticks() -> None:
    d = RM.evaluate(buy(), ctx(atr={BTC: Decimal("333333.33")}))
    # 1억 - 1.5 × 333,333.33 = 99,500,000.005 → 1,000원 단위 올림 99,501,000
    # 1억 + 3 × 333,333.33 = 100,999,999.99 → 내림 100,999,000
    assert d.levels["stop_loss"] == Decimal(99_501_000)
    assert d.levels["take_profit"] == Decimal(100_999_000)


# ── 목표 비중 리밸런싱 경로 (안전 규칙 15번 변경, 2026-12-01 승인) ──────────────────

ETH = "KRW-ETH"
WEIGHTED = replace(
    LIMITS,
    max_order_value=Decimal(6_000_000),
    max_position_value=Decimal(6_000_000),
    max_symbol_weight=Decimal("0.5"),
    max_total_weight=Decimal(1),
)
RW = RiskManager(WEIGHTED)


def rebuy(qty: str = "0.049", sym: str = BTC) -> OrderRequest:
    return OrderRequest("r1", sym, Side.BUY, OrderType.MARKET, Decimal(qty), rebalance=True)


def test_rebalance_buy_needs_no_atr_and_has_no_stop() -> None:
    d = RW.evaluate(rebuy(), ctx(atr={}))
    assert d.approved and d.code == "APPROVED"
    assert "stop_loss" not in d.levels and "take_profit" not in d.levels
    # 같은 주문을 일반 경로로 내면 ATR 이 없어 막힌다 (일반 경로는 그대로)
    plain = OrderRequest("r1", BTC, Side.BUY, OrderType.MARKET, Decimal("0.049"))
    assert RW.evaluate(plain, ctx(atr={})).code == "NO_STOP"


def test_rebalance_flag_is_part_of_the_approval() -> None:
    d = RW.evaluate(rebuy(), ctx(atr={}))
    assert d.approval is not None
    plain = OrderRequest("r1", BTC, Side.BUY, OrderType.MARKET, Decimal("0.049"))
    with pytest.raises(Exception, match="내용이 다르다"):
        verify(plain, d.approval, T0)


def test_rebalance_symbol_weight_limit() -> None:
    d = RW.evaluate(rebuy("0.051"), ctx(atr={}))  # 510만원 / 1,000만원 > 0.5
    assert not d.approved and d.code == "MAX_SYMBOL_WEIGHT"


def test_rebalance_total_weight_limit_counts_other_holdings_and_open_buys() -> None:
    bal = AccountBalance(Decimal(5_000_000), {ETH: Position(ETH, Decimal(1), Decimal(5_000_000))})
    quotes = {BTC: quote(PRICE), ETH: quote(5_000_000, symbol=ETH)}
    tight = RiskManager(replace(WEIGHTED, max_total_weight=Decimal("0.9")))
    d = tight.evaluate(rebuy("0.045"), ctx(atr={}, balance=bal, quotes=quotes))
    assert not d.approved and d.code == "MAX_TOTAL_WEIGHT"  # 500 + 450 = 950만원 / 1,000만원
    assert RW.evaluate(rebuy("0.045"), ctx(atr={}, balance=bal, quotes=quotes)).approved


def test_rebalance_without_weight_limits_is_refused() -> None:
    d = RM.evaluate(rebuy("0.009"), ctx(atr={}))
    assert not d.approved and d.code == "NO_WEIGHT_LIMIT"


@pytest.mark.parametrize(
    "kw, code",
    [
        ({"halted": True}, "HALTED"),
        ({"health": TradingHealth(db_ok=False)}, "DB_UNHEALTHY"),
        ({"health": TradingHealth(data_issues={BTC: "gap"})}, "DATA_UNHEALTHY"),
        ({"now": T0 + timedelta(seconds=6)}, "STALE_QUOTE"),
        ({"day_start_equity": Decimal(10_200_000)}, "DAILY_LOSS_LIMIT"),
        ({"day_start_equity": None}, "NO_DAY_BASELINE"),
    ],
)
def test_rebalance_keeps_other_buy_checks(kw: dict[str, object], code: str) -> None:
    d = RW.evaluate(rebuy(), ctx(**{"atr": {}, **kw}))
    assert not d.approved and d.code == code


def test_rebalance_needs_cash() -> None:
    bal = AccountBalance(Decimal(1_000_000), {ETH: Position(ETH, Decimal(1), Decimal(9_000_000))})
    quotes = {BTC: quote(PRICE), ETH: quote(9_000_000, symbol=ETH)}
    d = RW.evaluate(rebuy("0.011"), ctx(atr={}, balance=bal, quotes=quotes))
    assert not d.approved and d.code == "INSUFFICIENT_CASH"


def test_rebalance_max_order_value_still_applies() -> None:
    d = RM.evaluate(rebuy(), ctx(atr={}))  # 기본 한도 100만원 < 490만원 (비중 한도보다 먼저 걸린다)
    assert not d.approved and d.code == "MAX_ORDER_VALUE"
