"""T2 4시간 추세 그림자 (docs/crypto-t2-shadow-plan.md G-1) — 검증 코드와 같은 판단, 4시간 경계, 진행 중인 봉·지연·빈 봉, 재시작, 그림자만.

MySQL 없이 — store 는 가짜. 실제 수집 1분봉이 있으면 600봉 계산 = 2018년부터 계산한 판단인지도 본다.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import count
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest
from pydantic import ValidationError

from tests.conftest import BASE_SETTINGS
from trader.clock import SimClock
from trader.config import Settings
from trader.domain import AccountBalance, Bar, Quote
from trader.engine import Engine, EngineConfig, SwingSlot, WeeklySlot
from trader.research.crypto_ml import DAY, Bars, bars, read_minutes
from trader.research.crypto_swing import FOUR_H, ema_trend
from trader.strategy.swing import EmaTrend4h
from trader.strategy.weekly import Momentum28

BTC, ETH = "KRW-BTC", "KRW-ETH"
H4 = timedelta(hours=4)
BOUNDARY = datetime(2026, 12, 2, 0, 0, tzinfo=UTC)  # KST 09:00


def _bars_of(c: np.ndarray[Any, np.dtype[np.float64]]) -> Bars:
    n = len(c)
    t = np.arange(n, dtype=np.int64) * FOUR_H
    return Bars(t, c, c, c, c, np.ones(n), np.arange(n, dtype=np.int64))


def test_strategy_matches_the_research_code_on_600_bars() -> None:
    rng = np.random.default_rng(7)
    c = 50_000_000 * np.exp(np.cumsum(rng.normal(0, 0.02, 3000)))
    ref = ema_trend(_bars_of(c))
    s = EmaTrend4h()
    for k in range(700, 3000, 7):
        closes = [Decimal(repr(float(x))) for x in c[: k + 1]]
        t = s.target(closes)
        assert t.weight == Decimal(int(ref[k])), k
        assert t.inputs["bars"] == 600


def test_strategy_waits_without_enough_bars() -> None:
    t = EmaTrend4h().target([Decimal(1)] * 60)
    assert t.weight is None and "부족" in t.reason


REAL = Path(__file__).resolve().parents[1] / "data" / "crypto" / "minutes"


@pytest.mark.skipif(not (REAL / "KRW-BTC.csv.gz").exists(), reason="수집한 1분봉이 없다 (개발 PC 에서만)")
@pytest.mark.parametrize("market", [BTC, ETH])
def test_strategy_matches_full_history_on_collected_minutes(market: str) -> None:
    m = read_minutes(REAL / f"{market}.csv.gz")
    b4 = bars(m, FOUR_H)
    ref = ema_trend(b4)
    s = EmaTrend4h()
    start = int(np.searchsorted(b4.t, int(datetime(2024, 1, 1, tzinfo=UTC).timestamp()) // 60))
    closes = [Decimal(repr(float(x))) for x in b4.c]
    diff = [k for k in range(start, len(b4.c), 3) if s.target(closes[: k + 1]).weight != Decimal(int(ref[k]))]
    assert diff == []


# ---------------------------------------------------------------- 엔진


def four_hour_bars(last_start: datetime, n: int, *, rising: bool, extra_open: bool = False) -> list[Bar]:
    out = []
    for i in range(n):
        start = last_start - H4 * (n - 1 - i)
        px = Decimal(100_000_000 + (i * 10_000 if rising else -i * 10_000))
        out.append(Bar(BTC, 14400, start, px, px, px, px, Decimal(1)))
    if extra_open:  # 진행 중인 봉 — 판단에 쓰면 안 된다 (값을 크게 틀어 둔다)
        px = Decimal(1) if rising else Decimal(10**12)
        out.append(Bar(BTC, 14400, last_start + H4, px, px, px, px, Decimal(1)))
    return out


def make_engine(start: datetime, fetch: Any, *, exists: bool = False) -> Engine:
    store = MagicMock()
    ids = count(1)
    store.insert_decision.side_effect = lambda **kw: next(ids)
    store.decision_exists.return_value = exists
    store.load_balance.return_value = AccountBalance(Decimal(10_000_000))
    store.list_open_orders.return_value = []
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
        risk=MagicMock(),
        account_id=1,
        weekly=[WeeklySlot(Momentum28(), True)],
        daily=None,
        swing=[SwingSlot(EmaTrend4h())],
        four_hour=fetch,
    )
    sent: list[Any] = []

    async def submit(*a: Any, **k: Any) -> str | None:
        sent.append(a)
        return "SENT"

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


def fetcher(by_sym: dict[str, list[Bar]]) -> Any:
    calls: list[str] = []

    async def fetch(sym: str, need: int) -> list[Bar]:
        calls.append(sym)
        return by_sym[sym]

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


def decisions(eng: Engine) -> list[dict[str, Any]]:
    return [c.kwargs for c in eng.store.insert_decision.call_args_list]  # type: ignore[attr-defined]


async def test_decides_once_per_closed_4h_bar_as_shadow_and_ignores_the_open_bar() -> None:
    last = BOUNDARY - H4  # 방금 끝난 봉 (KST 05:00 ~ 09:00)
    fetch = fetcher(
        {
            BTC: four_hour_bars(last, 620, rising=True, extra_open=True),
            ETH: four_hour_bars(last, 620, rising=False, extra_open=True),
        }
    )
    eng = make_engine(BOUNDARY, fetch)
    await feed(eng, BOUNDARY, 30)
    rows = decisions(eng)
    assert [(r["symbol"], r["action"]) for r in rows] == [(BTC, "HOLD"), (ETH, "WAIT")]
    assert all(r["strategy_id"] == "t2_ema4h" and r["bar_ts"] == last for r in rows)
    assert all(r["detail"] == {"shadow": True} for r in rows)
    assert rows[0]["inputs"]["target_weight"] == Decimal(1) and rows[1]["inputs"]["target_weight"] == Decimal(
        0
    )
    assert (
        rows[0]["inputs"]["close"] == four_hour_bars(last, 620, rising=True)[-1].close
    )  # 진행 중인 봉이 아니다
    risk = eng.store.update_decision_risk.call_args_list  # type: ignore[attr-defined]
    assert {c.args[1] for c in risk} == {"SHADOW"}
    assert eng.sent == []  # type: ignore[attr-defined]
    assert sorted(fetch.calls) == [BTC, ETH]  # 봉마다 종목당 한 번 받는다


async def test_next_boundary_makes_a_new_decision() -> None:
    start = BOUNDARY + H4 - timedelta(minutes=3)
    by = {
        BTC: four_hour_bars(BOUNDARY - H4, 620, rising=True),
        ETH: four_hour_bars(BOUNDARY - H4, 620, rising=True),
    }
    fetch = fetcher(by)
    eng = make_engine(start, fetch)
    await feed(eng, start, 2)
    assert len(decisions(eng)) == 2
    by[BTC] = four_hour_bars(BOUNDARY, 620, rising=True)
    by[ETH] = four_hour_bars(BOUNDARY, 620, rising=True)
    await feed(eng, start + timedelta(minutes=2), 4)
    rows = decisions(eng)
    assert [r["bar_ts"] for r in rows] == [BOUNDARY - H4] * 2 + [BOUNDARY] * 2


async def test_waits_when_the_just_closed_bar_is_not_published_yet() -> None:
    by = {
        BTC: four_hour_bars(BOUNDARY - 2 * H4, 620, rising=True),
        ETH: four_hour_bars(BOUNDARY - 2 * H4, 620, rising=True),
    }
    fetch = fetcher(by)
    eng = make_engine(BOUNDARY, fetch)
    await feed(eng, BOUNDARY, 2)
    assert decisions(eng) == []
    by[BTC] = four_hour_bars(BOUNDARY - H4, 620, rising=True)
    by[ETH] = four_hour_bars(BOUNDARY - H4, 620, rising=True)
    await feed(eng, BOUNDARY + timedelta(minutes=2), 3)
    rows = decisions(eng)
    assert len(rows) == 2 and all(r["inputs"]["delay_minutes"] >= 1 for r in rows)


async def test_gap_in_4h_bars_records_data_gap_and_does_not_decide() -> None:
    bars_ = four_hour_bars(BOUNDARY - H4, 620, rising=True)
    del bars_[300]
    eng = make_engine(BOUNDARY, fetcher({BTC: bars_, ETH: bars_}))
    events: list[tuple[str, dict[str, Any]]] = []
    eng._safe_risk_event = lambda kind, detail, symbol=None: events.append((kind, detail))  # type: ignore[method-assign,assignment,misc]
    await feed(eng, BOUNDARY, 10)
    assert decisions(eng) == []
    assert [k for k, _ in events].count("DATA_GAP") == 2  # 종목마다 한 번


async def test_restart_does_not_write_the_same_bar_twice() -> None:
    by = {
        BTC: four_hour_bars(BOUNDARY - H4, 620, rising=True),
        ETH: four_hour_bars(BOUNDARY - H4, 620, rising=True),
    }
    fetch = fetcher(by)
    eng = make_engine(BOUNDARY + timedelta(minutes=30), fetch, exists=True)
    await feed(eng, BOUNDARY + timedelta(minutes=30), 5)
    assert decisions(eng) == [] and fetch.calls == []


def test_engine_refuses_an_ordering_swing_slot() -> None:
    with pytest.raises(ValueError, match="그림자로만"):
        Engine(
            cfg=EngineConfig([BTC], 60, 2, 10, 1, 60),
            store=MagicMock(),
            broker=MagicMock(),
            clock=MagicMock(),
            lock=None,
            strategies=[],
            risk=MagicMock(),
            account_id=1,
            weekly=[WeeklySlot(Momentum28(), False)],
            swing=[SwingSlot(EmaTrend4h(), shadow=False)],
        )


def test_settings_allow_t2_only_as_shadow() -> None:
    ok = Settings.model_validate(
        {
            **BASE_SETTINGS,
            "symbols": "KRW-BTC,KRW-ETH",
            "strategies": "c2_momentum,t2_ema4h",
            "shadow_strategies": "t2_ema4h",
        }
    )
    assert ok.order_strategy == "c2_momentum"
    with pytest.raises(ValidationError, match="그림자로만"):
        Settings.model_validate(
            {
                **BASE_SETTINGS,
                "symbols": "KRW-BTC,KRW-ETH",
                "strategies": "c2_momentum,t2_ema4h",
                "shadow_strategies": "",
            }
        )
    with pytest.raises(ValidationError):
        Settings.model_validate(
            {
                **BASE_SETTINGS,
                "symbols": "KRW-BTC,KRW-ETH",
                "strategies": "t2_ema4h",
                "shadow_strategies": "t2_ema4h",
            }
        )


def test_day_constant_matches() -> None:
    assert DAY == 1440 and FOUR_H == 240
