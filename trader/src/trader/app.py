"""설정으로 엔진을 조립한다."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine as DbEngine
from sqlalchemy import text

from trader.broker.paper import PaperBroker
from trader.clock import Clock, SimClock, SystemClock
from trader.config import BootSettings, Settings
from trader.control import RuntimeControls, fee_schedule, resolve_settings, risk_limits, static_info
from trader.domain import Bar
from trader.engine import Engine, EngineConfig, StrategySlot, SwingSlot, WeeklySlot
from trader.marketdata.backend_client import BackendClient, dec, parse_ts
from trader.marketdata.base import MarketDataFeed
from trader.marketdata.csv_replay import CsvReplayFeed
from trader.marketdata.synthetic import SyntheticFeed
from trader.marketdata.upbit_feed import UpbitFeed
from trader.risk.manager import RiskManager
from trader.storage.db import InstanceLock, create_db_engine
from trader.storage.models import SCHEMA_REVISION
from trader.storage.store import SqlTradingStore
from trader.strategy.base import Strategy
from trader.strategy.ma_cross import MovingAverageCross
from trader.strategy.swing import SWING
from trader.strategy.weekly import WEEKLY

log = logging.getLogger(__name__)


class SchemaMismatchError(Exception):
    pass


def check_schema(db: DbEngine) -> None:
    with db.connect() as c:
        try:
            rev = c.execute(text("SELECT version_num FROM alembic_version")).scalar()
        except Exception as e:
            raise SchemaMismatchError("alembic_version 이 없다 — 마이그레이션을 먼저 실행할 것") from e
    if rev != SCHEMA_REVISION:
        raise SchemaMismatchError(
            f"DB 스키마 버전 {rev!r} != 엔진 기대 {SCHEMA_REVISION!r} — alembic upgrade head"
        )


def build_feed(s: Settings, clock: Clock) -> MarketDataFeed:
    if s.feed == "upbit":
        return UpbitFeed(
            client=BackendClient(s.backend_base_url),
            symbols=list(s.symbols),
            poll_seconds=float(s.upbit_poll_seconds),
        )
    if s.feed == "csv":
        assert s.feed_csv_path is not None
        return CsvReplayFeed(s.feed_csv_path)
    return SyntheticFeed(
        symbols=s.symbols,
        seed=s.synthetic_seed,
        start_price=s.synthetic_start_price,
        tick_size=s.synthetic_tick_size,
        tick_seconds=s.synthetic_tick_seconds,
        pace=s.pace,
        clock=clock,
        days=s.synthetic_days,
    )


def build_strategies(s: Settings) -> list[StrategySlot]:
    """1분봉 판단 전략 (ma_cross — 엔진 통합 테스트용)."""
    made: dict[str, Strategy] = {
        "ma_cross": MovingAverageCross(s.strategy_fast, s.strategy_slow, s.strategy_order_value),
    }
    return [StrategySlot(made[n], shadow=n in s.shadow_strategies) for n in s.strategies if n in made]


def build_weekly(s: Settings) -> list[WeeklySlot]:
    """주간 목표 비중 전략 (c2_momentum 주문, c1_trend·c3_vol 그림자)."""
    return [WeeklySlot(WEEKLY[n](), shadow=n in s.shadow_strategies) for n in s.strategies if n in WEEKLY]


def build_swing(s: Settings) -> list[SwingSlot]:
    """4시간봉 목표 비중 전략 (t2_ema4h) — 그림자로만 (Settings 가 주문 지정을 거부한다)."""
    return [SwingSlot(SWING[n]()) for n in s.strategies if n in SWING]


async def fetch_4h(client: BackendClient, sym: str, need: int, *, max_pages: int = 5) -> list[Bar]:
    """백엔드 4시간봉(업비트 unit=240)을 need 개 이상 모일 때까지 과거로 이어 받는다 (오래된 것부터, 진행 중인 봉 포함)."""
    by_start: dict[datetime, Bar] = {}
    to: str | None = None
    for _ in range(max_pages):
        raw, to = await client.candles_4h(sym, to)
        for c in raw:
            b = Bar(
                sym,
                4 * 3600,
                parse_ts(c["time"]),
                dec(c["open"]),
                dec(c["high"]),
                dec(c["low"]),
                dec(c["close"]),
                dec(c["volume"]),
            )
            by_start[b.start_ts] = b
        if not to or not raw or len(by_start) >= need + 2:
            break
    return [by_start[k] for k in sorted(by_start)]


async def fetch_daily(client: BackendClient, sym: str, need: int, *, max_pages: int = 5) -> list[Bar]:
    """백엔드 일봉(업비트, KST 09:00 시작)을 need 개 이상 모일 때까지 과거로 이어 받는다 (오래된 것부터)."""
    by_start: dict[datetime, Bar] = {}
    to: str | None = None
    for _ in range(max_pages):
        raw, to = await client.crypto_history(sym, to)
        for c in raw:
            b = Bar(
                sym,
                86400,
                parse_ts(c["time"]),
                dec(c["open"]),
                dec(c["high"]),
                dec(c["low"]),
                dec(c["close"]),
                dec(c["volume"]),
            )
            by_start[b.start_ts] = b
        if not to or not raw or len(by_start) >= need + 2:
            break
    return [by_start[k] for k in sorted(by_start)]


def build_engine(
    config: Settings | Mapping[str, Any],
    *,
    db: DbEngine | None = None,
    take_lock: bool = True,
    explicit: tuple[str, ...] = (),
) -> Engine:
    """엔진을 조립한다.

    config 는 trader.env 값(`load_env_values()`) 또는 완성된 Settings(테스트). 운영 설정(TUNABLE)은 DB 가 원본이다 —
    인스턴스 락을 잡은 뒤 DB `settings` 를 읽고, 없으면 config 의 값을 처음 한 번 옮긴다 (`control.resolve_settings`).
    explicit 은 trader.env 에 실제로 적힌 키 (DB 값 때문에 무시되는 키를 알리는 용도).
    """
    env: dict[str, Any] = config.model_dump() if isinstance(config, Settings) else dict(config)
    boot = BootSettings.model_validate(env)
    db = db or create_db_engine(boot.database_url.get_secret_value())
    check_schema(db)
    lock: InstanceLock | None = None
    if take_lock:
        lock = InstanceLock(db)
        lock.acquire()

    try:
        resolved = resolve_settings(SqlTradingStore(db), env, datetime.now(UTC), explicit=explicit)
    except Exception:
        if lock is not None:
            lock.release()
        raise
    s = resolved.settings
    if resolved.env_ignored:
        log.warning(
            "trader.env 의 운영 설정은 무시된다: DB(화면) 값을 쓴다",
            extra={"fields": {"keys": list(resolved.env_ignored)}},
        )

    store = SqlTradingStore(db)
    symbols = list(s.symbols)

    clock: Clock = SystemClock()
    feed = build_feed(s, clock)
    if s.pace == "fast":
        # 재생 모드: 가상 시계를 첫 시세 시각에 맞춘다. 이후 시세 시각을 따라 앞으로만 간다
        start = feed.start_time()
        if start is None:
            raise ValueError("재생할 시세가 없다")
        clock = SimClock(start)
        feed = build_feed(s, clock)
    broker = PaperBroker(
        feed=feed,
        clock=clock,
        fees=fee_schedule(s),
        slippage_bps=s.slippage_bps,
        participation_rate=s.participation_rate,
    )
    account_id = store.ensure_account(s.account_name, broker.name, "KRW", s.paper_initial_cash, clock.now())

    async def candles(sym: str) -> list[Bar]:
        """기동 때 지표 미리 채우기 — 백엔드 1분봉 최신 한 페이지 (업비트 실시세일 때만)."""
        client = BackendClient(s.backend_base_url, timeout_s=15.0)
        try:
            raw, _ = await client.candles_1m(sym)
        finally:
            await client.close()
        return [
            Bar(
                sym,
                60,
                parse_ts(c["time"]),
                dec(c["open"]),
                dec(c["high"]),
                dec(c["low"]),
                dec(c["close"]),
                dec(c["volume"]),
            )
            for c in raw
        ]

    async def daily(sym: str, need: int) -> list[Bar]:
        """주간 전략 판단용 일봉 (업비트 실시세일 때만)."""
        client = BackendClient(s.backend_base_url, timeout_s=15.0)
        try:
            return await fetch_daily(client, sym, need)
        finally:
            await client.close()

    async def four_hour(sym: str, need: int) -> list[Bar]:
        """T2 그림자 판단용 4시간봉 (업비트 실시세일 때만)."""
        client = BackendClient(s.backend_base_url, timeout_s=15.0)
        try:
            return await fetch_4h(client, sym, need)
        finally:
            await client.close()

    info = static_info(s)
    info["symbols"] = list(symbols)
    return Engine(
        cfg=EngineConfig(
            symbols=list(symbols),
            bar_interval_s=s.bar_interval_seconds,
            max_missing_bars=s.max_missing_bars,
            quote_flush_size=s.quote_flush_size,
            killswitch_poll_s=float(s.killswitch_poll_seconds),
            health_check_s=float(s.health_check_seconds),
            extra_bar_intervals=(300,) if s.bar_interval_seconds == 60 else (),
        ),
        store=store,
        broker=broker,
        clock=clock,
        lock=lock,
        strategies=build_strategies(s),
        risk=RiskManager(risk_limits(s)),
        account_id=account_id,
        controls=RuntimeControls(
            store,
            s,
            version=resolved.version,
            env_ignored=resolved.env_ignored,
            rejected=resolved.rejected,
            poll_seconds=float(s.health_check_seconds),
        ),
        info=info,
        candles=candles if s.feed == "upbit" else None,
        weekly=build_weekly(s),
        daily=daily if s.feed == "upbit" else None,
        swing=build_swing(s),
        four_hour=four_hour if s.feed == "upbit" else None,
    )
