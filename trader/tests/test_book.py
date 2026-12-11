"""호가 요약·매수 비용 실측 (측정용 — 판단·주문과 무관)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from trader.book import book_summary, buy_cost, buy_cost_inputs
from trader.domain import BookLevel, OrderBook

NOW = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)


def lv(price: int, qty: int) -> BookLevel:
    return BookLevel(Decimal(price), Decimal(qty))


def make_book(bids: list[tuple[int, int]], asks: list[tuple[int, int]]) -> OrderBook:
    return OrderBook(received_at=NOW, bids=tuple(lv(*b) for b in bids), asks=tuple(lv(*a) for a in asks))


BOOK = make_book(
    bids=[(9990, 100), (9980, 200), (9970, 300), (9960, 1), (9950, 1), (9940, 50)],
    asks=[(10010, 10), (10020, 20), (10030, 30), (10040, 1), (10050, 1), (10060, 70)],
)


def test_summary_sums_1_5_10_levels() -> None:
    s = book_summary(BOOK)
    assert s["bid1"] == Decimal(9990) and s["ask1"] == Decimal(10010)
    assert s["bid1_qty"] == Decimal(100) and s["ask1_qty"] == Decimal(10)
    assert s["bid5_qty"] == Decimal(602) and s["ask5_qty"] == Decimal(62)
    assert s["bid10_qty"] == Decimal(652) and s["ask10_qty"] == Decimal(132)  # 6호가뿐이면 있는 만큼


def test_summary_empty_side_is_none() -> None:
    s = book_summary(make_book([], [(10010, 5)]))
    assert s["bid1"] is None and s["bid5_qty"] is None and s["ask1_qty"] == Decimal(5)


def test_half_spread_only_without_amount() -> None:
    c = buy_cost(BOOK, None)
    assert c is not None
    assert c.mid == Decimal(10000) and c.half_spread_bp == Decimal("10.0000")
    assert c.sweep_bp is None and c.full is None and c.level1 is None


def test_sweep_within_first_level() -> None:
    c = buy_cost(BOOK, Decimal(50_050))  # 10010 × 5주
    assert c is not None
    assert c.sweep_bp == Decimal("10.0000") and c.full is True and c.level1 is True and c.levels_used == 1


def test_sweep_across_levels_uses_average_price() -> None:
    # 10010×10 + 10020×20 = 300,500 → 30주, 평균 10016.67 → 중간가 대비 16.6667bp
    c = buy_cost(BOOK, Decimal(300_500))
    assert c is not None
    assert c.full is True and c.level1 is False and c.levels_used == 2
    assert c.sweep_bp == Decimal("16.6667")


def test_not_enough_depth_is_marked() -> None:
    c = buy_cost(make_book([(9990, 1)], [(10010, 1)]), Decimal(1_000_000))
    assert c is not None and c.full is False and c.level1 is False and c.sweep_bp == Decimal("10.0000")


def test_crossed_or_one_sided_book_is_none() -> None:
    assert buy_cost(make_book([(10020, 1)], [(10010, 1)]), None) is None
    assert buy_cost(make_book([], [(10010, 1)]), None) is None


def test_inputs_carry_age_without_float() -> None:
    got = buy_cost_inputs(BOOK, Decimal(50_050), NOW + timedelta(seconds=2, microseconds=500_000))
    assert got is not None
    assert got["age_s"] == Decimal("2.500") and isinstance(got["age_s"], Decimal)
    assert got["half_spread_bp"] == Decimal("10.0000") and got["amount"] == Decimal(50_050)
    assert got["bid1"] == Decimal(9990) and got["ask1"] == Decimal(10010)
