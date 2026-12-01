"""운영 예시 설정(server/trader.env.example + docker-compose-trader.yaml)이 엔진 설정 검증을 통과하는지 (P5).

서버에서 예시를 복사해 비밀번호만 채우면 엔진이 뜰 수 있어야 한다. 값이 서로 맞지 않으면(예: 1회 주문 한도 < 종목 칸)
리밸런싱 매수가 전부 거부되므로, 여기서 미리 막는다.
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import pytest

from trader.config import Settings, load_env_values

ROOT = Path(__file__).resolve().parent.parent.parent
EXAMPLE = ROOT / "server" / "trader.env.example"
COMPOSE = ROOT / "server" / "docker-compose-trader.yaml"


def compose_env() -> dict[str, str]:
    """engine 서비스의 environment (TRADER_* 만, 단순한 `KEY: value` 줄)."""
    out: dict[str, str] = {}
    for line in COMPOSE.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s+(TRADER_[A-Z_]+):\s*\"?([^\"#]*?)\"?\s*$", line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


@pytest.fixture
def example(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    text = EXAMPLE.read_text(encoding="utf-8")
    text = text.replace("<APP_PASSWORD>", "app-pw").replace("<MIGRATE_PASSWORD>", "migrate-pw")
    env_file = tmp_path / "trader.env"
    env_file.write_text(text, encoding="utf-8")
    for k, v in compose_env().items():
        monkeypatch.setenv(k, v)
    return Settings.model_validate(load_env_values(str(env_file)))


def test_compose_points_the_engine_at_upbit_through_the_backend() -> None:
    env = compose_env()
    assert env["TRADER_FEED"] == "upbit"
    assert env["TRADER_PACE"] == "realtime"
    assert env["TRADER_BACKEND_BASE_URL"] == "http://pskhome-be-1:8080"
    assert env["TRADER_MODE"] == "paper"
    assert not any("STOCKSIM" in k for k in env)


def test_example_passes_engine_validation_for_the_coin_engine(example: Settings) -> None:
    s = example
    assert s.database_url.get_secret_value().endswith("/trader_crypto")
    assert s.symbols == ["KRW-BTC", "KRW-ETH"]
    assert s.order_strategy == "c2_momentum"
    assert s.shadow_strategies == ["c1_trend", "c3_vol"]
    assert s.sell_tax_rate == 0
    assert s.risk_max_open_positions is None


def test_rebalance_buy_fits_the_limits(example: Settings) -> None:
    """종목 칸(시작 현금 ÷ 종목 수)을 한 번에 사도 1회 주문·종목 보유 한도에 걸리지 않는다."""
    s = example
    slot = s.paper_initial_cash / len(s.symbols)
    assert slot <= s.risk_max_order_value <= s.risk_max_position_value
    assert s.risk_max_symbol_weight >= Decimal(1) / len(s.symbols)
    assert s.risk_max_total_weight == 1


def test_migrate_url_uses_the_same_new_database() -> None:
    text = EXAMPLE.read_text(encoding="utf-8")
    urls = re.findall(r"^TRADER_(?:MIGRATE_)?DATABASE_URL=(.+)$", text, flags=re.M)
    assert len(urls) == 2 and all(u.endswith("/trader_crypto") for u in urls)
