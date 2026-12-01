"""주간 리밸런싱 전체 흐름 (실제 MySQL + 가상 체결) — 월요일 매수, 재시작해도 같은 주에 다시 사지 않는다."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine, text

from tests.conftest import make_settings
from tests.fakes import ListFeed
from trader import app as app_module
from trader.app import build_engine
from trader.clock import KST
from trader.domain import Bar, Quote
from trader.engine import EXIT_OK
from trader.market import day_start

pytestmark = pytest.mark.mysql

BTC, ETH = "KRW-BTC", "KRW-ETH"
MONDAY = date(2026, 11, 30)
MON_0900 = datetime(2026, 11, 30, 9, 0, tzinfo=KST)

# BTC: 28일 전보다 올랐다 → 보유. ETH: 내렸다 → 현금. 400일 (C3 는 385일 필요)
CLOSES = {
    BTC: [Decimal(100_000_000)] * 399 + [Decimal(110_000_000)],
    ETH: [Decimal(5_000_000)] * 399 + [Decimal(4_000_000)],
}
PRICES = {BTC: Decimal(110_000_000), ETH: Decimal(4_000_000)}


def settings(url: str) -> Any:
    return make_settings(
        database_url=url,
        feed="synthetic",
        pace="fast",
        symbols="KRW-BTC,KRW-ETH",
        strategies="c2_momentum,c1_trend,c3_vol",
        shadow_strategies="c1_trend,c3_vol",
        risk_max_order_value="6000000",
        risk_max_position_value="6000000",
        risk_max_symbol_weight="0.5",
        risk_max_total_weight="1",
        killswitch_poll_seconds="1",
        health_check_seconds="60",
        quote_flush_size=500,
    )


def quotes(start: datetime, minutes: int) -> list[Quote]:
    out = []
    for i in range(minutes * 6):
        t = start + timedelta(seconds=10 * i + 5)
        for sym, px in PRICES.items():
            out.append(Quote(sym, t, px, Decimal(10), bid=px, ask=px + 1000, source="test"))
    return out


async def daily(sym: str, need: int) -> list[Bar]:
    closes = CLOSES[sym]
    first = MONDAY - timedelta(days=len(closes))
    return [
        Bar(sym, 86400, day_start(first + timedelta(days=i)), c, c, c, c, Decimal(1))
        for i, c in enumerate(closes)
    ]


async def run(url: str, db: Engine, monkeypatch: pytest.MonkeyPatch, start: datetime) -> Any:
    qs = quotes(start, 12)
    monkeypatch.setattr(app_module, "build_feed", lambda s, clock: ListFeed(qs))
    eng = build_engine(settings(url), db=db)
    eng._daily = daily
    assert [w.strategy.id for w in eng.weekly] == ["c2_momentum", "c1_trend", "c3_vol"]
    assert await eng.run() == EXIT_OK
    assert eng.recovery is not None and eng.recovery.ok
    return eng


def rows(db: Engine, sql: str) -> list[Any]:
    with db.connect() as c:
        return list(c.execute(text(sql)).all())


async def test_monday_rebalance_then_restart_does_not_buy_again(
    mysql_url: str, db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    await run(mysql_url, db_engine, monkeypatch, MON_0900)

    orders = rows(db_engine, "SELECT symbol, side, status, strategy_id, client_order_id FROM orders")
    assert len(orders) == 1
    sym, side, status, strategy_id, coid = orders[0]
    assert (sym, side, status, strategy_id) == (BTC, "BUY", "FILLED", "c2_momentum")
    assert "-20261130T000000-B-" in coid  # 신호 시각 = 그 주 월요일 09:00 KST (UTC 00:00)

    bought = rows(db_engine, "SELECT SUM(qty * price) FROM fills WHERE side='BUY'")[0][0]
    assert Decimal(4_900_000) < bought <= Decimal(5_000_000)  # 칸 = 1,000만원 × 50%

    c2 = rows(
        db_engine,
        "SELECT symbol, action, risk_result, stop_loss FROM strategy_decisions "
        "WHERE strategy_id='c2_momentum' ORDER BY symbol",
    )
    assert [(r[0], r[1], r[2]) for r in c2] == [(BTC, "BUY", "APPROVED"), (ETH, "HOLD", None)]
    assert c2[0][3] is None  # 리밸런싱 매수에는 손절가가 없다 (규칙 청산 없음)
    shadow = rows(
        db_engine,
        "SELECT strategy_id, symbol, risk_result FROM strategy_decisions "
        "WHERE strategy_id IN ('c1_trend','c3_vol')",
    )
    assert len(shadow) == 4 and {r[2] for r in shadow} == {"SHADOW"}

    # 같은 주 재시작 — 이미 칸이 찼으므로 밴드 안(HOLD), 주문이 새로 생기지 않는다
    await run(mysql_url, db_engine, monkeypatch, MON_0900 + timedelta(hours=1))
    assert rows(db_engine, "SELECT COUNT(*) FROM orders")[0][0] == 1
    last = rows(
        db_engine,
        "SELECT action FROM strategy_decisions WHERE strategy_id='c2_momentum' AND symbol='KRW-BTC' "
        "ORDER BY id DESC LIMIT 1",
    )
    assert last[0][0] == "HOLD"
