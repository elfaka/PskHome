from __future__ import annotations

import io
import json
import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from tests.conftest import BASE_SETTINGS, make_settings
from trader.clock import SimClock, ensure_utc, from_db, to_db
from trader.config import Settings
from trader.logging_setup import JsonFormatter, SecretMaskingFilter, mask_text
from trader.market import (
    day_start,
    floor_qty,
    price_against_us,
    round_to_tick,
    tick_size,
    trade_date,
    valid_qty,
    valid_symbol,
)
from trader.money import D, round_cash

# ── money ────────────────────────────────────────────────────────────────


def test_D_rejects_float() -> None:
    with pytest.raises(TypeError):
        D(0.1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        D(True)
    with pytest.raises(ValueError):
        D("NaN")
    assert D("0.1") + D("0.2") == Decimal("0.3")
    assert D(5) == Decimal(5)


def test_round_cash_modes() -> None:
    assert round_cash(Decimal("149.9"), "down") == Decimal(149)
    assert round_cash(Decimal("149.5"), "half_up") == Decimal(150)
    assert round_cash(Decimal("50.12345"), "down", 4) == Decimal("50.1234")  # 업비트 원 미만 수수료


# ── market (업비트 원화) ──────────────────────────────────────────────────


def test_trade_date_changes_at_kst_0900() -> None:
    # KST 08:59 는 전날 거래일, 09:00 부터 그날 거래일 (업비트 일봉 경계)
    assert trade_date(datetime(2026, 11, 25, 23, 59, tzinfo=UTC)) == date(2026, 11, 25)  # KST 11-26 08:59
    assert trade_date(datetime(2026, 11, 26, 0, 0, tzinfo=UTC)) == date(2026, 11, 26)  # KST 11-26 09:00
    assert trade_date(datetime(2026, 11, 25, 15, 30, tzinfo=UTC)) == date(
        2026, 11, 25
    )  # KST 자정 넘어도 같은 날
    assert day_start(date(2026, 11, 26)) == datetime(2026, 11, 26, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "price, tick",
    [
        ("150000000", "1000"),
        ("2000000", "1000"),
        ("1999999", "500"),
        ("700000", "100"),
        ("250000", "50"),
        ("50000", "10"),
        ("5000", "1"),
        ("500", "0.1"),
        ("50", "0.01"),
        ("5", "0.001"),
        ("0.5", "0.0001"),
    ],
)
def test_upbit_krw_tick_table(price: str, tick: str) -> None:
    assert tick_size(Decimal(price)) == Decimal(tick)


def test_round_to_tick_and_price_against_us() -> None:
    assert round_to_tick(Decimal("100000001"), up=True) == Decimal(100_001_000)
    assert round_to_tick(Decimal("100000999"), up=False) == Decimal(100_000_000)
    assert price_against_us(Decimal("2279500.5"), buying=True) == Decimal(2_280_000)
    assert price_against_us(Decimal("2279500.5"), buying=False) == Decimal(2_279_000)


def test_quantity_has_8_decimals() -> None:
    assert floor_qty(Decimal("0.123456789")) == Decimal("0.12345678")
    assert valid_qty(Decimal("0.00000001")) and not valid_qty(Decimal("0.000000001"))
    assert not valid_qty(Decimal(0))


def test_symbols_are_krw_markets() -> None:
    assert valid_symbol("KRW-BTC") and valid_symbol("KRW-ETH")
    assert not valid_symbol("005930") and not valid_symbol("BTC-KRW") and not valid_symbol("krw-btc")


# ── clock ────────────────────────────────────────────────────────────────


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValueError):
        ensure_utc(datetime(2026, 1, 1))  # noqa: DTZ001


def test_db_roundtrip_is_utc() -> None:
    kst_dt = datetime(2026, 11, 26, 9, 0, tzinfo=UTC) + timedelta(hours=0)
    stored = to_db(kst_dt)
    assert stored.tzinfo is None
    assert from_db(stored) == kst_dt


def test_sim_clock_only_moves_forward() -> None:
    c = SimClock(datetime(2026, 1, 1, tzinfo=UTC))
    c.advance_to(datetime(2026, 1, 1, 0, 1, tzinfo=UTC))
    c.advance_to(datetime(2026, 1, 1, 0, 0, 30, tzinfo=UTC))
    assert c.now() == datetime(2026, 1, 1, 0, 1, tzinfo=UTC)


# ── config ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "missing",
    ["commission_rate_buy", "commission_rate_sell", "sell_tax_rate", "fee_rounding", "slippage_bps"],
)
def test_fees_have_no_default(missing: str) -> None:
    values = {k: v for k, v in BASE_SETTINGS.items() if k != missing}
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_settings_parse_symbols_and_hide_secret() -> None:
    assert make_settings().symbols == ["KRW-BTC", "KRW-ETH"]  # 기본
    s = make_settings(symbols="KRW-BTC, KRW-ETH")
    assert s.symbols == ["KRW-BTC", "KRW-ETH"]
    with pytest.raises(ValidationError):
        make_settings(symbols="005930")  # 주식 종목 코드는 받지 않는다
    assert "test-password" not in repr(s)
    assert s.secret_values() == ["test-password"]
    assert isinstance(s.commission_rate_buy, Decimal)


def test_settings_reject_bad_strategy_window() -> None:
    with pytest.raises(ValidationError):
        make_settings(strategy_fast=20, strategy_slow=5)


def test_only_paper_mode_exists() -> None:
    with pytest.raises(ValidationError):
        make_settings(mode="live")


def test_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in BASE_SETTINGS.items():
        monkeypatch.setenv(f"TRADER_{k.upper()}", str(v))
    monkeypatch.setenv("TRADER_SYMBOLS", "KRW-BTC,KRW-XRP")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.symbols == ["KRW-BTC", "KRW-XRP"]
    assert s.slippage_bps == Decimal(5)


# ── logging ──────────────────────────────────────────────────────────────


def test_mask_text_hides_url_password_and_secrets() -> None:
    out = mask_text("connect mysql+pymysql://app:s3cr3t!@db:3306/x token=abcd1234", ["abcd1234"])
    assert "s3cr3t!" not in out
    assert "abcd1234" not in out
    assert "app:***@db" in out


def test_logger_masks_args_fields_and_exceptions() -> None:
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.addFilter(SecretMaskingFilter(["topsecret"]))
    handler.setFormatter(JsonFormatter())
    log = logging.getLogger("test.mask")
    log.handlers = [handler]
    log.propagate = False
    try:
        raise RuntimeError("failed with topsecret")
    except RuntimeError:
        log.exception("pw=%s", "topsecret", extra={"fields": {"k": "topsecret"}})
    line = buf.getvalue()
    assert "topsecret" not in line
    payload = json.loads(line)
    assert payload["msg"] == "pw=***"
    assert payload["k"] == "***"
    assert "+09:00" in payload["ts"]


def test_upbit_feed_needs_realtime_pace() -> None:
    with pytest.raises(ValidationError):
        make_settings(feed="upbit", pace="fast")
    s = make_settings(feed="upbit", pace="realtime")
    assert s.upbit_poll_seconds == Decimal(2) and s.backend_base_url == "https://elfaka.kr"
