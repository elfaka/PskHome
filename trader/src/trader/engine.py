"""엔진: 시세 → 봉·지표 → 전략 판단 → 주문 게이트웨이, 그리고 체결 반영·감시.

동시에 도는 것
- 시세 루프: 시세 1건을 끝까지 처리한 다음에 다음 시세를 받는다
- 체결 루프: 브로커 실행 이벤트를 DB 에 반영한다. 실패하면 엔진을 멈춘다
- 감시 루프: 단일 인스턴스 락, DB 헬스, 킬스위치, 화면 설정·전략 스위치를 주기적으로 확인하고 상태 신호를 남긴다
- 맥락 루프: 맥락 공급부가 있으면 돈다 (지금은 없음)

전략
- 주문하는 전략은 하나, 나머지는 그림자(신호·성과만 기록)
- 신호(BUY/SELL/EXIT)마다 5·15·30·60분 성과를 남긴다
- 주간 목표 비중 전략(C2 주문, C1·C3 그림자): 1분봉이 끝날 때마다 이번 주(월요일 09:00 KST~) 판단이 끝났는지 보고,
  안 끝났으면 일요일 일봉 종가로 목표 비중을 정해 종목 칸(평가금액 / 종목 수)을 맞춘다 (rebalance.py).
  주문 ID 의 신호 시각이 그 주 월요일 09:00 이라 같은 주에 두 번 주문되지 않는다. 위험 관리가 거부하면 5분 뒤 다시

규칙 청산 (전략·AI 를 거치지 않는다)
- 매수 때 위험 관리가 정한 손절·목표가에 닿으면 EXIT
- 24시간 시장이라 장마감 청산은 없다. 보유 평가액이 최소 주문 금액 미만(먼지)이면 청산을 시도하지 않는다

멈춤 규칙
- 기록과 실제가 어긋날 수 있는 오류(FatalEngineError, 락 상실, 체결 기록 실패)는 즉시 종료(exit 2).
  컨테이너가 재시작되면 recovery 가 DB 와 브로커를 맞춘다.
- DB 일시 장애, 데이터 이상은 신규 주문만 막고 계속 돈다.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal

from trader.broker.base import Broker, OrderNotFound
from trader.broker.paper import PaperBroker
from trader.clock import Clock, SimClock
from trader.control import HEARTBEAT_KEY, RuntimeControls, SettingsChange, fee_schedule, risk_limits
from trader.domain import Bar, ExecKind, ExecutionEvent, OrderStatus, Quote, Side
from trader.execution.gateway import FatalEngineError, OrderGateway, OrderIntent
from trader.indicators import IndicatorBook
from trader.logging_setup import log_fields
from trader.market import MIN_ORDER_VALUE, day_start, trade_date
from trader.marketdata.bars import BarAggregator, BarUpdate, bucket_start
from trader.marketdata.context import ContextProvider, NullContextProvider
from trader.money import ZERO
from trader.performance import direction_of, evaluate, horizons_for
from trader.rebalance import daily_closes, decision_day, plan, week_monday
from trader.recovery import RecoveryReport, recover
from trader.risk.health import TradingHealth
from trader.risk.killswitch import KillSwitch
from trader.risk.manager import RiskContext, RiskManager, equity
from trader.storage.db import InstanceLock
from trader.storage.store import TradingStore
from trader.strategy.base import ORDER_ACTIONS, Decision, MarketView, PortfolioView, Strategy
from trader.strategy.swing import SwingStrategy
from trader.strategy.weekly import BAND, WeeklyStrategy

log = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_FATAL = 2
RISK_EXIT_ID = "risk_exit"
# 주간 리밸런싱을 다시 시도하는 간격 (위험 관리 거부·데이터 문제·일봉 받기 실패)
WEEKLY_RETRY = timedelta(minutes=5)
# 월요일 09:00 에서 이만큼 넘겨 판단하면 판단 기록에 late 로 남긴다 (검증은 월요일 시가 체결)
WEEKLY_LATE = timedelta(hours=1)
# 4시간봉 그림자 판단 (T2): 방금 끝난 봉이 아직 안 올라왔으면 1분 뒤, 봉이 이어지지 않으면 5분 뒤 다시
SWING_WAIT = timedelta(minutes=1)
SWING_GAP_RETRY = timedelta(minutes=5)
FOUR_HOURS = timedelta(hours=4)


@dataclass(frozen=True, slots=True)
class EngineConfig:
    symbols: list[str]
    bar_interval_s: int
    max_missing_bars: int
    quote_flush_size: int
    killswitch_poll_s: float
    health_check_s: float
    # 기록용 보조 봉 (예: 5분봉)
    extra_bar_intervals: tuple[int, ...] = ()


@dataclass(slots=True)
class StrategySlot:
    strategy: Strategy
    shadow: bool


@dataclass(slots=True)
class WeeklySlot:
    strategy: WeeklyStrategy
    shadow: bool


@dataclass(slots=True)
class SwingSlot:
    """4시간봉 목표 비중 전략 — 그림자만 (주문 경로 없음)."""

    strategy: SwingStrategy
    shadow: bool = True


@dataclass(slots=True)
class _Protect:
    stop: Decimal | None
    take: Decimal | None


@dataclass(slots=True)
class _ExitState:
    pending: dict[str, str] = field(default_factory=dict)  # symbol → client_order_id


class Engine:
    def __init__(
        self,
        *,
        cfg: EngineConfig,
        store: TradingStore,
        broker: Broker,
        clock: Clock,
        lock: InstanceLock | None,
        strategies: list[StrategySlot],
        risk: RiskManager,
        account_id: int,
        context: ContextProvider | None = None,
        controls: RuntimeControls | None = None,
        info: dict[str, object] | None = None,
        candles: Callable[[str], Awaitable[list[Bar]]] | None = None,
        weekly: list[WeeklySlot] | None = None,
        daily: Callable[[str, int], Awaitable[list[Bar]]] | None = None,
        swing: list[SwingSlot] | None = None,
        four_hour: Callable[[str, int], Awaitable[list[Bar]]] | None = None,
    ) -> None:
        weekly = weekly or []
        swing = swing or []
        if any(not s.shadow for s in swing):
            raise ValueError("4시간봉 전략은 그림자로만 둘 수 있다")
        if sum(1 for s in strategies if not s.shadow) + sum(1 for w in weekly if not w.shadow) > 1:
            raise ValueError("주문하는 전략은 하나만 둘 수 있다")
        if not strategies and not weekly:
            raise ValueError("전략이 하나 이상 필요하다")
        self.cfg = cfg
        self.store = store
        self.broker = broker
        self.clock = clock
        self.lock = lock
        self.strategies = strategies
        self.weekly = weekly
        # 일봉 공급 (종목, 필요한 개수) → 일봉. 없으면 주간 전략은 판단하지 않는다 (feed=upbit 에서만 있다)
        self._daily = daily
        # (전략, 종목) → 판단을 마친 주의 월요일 / 다음 시도 시각
        self._weekly_done: dict[tuple[str, str], date] = {}
        self._weekly_retry: dict[tuple[str, str], datetime] = {}
        # 종목 → (월요일, 일봉) — 한 주에 한 번 받는다
        self._daily_cache: dict[str, tuple[date, list[Bar]]] = {}
        self._daily_gap_noted: set[tuple[str, date]] = set()
        # 4시간봉 그림자 (T2). 공급이 없으면 판단하지 않는다 (feed=upbit 에서만 있다)
        self.swing = swing
        self._four_hour = four_hour
        # (전략, 종목) → 판단을 마친 4시간봉 시작 / 다음 시도 시각
        self._swing_done: dict[tuple[str, str], datetime] = {}
        self._swing_retry: dict[tuple[str, str], datetime] = {}
        self._swing_cache: dict[str, tuple[datetime, list[Bar]]] = {}
        self._swing_gap_noted: set[tuple[str, datetime]] = set()
        self.account_id = account_id
        self.context: ContextProvider = context or NullContextProvider()
        self.risk = risk
        self.controls = controls
        self.info = info or {}
        self.started_at: datetime | None = None
        self.health = TradingHealth()
        self.killswitch = KillSwitch(store, cfg.killswitch_poll_s)
        self.quotes: dict[str, Quote] = {}
        self.bars = BarAggregator(cfg.bar_interval_s)
        self.extra_bars = [BarAggregator(i) for i in cfg.extra_bar_intervals]
        # 지금 시세·판단을 보는 종목. 브로커 시세 구독이 이 set 을 그대로 참조한다
        self.active: set[str] = set(cfg.symbols)
        # 기동 때 DB 봉이 모자라면 백엔드 1분봉으로 지표를 미리 채운다 (과거 봉으로 판단·주문하지 않는다)
        self._candles = candles
        self.indicators: defaultdict[str, IndicatorBook] = defaultdict(IndicatorBook)
        self.positions: dict[str, Decimal] = {}
        self.protect: dict[str, _Protect] = {}
        self.exits = _ExitState()
        # 그림자 전략의 가상 보유 (전략, 종목) → 수량. 그림자 BUY 로 생기고 EXIT/SELL 로 줄어든다.
        # 실제 계좌 보유와 섞지 않는다 — 그래야 그림자 전략의 신호 성과가 자기 판단만 반영한다. 거래일마다 초기화
        self.shadow_pos: dict[tuple[str, str], Decimal] = {}
        self._shadow_day: date | None = None
        self.gateway = OrderGateway(
            store=store,
            broker=broker,
            risk=risk,
            clock=clock,
            account_id=account_id,
            context=self._risk_context,
        )
        self._quote_buf: list[Quote] = []
        self._day: date | None = None
        self._day_start_equity: Decimal | None = None
        self._recovering: dict[str, int] = {}
        self._fatal: BaseException | None = None
        self._halt_handled = False
        self.recovery: RecoveryReport | None = None
        self.stats = {
            "quotes": 0,
            "bars": 0,
            "decisions": 0,
            "orders_sent": 0,
            "fills": 0,
            "exits": 0,
        }

    @property
    def strategy(self) -> Strategy | WeeklyStrategy:
        """주문하는 전략 (없으면 첫 전략)."""
        slots: list[StrategySlot | WeeklySlot] = [*self.strategies, *self.weekly]
        for s in slots:
            if not s.shadow:
                return s.strategy
        return slots[0].strategy

    # ── 실행 ─────────────────────────────────────────────────────────────

    async def run(self) -> int:
        self.started_at = self.clock.now()
        self.killswitch.refresh(force=True)
        if self.controls is not None:
            self._poll_controls(force=True)
            self.controls.publish(self.clock.now(), dict(self.info))
        restore = self.broker.restore if isinstance(self.broker, PaperBroker) else None
        self.recovery = await recover(
            store=self.store,
            broker=self.broker,
            account_id=self.account_id,
            killswitch=self.killswitch,
            now=self.clock.now(),
            restore=restore,
        )
        self._load_positions()
        self._restore_shadow_positions()
        await self._warm_up()
        exec_task = asyncio.create_task(self._execution_loop(), name="executions")
        watch_task = asyncio.create_task(self._watch_loop(), name="watchdog")
        ctx_task = asyncio.create_task(self.context.run(), name="context")
        code = EXIT_OK
        try:
            async for q in self.broker.subscribe_quotes(self.active):
                self._raise_if_fatal(exec_task)
                await self._on_quote(q)
                # 이 시세로 생긴 체결 이벤트를 먼저 반영하게 차례를 넘긴다
                await asyncio.sleep(0)
            await exec_task
            self._raise_if_fatal(exec_task)
        except FatalEngineError as e:
            log.critical("fatal — stopping engine", extra=log_fields(err=str(e)))
            self._safe_risk_event("FATAL", {"err": str(e)})
            code = EXIT_FATAL
        except Exception as e:
            log.exception("unexpected error — stopping engine")
            self._safe_risk_event("ENGINE_ERROR", {"err": repr(e)[:500]})
            code = EXIT_FATAL
        finally:
            tasks = [watch_task, exec_task, ctx_task]
            for t in tasks:
                t.cancel()
            for t in tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
            self._flush_quotes()
            await self.broker.close()
            if self.lock is not None:
                self.lock.release()
        log.info("engine stopped", extra=log_fields(code=code, **self.stats))
        return code

    def _raise_if_fatal(self, exec_task: asyncio.Task[None]) -> None:
        if self._fatal is not None:
            raise FatalEngineError(str(self._fatal)) from self._fatal
        if exec_task.done() and not exec_task.cancelled() and exec_task.exception():
            raise FatalEngineError(str(exec_task.exception()))

    def _load_positions(self) -> None:
        bal = self.store.load_balance(self.account_id)
        self.positions = {s: p.qty for s, p in bal.positions.items() if p.qty > 0}
        for sym in self.positions:
            stop, take = self.store.latest_entry_levels(self.account_id, sym)
            self.protect[sym] = _Protect(stop, take)

    async def _warm_up(self) -> None:
        """최근 봉으로 지표·전략을 채운다 — DB 봉, 모자라면 백엔드 1분봉 (진행 중인 봉은 쓰지 않는다).

        다음 봉과 이어지지 않으면 누락 감지가 다시 초기화한다. 과거 봉으로 판단·주문하지 않는다.
        """
        for sym in sorted(self.active):
            bars = self._db_bars(sym)
            if len(bars) < self._need_bars and self._candles is not None and self.cfg.bar_interval_s == 60:
                try:
                    fetched = await self._candles(sym)
                except Exception as e:
                    log.warning("candle warm-up failed", extra=log_fields(symbol=sym, err=str(e)[:200]))
                    fetched = []
                current = bucket_start(self.clock.now(), self.cfg.bar_interval_s)
                done = [b for b in fetched if b.start_ts < current]
                if len(done) > len(bars):
                    bars = done[-self._need_bars :]
            self._feed_history(sym, bars)

    @property
    def _warmup(self) -> int:
        return max((s.strategy.warmup_bars for s in self.strategies), default=0)

    @property
    def _need_bars(self) -> int:
        return max(self._warmup, 40)

    def _db_bars(self, sym: str) -> list[Bar]:
        try:
            return list(self.store.recent_bars(sym, self.cfg.bar_interval_s, self._need_bars))
        except Exception:
            log.exception("warm-up read failed", extra=log_fields(symbol=sym))
            return []

    def _feed_history(self, sym: str, bars: list[Bar]) -> None:
        view = PortfolioView(ZERO, ZERO, ZERO)
        for b in bars:
            snap = self.indicators[sym].add(b)
            for slot in self.strategies:
                # 판단은 버린다 — 과거 봉으로 주문하지 않는다
                slot.strategy.on_bar(b, view, MarketView(now=b.start_ts, indicators=snap))

    # ── 시세 ─────────────────────────────────────────────────────────────

    async def _on_quote(self, q: Quote) -> None:
        if isinstance(self.clock, SimClock):
            self.clock.advance_to(q.ts)
        self.stats["quotes"] += 1

        prev = self.quotes.get(q.symbol)
        if q.price <= 0 or q.volume < 0 or (prev is not None and q.ts < prev.ts):
            self.health.data_issues[q.symbol] = "잘못된 시세"
            self._safe_risk_event("DATA_INVALID", {"price": q.price, "ts": q.ts}, symbol=q.symbol)
            return
        self.quotes[q.symbol] = q

        self._quote_buf.append(q)
        if len(self._quote_buf) >= self.cfg.quote_flush_size:
            self._flush_quotes()

        await self._poll_killswitch()
        self._update_day_baseline()

        for agg in self.extra_bars:
            done = agg.add(q)
            if done is not None:
                self._record_bar(done)

        upd = self.bars.add(q)
        if upd is not None:
            await self._on_bar(upd)

        await self._rule_exits(q)

    def _flush_quotes(self) -> None:
        if not self._quote_buf:
            return
        try:
            self.store.record_quotes(self._quote_buf, self.clock.now())
            self._quote_buf.clear()
        except Exception as e:
            self._db_failed("record_quotes", e)
            # 무한히 쌓이지 않게 오래된 것은 버린다 (DB 장애 중엔 어차피 주문이 막힌다)
            del self._quote_buf[: -self.cfg.quote_flush_size * 10]

    def _update_day_baseline(self) -> None:
        today = trade_date(self.clock.now())
        if self._day == today and self._day_start_equity is not None:
            return
        if self._day != today:
            self._day, self._day_start_equity = today, None
        try:
            existing = self.store.get_daily_start_equity(self.account_id, today)
            if existing is None:
                eq = equity(self.store.load_balance(self.account_id), self.quotes)
                if eq is None:
                    return  # 보유 종목 시세가 아직 없다 — 다음 시세에서 다시
                existing = self.store.set_daily_start_equity(self.account_id, today, eq, self.clock.now())
            self._day_start_equity = existing
        except Exception as e:
            self._db_failed("daily baseline", e)

    def _record_bar(self, upd: BarUpdate) -> None:
        try:
            self.store.record_bar(upd.bar)
        except Exception as e:
            self._db_failed("record_bar", e)

    # ── 봉·지표·전략 ─────────────────────────────────────────────────────

    async def _on_bar(self, upd: BarUpdate) -> None:
        bar, sym = upd.bar, upd.bar.symbol
        self.stats["bars"] += 1
        self._record_bar(upd)

        interval = timedelta(seconds=bar.interval_s)
        if self.clock.now() - (bar.start_ts + interval) > interval * 2:
            # 한참 전에 끝난 봉 (시세가 끊겼다가 이어진 경우) — 봉은 다음 체결이 와야 완성된다.
            # 지표·전략 상태만 이어 붙이고, 지난 봉으로 판단·주문하지 않는다.
            self._feed_history(sym, [bar])
            return

        book = self.indicators[sym]
        if upd.missing_before >= self.cfg.max_missing_bars:
            book.reset()
            for slot in self.strategies:
                slot.strategy.reset(sym)
            self.health.data_issues[sym] = f"봉 누락 {upd.missing_before}개"
            self._recovering[sym] = max(self._warmup, 1)
            self._safe_risk_event(
                "DATA_GAP", {"missing": upd.missing_before, "bar": bar.start_ts}, symbol=sym
            )
        elif sym in self._recovering:
            self._recovering[sym] -= 1
            if self._recovering[sym] <= 0:
                del self._recovering[sym]
                self.health.data_issues.pop(sym, None)
        elif self.health.data_issues.get(sym) == "잘못된 시세":
            self.health.data_issues.pop(sym, None)

        snap = book.add(bar)
        self._evaluate_performance()

        try:
            view = self._portfolio_view(sym)
        except Exception as e:
            self._db_failed("portfolio view", e)
            return
        market = MarketView(now=self.clock.now(), indicators=snap, context=self.context.snapshot())
        self._roll_shadow_day()
        for slot in self.strategies:
            slot_view = view
            if slot.shadow:
                slot_view = PortfolioView(self.shadow_pos.get((slot.strategy.id, sym), ZERO), ZERO, ZERO)
            await self._run_strategy(
                slot,
                bar.start_ts,
                bar.start_ts + timedelta(seconds=bar.interval_s),
                sym,
                bar.close,
                slot.strategy.on_bar(bar, slot_view, market),
            )
        await self._weekly_step(sym)
        await self._swing_step(sym)

    async def _run_strategy(
        self, slot: StrategySlot, bar_ts: datetime, bar_end: datetime, sym: str, close: Decimal, d: Decision
    ) -> None:
        strategy = slot.strategy
        try:
            did = self.store.insert_decision(
                ts=self.clock.now(),
                strategy_id=strategy.id,
                symbol=sym,
                bar_ts=bar_ts,
                action=d.action,
                reason=d.reason,
                inputs={**d.inputs, "signal_qty": d.qty},
                detail={
                    "shadow": slot.shadow,
                    "score": d.score,
                    "confidence": d.confidence,
                    "valid_until": d.valid_until,
                    "reasons": list(d.reasons) or None,
                    "invalidation": list(d.invalidation) or None,
                },
            )
            if d.action in ORDER_ACTIONS:
                self.store.insert_signal_performance(
                    did,
                    sym,
                    direction_of(d.action),
                    bar_end,
                    close,
                    horizons_for(bar_end),
                )
        except Exception as e:
            # 판단 기록이 없으면 주문하지 않는다
            self._db_failed("insert_decision", e)
            return
        self.stats["decisions"] += 1
        if d.action not in ORDER_ACTIONS or d.qty is None:
            return
        if d.action == "BUY" and self.controls is not None and not self.controls.enabled(strategy.id):
            # 꺼진 전략은 신규 매수만 하지 않는다. 매도·청산 신호와 규칙 청산은 그대로 간다
            try:
                self.store.update_decision_risk(
                    did, "STRATEGY_OFF", "전략이 꺼져 있다 — 신규 매수 안 함", None
                )
            except Exception as e:
                self._db_failed("strategy off note", e)
            return
        if slot.shadow:
            self._apply_shadow(strategy.id, sym, d.action, d.qty)
            try:
                self.store.update_decision_risk(did, "SHADOW", "그림자 전략 — 주문하지 않음", None)
            except Exception as e:
                self._db_failed("shadow note", e)
            return

        intent = OrderIntent(
            strategy_id=strategy.id,
            symbol=sym,
            side=Side.BUY if d.action == "BUY" else Side.SELL,
            qty=d.qty,
            signal_ts=bar_ts,
        )
        await self._submit(intent, did, d.action)

    async def _submit(self, intent: OrderIntent, decision_id: int | None, action: str) -> str | None:
        try:
            res = await self.gateway.submit(intent, decision_id)
        except FatalEngineError:
            raise
        except Exception as e:
            self._db_failed("submit", e)
            return None
        if res.outcome == "SENT":
            self.stats["orders_sent"] += 1
            if intent.side is Side.SELL:
                self.exits.pending[intent.symbol] = res.client_order_id
        log.info(
            "decision",
            extra=log_fields(
                symbol=intent.symbol,
                action=action,
                strategy=intent.strategy_id,
                outcome=res.outcome,
                detail=res.reason,
                coid=res.client_order_id,
            ),
        )
        return res.outcome

    def _portfolio_view(self, sym: str) -> PortfolioView:
        bal = self.store.load_balance(self.account_id)
        opens = [o for o in self.store.list_open_orders(self.account_id) if o.symbol == sym]
        return PortfolioView(
            position_qty=bal.qty(sym),
            open_buy_qty=sum((o.remaining_qty for o in opens if o.side is Side.BUY), ZERO),
            open_sell_qty=sum((o.remaining_qty for o in opens if o.side is Side.SELL), ZERO),
        )

    def _risk_context(self) -> RiskContext:
        self.killswitch.refresh(force=True)
        today = trade_date(self.clock.now())
        atr = {s: b.last.atr14 for s, b in self.indicators.items() if b.last is not None and b.last.atr14}
        return RiskContext(
            now=self.clock.now(),
            halted=self.killswitch.halted,
            health=self.health,
            balance=self.store.load_balance(self.account_id),
            open_orders=self.store.list_open_orders(self.account_id),
            quotes=dict(self.quotes),
            day_start_equity=self._day_start_equity if self._day == today else None,
            atr=atr,
        )

    # ── 그림자 가상 보유 ─────────────────────────────────────────────────

    def _apply_shadow(self, strategy_id: str, sym: str, action: str, qty: Decimal) -> None:
        key = (strategy_id, sym)
        cur = self.shadow_pos.get(key, ZERO)
        cur = cur + qty if action == "BUY" else cur - qty
        if cur > 0:
            self.shadow_pos[key] = cur
        else:
            self.shadow_pos.pop(key, None)

    def _roll_shadow_day(self) -> None:
        today = trade_date(self.clock.now())
        if self._shadow_day != today:
            self._shadow_day = today
            self.shadow_pos.clear()

    def _restore_shadow_positions(self) -> None:
        """재시작 시 오늘 기록된 그림자 신호를 다시 적용해 가상 보유를 되살린다."""
        ids = [s.strategy.id for s in self.strategies if s.shadow]
        if not ids:
            return
        now = self.clock.now()
        self._shadow_day = trade_date(now)
        try:
            rows = self.store.shadow_signals_since(ids, day_start(self._shadow_day))
        except Exception:
            log.exception("shadow restore failed — 그림자 가상 보유를 비운 채로 시작한다")
            return
        for strategy_id, sym, action, qty in rows:
            if qty is not None and qty > 0:
                self._apply_shadow(strategy_id, sym, action, qty)

    # ── 주간 목표 비중 ───────────────────────────────────────────────────

    # ── 4시간봉 그림자 (T2) ─────────────────────────────────────────────

    @staticmethod
    def _last_closed_4h(now: datetime) -> datetime:
        """지금 시각 직전에 끝난 4시간봉의 시작 (UTC 4시간 경계 = KST 01·05·09·13·17·21시)."""
        return bucket_start(now, 4 * 3600) - FOUR_HOURS

    async def _swing_step(self, sym: str) -> None:
        """방금 끝난 4시간봉을 아직 판단하지 않은 그림자 전략이 있으면 판단해 기록한다 (주문 없음)."""
        if not self.swing or self._four_hour is None:
            return
        now = self.clock.now()
        bar_start = self._last_closed_4h(now)
        todo: list[SwingSlot] = []
        for s in self.swing:
            key = (s.strategy.id, sym)
            if self._swing_done.get(key) == bar_start or now < self._swing_retry.get(key, now):
                continue
            try:
                exists = self.store.decision_exists(s.strategy.id, sym, bar_start)
            except Exception as e:
                log.warning("swing decision lookup failed", extra=log_fields(symbol=sym, err=str(e)[:200]))
                self._swing_retry[key] = now + SWING_WAIT
                continue
            if exists:  # 재시작 — 이 봉은 이미 기록했다
                self._swing_done[key] = bar_start
                continue
            todo.append(s)
        if not todo:
            return
        bars = await self._swing_bars(sym, bar_start)
        closes = self._swing_closes(sym, bar_start, bars, todo, now)
        if closes is None:
            return
        for s in todo:
            self._swing_decide(s, sym, bar_start, closes, now)

    async def _swing_bars(self, sym: str, bar_start: datetime) -> list[Bar] | None:
        cached = self._swing_cache.get(sym)
        if cached is not None and cached[0] == bar_start:
            return cached[1]
        assert self._four_hour is not None
        need = max(s.strategy.need_bars for s in self.swing)
        try:
            bars = await self._four_hour(sym, need)
        except Exception as e:
            log.warning("4h candles failed", extra=log_fields(symbol=sym, err=str(e)[:200]))
            return None
        # 진행 중인 봉(방금 끝난 봉 뒤)은 버린다. 방금 끝난 봉이 아직 없으면 캐시하지 않는다
        done = [b for b in bars if b.start_ts <= bar_start]
        if done and done[-1].start_ts == bar_start:
            self._swing_cache[sym] = (bar_start, done)
        return done

    def _swing_closes(
        self, sym: str, bar_start: datetime, bars: list[Bar] | None, todo: list[SwingSlot], now: datetime
    ) -> list[Decimal] | None:
        def retry(after: timedelta) -> None:
            for s in todo:
                self._swing_retry[(s.strategy.id, sym)] = now + after

        if not bars or bars[-1].start_ts != bar_start:
            retry(SWING_WAIT)  # 받기 실패 또는 방금 끝난 봉이 아직 안 올라왔다
            return None
        need = max(s.strategy.need_bars for s in todo)
        tail = bars[-need:]
        gaps = [a.start_ts for a, b in itertools.pairwise(tail) if b.start_ts - a.start_ts != FOUR_HOURS]
        if gaps:
            # 4시간봉이 이어지지 않는다 — 판단하지 않고 다시 받는다
            if (sym, bar_start) not in self._swing_gap_noted:
                self._swing_gap_noted.add((sym, bar_start))
                self._safe_risk_event(
                    "DATA_GAP", {"four_hour": "4시간봉이 이어지지 않는다", "after": gaps[-1]}, symbol=sym
                )
            self._swing_cache.pop(sym, None)
            retry(SWING_GAP_RETRY)
            return None
        return [b.close for b in tail]

    def _swing_decide(
        self, s: SwingSlot, sym: str, bar_start: datetime, closes: list[Decimal], now: datetime
    ) -> None:
        key = (s.strategy.id, sym)
        t = s.strategy.target(closes)
        delay = now - (bar_start + FOUR_HOURS)
        inputs: dict[str, object] = {
            **t.inputs,
            "bar_start": bar_start,
            "delay_minutes": int(delay.total_seconds() // 60),
        }
        action = "HOLD" if t.weight is not None and t.weight > 0 else "WAIT"
        try:
            did = self.store.insert_decision(
                ts=now,
                strategy_id=s.strategy.id,
                symbol=sym,
                bar_ts=bar_start,
                action=action,
                reason=t.reason[:255],
                inputs=inputs,
                detail={"shadow": True},
            )
            self.store.update_decision_risk(did, "SHADOW", "그림자 전략 — 4시간 목표 비중만 기록", None)
        except Exception as e:
            self._db_failed("swing decision", e)
            self._swing_retry[key] = now + SWING_WAIT
            return
        self.stats["decisions"] += 1
        self._swing_done[key] = bar_start

    async def _weekly_step(self, sym: str) -> None:
        """이번 주 판단이 안 끝난 주간 전략이 있으면 판단하고, 주문 전략이면 종목 칸을 목표 비중에 맞춘다."""
        if not self.weekly or self._daily is None:
            return
        now = self.clock.now()
        monday = week_monday(trade_date(now))
        todo = [
            w
            for w in self.weekly
            if self._weekly_done.get((w.strategy.id, sym)) != monday
            and now >= self._weekly_retry.get((w.strategy.id, sym), now)
        ]
        if not todo:
            return
        bars = await self._daily_bars(sym, monday)
        if bars is None:
            for w in todo:
                self._weekly_retry[(w.strategy.id, sym)] = now + WEEKLY_RETRY
            return
        for w in todo:
            await self._weekly_decide(w, sym, monday, bars)

    async def _daily_bars(self, sym: str, monday: date) -> list[Bar] | None:
        cached = self._daily_cache.get(sym)
        if cached is not None and cached[0] == monday:
            return cached[1]
        assert self._daily is not None
        need = max(w.strategy.need_days for w in self.weekly)
        try:
            bars = await self._daily(sym, need)
        except Exception as e:
            log.warning("daily candles failed", extra=log_fields(symbol=sym, err=str(e)[:200]))
            return None
        # 판단일 봉이 아직 없으면(백엔드 지연) 캐시하지 않고 다음에 다시 받는다
        if any(b.start_ts == day_start(decision_day(monday)) for b in bars):
            self._daily_cache[sym] = (monday, bars)
        return bars

    async def _weekly_decide(self, w: WeeklySlot, sym: str, monday: date, bars: list[Bar]) -> None:
        strategy = w.strategy
        key = (strategy.id, sym)
        now = self.clock.now()
        signal_ts = day_start(monday)
        delay = now - signal_ts
        closes, why = daily_closes(bars, monday, strategy.need_days)
        if closes is None:
            # 일봉이 이어지지 않거나 판단일 봉이 없다 — 판단·주문하지 않고 다시 받는다
            if (sym, monday) not in self._daily_gap_noted:
                self._daily_gap_noted.add((sym, monday))
                self._safe_risk_event("DATA_GAP", {"daily": why, "week": monday.isoformat()}, symbol=sym)
            self._daily_cache.pop(sym, None)
            self._weekly_retry[key] = now + WEEKLY_RETRY
            return
        t = strategy.target(closes)
        inputs: dict[str, object] = {
            **t.inputs,
            "decision_day": decision_day(monday).isoformat(),
            "week": monday.isoformat(),
            "delay_minutes": int(delay.total_seconds() // 60),
            "late": delay > WEEKLY_LATE,
        }
        bar_ts = day_start(decision_day(monday))
        detail = {"shadow": w.shadow}
        if w.shadow or t.weight is None:
            action = "WAIT" if t.weight is None else "HOLD"
            try:
                did = self.store.insert_decision(
                    ts=now,
                    strategy_id=strategy.id,
                    symbol=sym,
                    bar_ts=bar_ts,
                    action=action,
                    reason=t.reason[:255],
                    inputs=inputs,
                    detail=detail,
                )
                if w.shadow:
                    self.store.update_decision_risk(did, "SHADOW", "그림자 전략 — 목표 비중만 기록", None)
            except Exception as e:
                self._db_failed("weekly decision", e)
                self._weekly_retry[key] = now + WEEKLY_RETRY
                return
            self.stats["decisions"] += 1
            self._weekly_done[key] = monday
            return

        # ── 주문 전략: 종목 칸을 목표 비중에 맞춘다 ──
        q = self.quotes.get(sym)
        try:
            bal = self.store.load_balance(self.account_id)
            opens = [o for o in self.store.list_open_orders(self.account_id) if o.symbol == sym]
        except Exception as e:
            self._db_failed("weekly balance", e)
            self._weekly_retry[key] = now + WEEKLY_RETRY
            return
        eq = equity(bal, self.quotes)
        if q is None or eq is None or opens:
            # 시세·평가금액이 아직 없거나 이 종목 미체결 주문이 있다 — 기다렸다 다시
            self._weekly_retry[key] = now + WEEKLY_RETRY
            return
        lim = self.risk.limits
        slip = lim.slippage_bps / Decimal(10000)
        p = plan(
            target=t.weight,
            held=bal.qty(sym),
            price=q.price,
            buy_ref=(q.ask or q.price) * (1 + slip),
            equity=eq,
            allocation=Decimal(1) / len(self.cfg.symbols),
            commission_buy=lim.commission_rate_buy,
            band=BAND,
        )
        inputs.update(
            current_weight=p.current_weight.quantize(Decimal("0.0001")),
            slot_value=p.slot_value.quantize(Decimal("0.0001")),
            equity=eq,
            price=q.price,
        )
        try:
            did = self.store.insert_decision(
                ts=now,
                strategy_id=strategy.id,
                symbol=sym,
                bar_ts=bar_ts,
                action=p.action,
                reason=f"{t.reason}; {p.reason}"[:255],
                inputs={**inputs, "signal_qty": p.qty},
                detail=detail,
            )
        except Exception as e:
            # 판단 기록이 없으면 주문하지 않는다
            self._db_failed("weekly decision", e)
            self._weekly_retry[key] = now + WEEKLY_RETRY
            return
        self.stats["decisions"] += 1
        if p.action == "HOLD" or p.qty is None:
            self._weekly_done[key] = monday
            return
        if p.action == "BUY" and self.controls is not None and not self.controls.enabled(strategy.id):
            # 꺼진 전략은 신규 매수만 안 한다 — 켜지면 이번 주 안에 다시 본다
            try:
                self.store.update_decision_risk(
                    did, "STRATEGY_OFF", "전략이 꺼져 있다 — 신규 매수 안 함", None
                )
            except Exception as e:
                self._db_failed("strategy off note", e)
            self._weekly_retry[key] = now + WEEKLY_RETRY
            return
        outcome = await self._submit(
            OrderIntent(
                strategy_id=strategy.id,
                symbol=sym,
                side=Side.BUY if p.action == "BUY" else Side.SELL,
                qty=p.qty,
                signal_ts=signal_ts,
                rebalance=True,
            ),
            did,
            p.action,
        )
        if outcome in ("SENT", "DUPLICATE", "BROKER_REJECTED", "BROKER_ERROR"):
            # 주문 기록이 생겼다 — 같은 주문 ID 로는 다시 나가지 않으므로 이번 주는 끝
            self._weekly_done[key] = monday
        else:
            self._weekly_retry[key] = now + WEEKLY_RETRY

    # ── 규칙 청산 (손절·목표가) ───────────────────────────────────────────

    async def _rule_exits(self, q: Quote) -> None:
        sym = q.symbol
        held = self.positions.get(sym, ZERO)
        if held <= 0 or sym in self.exits.pending:
            return
        if held * q.price < MIN_ORDER_VALUE:
            return  # 먼지 잔량 — 최소 주문 금액 미만이라 거래소에서 팔 수 없다 (위험 관리도 거부한다)
        reason = None
        strategy_id = RISK_EXIT_ID
        p = self.protect.get(sym)
        if p is not None and p.stop is not None and q.price <= p.stop:
            reason = f"손절가 {p.stop} 도달 ({q.price})"
        elif p is not None and p.take is not None and q.price >= p.take:
            reason = f"목표가 {p.take} 도달 ({q.price})"
        if reason is None:
            return

        signal_ts = bucket_start(q.ts, 60)
        try:
            did = self.store.insert_decision(
                ts=self.clock.now(),
                strategy_id=strategy_id,
                symbol=sym,
                bar_ts=signal_ts,
                action="EXIT",
                reason=reason,
                inputs={"price": q.price, "held": held},
            )
        except Exception as e:
            self._db_failed("insert_decision", e)
            return
        self.stats["exits"] += 1
        outcome = await self._submit(
            OrderIntent(strategy_id=strategy_id, symbol=sym, side=Side.SELL, qty=held, signal_ts=signal_ts),
            did,
            "EXIT",
        )
        if outcome == "DUPLICATE":
            # 이번 분에 이미 낸 청산이 있다 — 체결·취소 이벤트를 기다린다
            self.exits.pending.setdefault(sym, "duplicate")

    # ── 신호 성과 ────────────────────────────────────────────────────────

    def _evaluate_performance(self) -> None:
        # 만기 시각까지의 봉이 다 완성됐는지 보려면 한 봉 간격만큼 여유를 둔다
        cutoff = self.clock.now() - timedelta(seconds=self.cfg.bar_interval_s)
        try:
            for row in self.store.due_performance(cutoff):
                bars = self.store.bars_between(
                    row["symbol"], self.cfg.bar_interval_s, row["signal_ts"], row["due_ts"]
                )
                self.store.complete_performance(
                    row["id"], evaluate(row["ref_price"], int(row["direction"]), bars), self.clock.now()
                )
        except Exception as e:
            self._db_failed("performance", e)

    # ── 체결 ─────────────────────────────────────────────────────────────

    async def _execution_loop(self) -> None:
        async for ev in self.broker.subscribe_executions():
            try:
                self._apply_execution(ev)
            except Exception as e:
                self._fatal = e
                log.critical("execution record failed", extra=log_fields(coid=ev.client_order_id, err=str(e)))
                raise

    def _apply_execution(self, ev: ExecutionEvent) -> None:
        now = self.clock.now()
        sym = ev.order.symbol
        if ev.kind is ExecKind.FILL:
            assert ev.fill is not None
            if self.store.apply_fill(self.account_id, ev.fill, ev.order.status, now):
                self.stats["fills"] += 1
                sign = 1 if ev.fill.side is Side.BUY else -1
                self.positions[sym] = self.positions.get(sym, ZERO) + sign * ev.fill.qty
                if self.positions[sym] <= 0:
                    self.positions.pop(sym, None)
                    self.protect.pop(sym, None)
                    self.exits.pending.pop(sym, None)
                elif ev.fill.side is Side.BUY:
                    stop, take = self.store.latest_entry_levels(self.account_id, sym)
                    self.protect[sym] = _Protect(stop, take)
                log.info(
                    "fill",
                    extra=log_fields(
                        coid=ev.client_order_id,
                        side=ev.fill.side,
                        qty=ev.fill.qty,
                        price=ev.fill.price,
                        status=ev.order.status,
                    ),
                )
        else:
            self.store.update_order(
                ev.order, ev.kind.value, now, {"reason": ev.reason} if ev.reason else None
            )
        # 청산 주문이 체결 없이 끝나면 다시 청산을 시도할 수 있게 한다
        if not ev.order.status.is_open and self.exits.pending.get(sym) == ev.client_order_id:
            self.exits.pending.pop(sym, None)

    # ── 감시·킬스위치 ────────────────────────────────────────────────────

    async def _watch_loop(self) -> None:
        while True:
            await asyncio.sleep(self.cfg.health_check_s)
            if self.lock is not None and not await asyncio.to_thread(self.lock.still_held):
                self._fatal = FatalEngineError("단일 인스턴스 락을 잃었다 (DB 연결 끊김)")
                log.critical("instance lock lost")
                return
            try:
                self.store.ping()
                if not self.health.db_ok:
                    log.warning("db recovered")
                    self.health.mark_db_ok()
            except Exception as e:
                self._db_failed("ping", e)
            await self._poll_killswitch()
            self._poll_controls()
            self._heartbeat()

    async def _poll_killswitch(self) -> None:
        self.killswitch.refresh()
        if self.killswitch.halted and not self._halt_handled:
            self._halt_handled = True
            await self.cancel_all_open(f"killswitch: {self.killswitch.reason}")
        elif not self.killswitch.halted:
            self._halt_handled = False

    async def cancel_all_open(self, reason: str) -> None:
        """미체결 주문 일괄 취소. 실패한 건은 위험 이벤트로 남기고 킬스위치는 유지된다."""
        try:
            opens = self.store.list_open_orders(self.account_id)
        except Exception as e:
            self._db_failed("list_open_orders", e)
            self._halt_handled = False  # 다음 감시 주기에 다시 시도
            return
        for o in opens:
            try:
                if o.status is OrderStatus.PENDING_NEW:
                    try:
                        await self.broker.get_order(o.client_order_id)
                    except OrderNotFound:
                        self.store.update_order(
                            replace(o, status=OrderStatus.CANCELED, reject_reason="halt before send"),
                            "HALT_CANCELED",
                            self.clock.now(),
                        )
                        continue
                await self.broker.cancel_order(o.client_order_id)
            except Exception as e:  # BrokerError 포함 — 한 건 실패가 나머지 취소를 막지 않게
                self._safe_risk_event(
                    "CANCEL_FAILED",
                    {"err": str(e)[:200], "reason": reason},
                    symbol=o.symbol,
                    coid=o.client_order_id,
                )
        log.warning("cancel-all done", extra=log_fields(count=len(opens), reason=reason))

    # ── 화면 제어·상태 신호 ──────────────────────────────────────────────

    def _poll_controls(self, *, force: bool = False) -> None:
        if self.controls is None:
            return
        change = self.controls.poll(self.clock.now(), force=force)
        if change is not None:
            self.apply_settings(change)

    def apply_settings(self, change: SettingsChange) -> None:
        """검증을 통과한 새 설정을 다음 판단·체결부터 적용한다."""
        assert self.controls is not None
        s = change.settings
        self.risk.limits = risk_limits(s)
        if isinstance(self.broker, PaperBroker):
            self.broker.update_costs(fee_schedule(s), s.slippage_bps, s.participation_rate)
        for slot in self.strategies:
            if hasattr(slot.strategy, "order_value"):
                slot.strategy.order_value = s.strategy_order_value
        self.controls.applied(change, self.clock.now())

    def _heartbeat(self) -> None:
        now = self.clock.now()
        slots: list[StrategySlot | WeeklySlot] = [*self.strategies, *self.weekly]
        value: dict[str, object] = {
            "at": now.isoformat(),
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "mode": self.info.get("mode", "paper"),
            "feed": self.info.get("feed"),
            "db_ok": self.health.db_ok,
            "halted": self.killswitch.halted,
            "data_issues": dict(self.health.data_issues),
            "last_quote_at": {s: q.ts.isoformat() for s, q in self.quotes.items()},
            "strategies": {
                slot.strategy.id: {
                    "shadow": slot.shadow,
                    "enabled": self.controls.enabled(slot.strategy.id) if self.controls else True,
                }
                for slot in slots
            },
            "stats": dict(self.stats),
        }
        try:
            self.store.set_engine_state(HEARTBEAT_KEY, value, now, "engine")
        except Exception as e:
            self._db_failed("heartbeat", e)

    # ── 공통 ─────────────────────────────────────────────────────────────

    def _db_failed(self, where: str, e: Exception) -> None:
        if self.health.db_ok:
            log.error("db failure — new orders blocked", extra=log_fields(where=where, err=str(e)[:200]))
        self.health.mark_db_failure(f"{where}: {e}"[:200])

    def _safe_risk_event(
        self, kind: str, detail: dict[str, object], *, symbol: str | None = None, coid: str | None = None
    ) -> None:
        try:
            self.store.record_risk_event(
                kind, self.clock.now(), symbol=symbol, client_order_id=coid, detail=detail
            )
        except Exception as e:
            self._db_failed("record_risk_event", e)
