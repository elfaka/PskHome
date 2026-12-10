from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

from tests.fakes import T0
from trader.domain import Bar
from trader.indicators import IndicatorSnapshot
from trader.marketdata.context import FlowPoint, MarketContext, SymbolContext
from trader.performance import evaluate, evaluate_rule, horizons_for, rule_due, rule_levels
from trader.strategy.base import MarketView, PortfolioView
from trader.strategy.intraday_score import IntradayScore

FLAT = PortfolioView(Decimal(0), Decimal(0), Decimal(0))


def bar(i: int, close: int, high: int | None = None, low: int | None = None) -> Bar:
    c = Decimal(close)
    return Bar(
        "005930",
        60,
        T0 + timedelta(minutes=i),
        c,
        Decimal(high or close),
        Decimal(low or close),
        c,
        Decimal(10),
    )


# ── 성과 ─────────────────────────────────────────────────────────────────


def test_horizons_include_session_close_only_before_it() -> None:
    hs = dict(horizons_for(T0, time(15, 30)))  # T0 = KST 09:30
    assert hs["5m"] == T0 + timedelta(minutes=5)
    assert hs["close"] == datetime(2026, 11, 26, 6, 30, tzinfo=UTC)
    late = datetime(2026, 11, 26, 6, 40, tzinfo=UTC)  # KST 15:40
    assert "close" not in dict(horizons_for(late, time(15, 30)))


def test_evaluate_buy_and_sell_directions() -> None:
    bars = [bar(0, 101, high=105, low=99), bar(1, 102, high=103, low=97)]
    buy = evaluate(Decimal(100), 1, bars)
    assert buy["status"] == "DONE"
    assert buy["return_pct"] == Decimal("0.02")
    assert buy["mfe_pct"] == Decimal("0.05") and buy["mae_pct"] == Decimal("-0.03")
    sell = evaluate(Decimal(100), -1, bars)
    assert sell["return_pct"] == Decimal("-0.02")  # 판 뒤에 올랐다 → 손해
    assert sell["mfe_pct"] == Decimal("0.03") and sell["mae_pct"] == Decimal("-0.05")
    assert evaluate(Decimal(100), 1, [])["status"] == "NO_DATA"


def ohlc(i: int, o: int, h: int, lo: int, c: int) -> Bar:
    return Bar(
        "005930", 60, T0 + timedelta(minutes=i), Decimal(o), Decimal(h), Decimal(lo), Decimal(c), Decimal(10)
    )


ZERO_COST = (Decimal(0), Decimal(0), Decimal(0))


def test_rule_levels_match_risk_manager_rounding() -> None:
    # 손절은 올림, 목표는 내림 (위험 관리와 같다)
    assert rule_levels(Decimal(10000), Decimal("33.3"), Decimal("1.5"), Decimal(3)) == (
        Decimal(9951),
        Decimal(10099),
    )
    assert rule_levels(Decimal(10000), Decimal(0), Decimal("1.5"), Decimal(3)) is None


def test_rule_due_is_eod_exit_or_session_close() -> None:
    assert rule_due(T0, time(15, 15), time(15, 30)) == datetime(2026, 11, 26, 6, 15, tzinfo=UTC)
    assert rule_due(T0, None, time(15, 30)) == datetime(2026, 11, 26, 6, 30, tzinfo=UTC)
    assert rule_due(datetime(2026, 11, 26, 6, 20, tzinfo=UTC), time(15, 15), time(15, 30)) is None


def test_rule_take_stop_and_timeout() -> None:
    stop, take = Decimal(98), Decimal(103)
    # 목표 도달: 다음 봉 시가 100 에 사서 103 에 판다
    r = evaluate_rule(stop, take, *ZERO_COST, [ohlc(0, 100, 101, 99, 100), ohlc(1, 100, 104, 100, 103)])
    assert r["return_pct"] == Decimal("0.03") and r["close_price"] == Decimal(103)
    # 한 봉에서 둘 다 닿으면 손절 (보수적)
    r = evaluate_rule(stop, take, *ZERO_COST, [ohlc(0, 100, 104, 97, 100)])
    assert r["return_pct"] == Decimal("-0.02")
    # 시가가 이미 손절가 아래면 그 시가
    r = evaluate_rule(stop, take, *ZERO_COST, [ohlc(0, 100, 101, 99, 100), ohlc(1, 95, 96, 94, 95)])
    assert r["return_pct"] == Decimal("-0.05")
    # 둘 다 닿지 않으면 만기 직전 봉 종가
    r = evaluate_rule(stop, take, *ZERO_COST, [ohlc(0, 100, 101, 99, 100), ohlc(1, 100, 102, 99, 101)])
    assert (
        r["return_pct"] == Decimal("0.01")
        and r["mfe_pct"] == Decimal("0.02")
        and r["mae_pct"] == Decimal("-0.01")
    )
    assert evaluate_rule(stop, take, *ZERO_COST, [])["status"] == "NO_DATA"


def test_rule_return_is_net_of_costs() -> None:
    # 수수료 0.015%·세금 0.2%·슬리피지 0.1%: 그대로 팔아도(100 → 100) 약 −0.43%
    r = evaluate_rule(
        Decimal(90),
        Decimal(110),
        Decimal("0.00015"),
        Decimal("0.00215"),
        Decimal("0.001"),
        [ohlc(0, 100, 100, 100, 100)],
    )
    assert Decimal("-0.0044") < r["return_pct"] < Decimal("-0.0042")


# ── 점수 전략 ─────────────────────────────────────────────────────────────


def strong_ind(close: int = 70_000) -> IndicatorSnapshot:
    c = Decimal(close)
    return IndicatorSnapshot(
        close=c,
        bars=40,
        sma20=c - 500,
        rsi14=Decimal(60),
        macd=Decimal(5),
        macd_signal=Decimal(2),
        macd_hist=Decimal(3),
        atr14=Decimal(100),
        vwap=c - 300,
        volume_ratio=Decimal(2),
    )


def full_ctx(now: datetime) -> MarketContext:
    return MarketContext(
        kospi_change_rate=Decimal("0.008"),
        kospi_ts=now - timedelta(minutes=1),
        vix_value=Decimal(13),
        vix_level="CALM",
        vix_ts=now - timedelta(hours=10),
        symbols={
            "005930": SymbolContext(
                flows=(
                    FlowPoint(now - timedelta(minutes=10), Decimal(100), Decimal(50)),
                    FlowPoint(now - timedelta(minutes=5), Decimal(300), Decimal(80)),
                )
            )
        },
    )


def test_score_buy_when_all_available_parts_are_strong() -> None:
    s = IntradayScore(Decimal(1_000_000))
    b = bar(0, 70_000)
    d = s.on_bar(b, FLAT, MarketView(now=T0, indicators=strong_ind(), context=full_ctx(T0)))
    # 기술 30 + 수급 25 + 시장 20 + 글로벌 15 + 뉴스 0 = 90
    assert d.score == Decimal(90)
    assert d.action == "BUY" and d.qty == Decimal(14)
    assert d.confidence == Decimal("0.9")
    assert any(r.startswith("news: 0/10") for r in d.reasons)
    assert d.invalidation and d.valid_until == T0 + timedelta(minutes=6)


def test_missing_parts_score_zero_so_no_buy() -> None:
    """데이터가 없는 항목은 0점 — 기술 지표만으로는 80점에 닿지 않는다."""
    s = IntradayScore(Decimal(1_000_000))
    d = s.on_bar(bar(0, 70_000), FLAT, MarketView(now=T0, indicators=strong_ind()))
    assert d.score == Decimal(30) and d.action == "WAIT"
    assert d.inputs["parts"]["flow"]["available"] is False


def test_stale_context_is_unavailable() -> None:
    s = IntradayScore(Decimal(1_000_000))
    old = full_ctx(T0 - timedelta(hours=1))
    d = s.on_bar(bar(0, 70_000), FLAT, MarketView(now=T0, indicators=strong_ind(), context=old))
    assert d.inputs["parts"]["flow"]["available"] is False
    assert d.inputs["parts"]["market"]["available"] is False


def test_exit_when_holding_and_score_collapses() -> None:
    s = IntradayScore(Decimal(1_000_000))
    weak = IndicatorSnapshot(
        close=Decimal(70_000),
        bars=40,
        sma20=Decimal(71_000),
        rsi14=Decimal(30),
        macd=Decimal(-5),
        macd_signal=Decimal(-1),
        macd_hist=Decimal(-4),
        atr14=Decimal(100),
        vwap=Decimal(71_000),
        volume_ratio=Decimal(1),
    )
    holding = PortfolioView(Decimal(10), Decimal(0), Decimal(0))
    d = s.on_bar(bar(0, 70_000), holding, MarketView(now=T0, indicators=weak))
    assert d.action == "EXIT" and d.qty == Decimal(10)
    assert s.on_bar(bar(0, 70_000), FLAT, MarketView(now=T0, indicators=weak)).action == "WAIT"


# ── 규칙대로 (15분봉 ATR, 보완 5번) ─────────────────────────────────────────


def minute(i: int, o: int, h: int, lo: int, c: int, start: datetime = T0) -> Bar:
    return Bar(
        "005930",
        60,
        start + timedelta(minutes=i),
        Decimal(o),
        Decimal(h),
        Decimal(lo),
        Decimal(c),
        Decimal(1),
    )


def test_resample_groups_15_minutes_from_0900_and_drops_unfinished_bucket() -> None:
    from trader.performance import resample

    open_kst = datetime(2026, 11, 26, 0, 0, tzinfo=UTC)  # KST 09:00
    bars = [minute(i, 100 + i, 105 + i, 95 + i, 101 + i, open_kst) for i in range(20)]  # 09:00 ~ 09:19
    out = resample(bars, 900, open_kst + timedelta(minutes=20))
    assert len(out) == 1  # 09:15 구간은 아직 안 끝났다
    b = out[0]
    assert b.start_ts == open_kst and b.interval_s == 900
    assert (b.open, b.high, b.low, b.close, b.volume) == (
        Decimal(100),
        Decimal(119),
        Decimal(95),
        Decimal(115),
        Decimal(15),
    )
    # 구간이 끝나는 시각과 같으면 포함한다
    assert len(resample(bars, 900, open_kst + timedelta(minutes=15))) == 1
    assert resample(bars, 900, open_kst + timedelta(minutes=14)) == []


def test_atr_15m_matches_indicator_book_on_15m_bars_and_ignores_future() -> None:
    from trader.indicators import IndicatorBook
    from trader.performance import atr_15m, resample

    open_kst = datetime(2026, 11, 26, 0, 0, tzinfo=UTC)
    bars = [
        minute(i, 1000 + (i % 7), 1010 + (i % 11), 990 - (i % 5), 1000 + (i % 3), open_kst)
        for i in range(300)
    ]
    until = open_kst + timedelta(minutes=300)
    got = atr_15m(bars, until)
    book = IndicatorBook()
    for b in resample(bars, 900, until):
        book.add(b)
    assert got is not None and book.last is not None and got == book.last.atr14
    # 신호 뒤 봉이 더 있어도 같은 값 (미래 정보 없음)
    more = bars + [minute(300 + i, 2000, 3000, 500, 2000, open_kst) for i in range(30)]
    assert atr_15m(more, until) == got
    # 15분 구간이 15개보다 적으면 계산하지 않는다
    assert atr_15m(bars[: 15 * 14], open_kst + timedelta(minutes=15 * 14)) is None


def test_rule15m_row_uses_15m_atr_and_failure_does_not_propagate() -> None:
    """엔진: 매수 신호의 rule15m 행은 15분봉 ATR 로 손절·목표를 잡고, 실패해도 예외를 내지 않는다."""
    from types import SimpleNamespace

    from trader.engine import Engine
    from trader.performance import RULE_15M, atr_15m

    open_kst = datetime(2026, 11, 26, 0, 0, tzinfo=UTC)
    bars = [minute(i, 1000, 1010 + (i % 9), 990 - (i % 4), 1000, open_kst) for i in range(300)]
    signal = open_kst + timedelta(minutes=300)

    class Store:
        def __init__(self) -> None:
            self.rows: list[tuple[object, ...]] = []
            self.fail = False

        def recent_bars(
            self, symbol: str, interval_s: int, limit: int, before: datetime | None = None
        ) -> list[Bar]:
            if self.fail:
                raise RuntimeError("db down")
            assert interval_s == 60 and before == signal and limit >= 15 * 41
            return [b for b in bars if before is None or b.start_ts < before][-limit:]

        def insert_rule_performance(self, *args: object) -> None:
            self.rows.append(args)

    eng = Engine.__new__(Engine)
    eng.store = Store()  # type: ignore[assignment]
    eng.cfg = SimpleNamespace(bar_interval_s=60, eod_exit=time(15, 15), session_close=time(15, 30))  # type: ignore[assignment]
    eng.risk = SimpleNamespace(  # type: ignore[assignment]
        limits=SimpleNamespace(
            atr_stop_mult=Decimal("1.5"),
            atr_take_mult=Decimal(3),
            price_decimals=0,
            commission_rate_buy=Decimal("0.00015"),
            commission_rate_sell=Decimal("0.00015"),
            sell_tax_rate=Decimal("0.0018"),
            slippage_bps=Decimal(5),
        )
    )
    eng._insert_rule15m_performance(7, "005930", signal, Decimal(1000))
    assert len(eng.store.rows) == 1  # type: ignore[attr-defined]
    did, sym, ts, ref, due, levels, horizon = eng.store.rows[0]  # type: ignore[attr-defined]
    atr = atr_15m(bars, signal)
    assert atr is not None
    assert horizon == RULE_15M and did == 7 and ref == Decimal(1000) and sym == "005930" and ts == signal
    assert due == datetime(2026, 11, 26, 6, 15, tzinfo=UTC)  # 장마감 청산 15:15 KST
    assert levels.stop == (Decimal(1000) - atr * Decimal("1.5")).to_integral_value(rounding="ROUND_CEILING")  # type: ignore[attr-defined]
    assert levels.take == (Decimal(1000) + atr * 3).to_integral_value(rounding="ROUND_FLOOR")  # type: ignore[attr-defined]
    eng.store.fail = True  # type: ignore[attr-defined]
    eng._insert_rule15m_performance(8, "005930", signal, Decimal(1000))  # 예외 없이 넘어간다
    assert len(eng.store.rows) == 1  # type: ignore[attr-defined]
