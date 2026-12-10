"""3b 변동성 타깃 그림자 기록 — 코스피200 ETF(069500) 비중을 최근 변동성에 반비례로 50~100% (2026-12-10 사용자 결정).

검증(`trader swing voltarget`, 2026-12-01)에서 미리 정한 기준을 통과한 규칙을 앞으로의 실제 기간으로 확인한다. **주문하지 않는다.**
규칙은 검증 때 고정한 그대로다 (`swing/voltarget.py` 와 같은 결과 — 테스트로 확인):
- σ20 = 최근 20거래일 일간 수익률 표준편차(표본) × √252, σ* = 그날까지 252거래일 σ20 평균
- 목표 비중 = clip(σ* / σ20, 50%, 100%), 나머지 현금 (이자 0)
- 매주 마지막 거래일 종가로 계산 → 다음 거래일 시가에 조정. 지금 비중(가격 변동 반영)과 10%p 미만 차이면 그대로
- 비용: 바꾼 금액 × (수수료 + 슬리피지), 거래세 0 (주식형 ETF). 수수료·슬리피지는 엔진 운영 설정

기록 방식
- 평일 KST 20:30 이후 하루 한 번 (시장 폭 기록과 같은 시각). 일봉 3페이지(약 600거래일)를 받아 **매번 처음부터 다시 계산**한다
  — 재시작하거나 하루 빠져도 결과가 같다. 그 주의 마지막 봉은 금요일 실행(또는 다음 주 실행) 때 주말로 본다
- 시작 = 약 1년 전 첫 주말 판단 (그 전 1년은 σ* 계산에 쓴다). 그림자 기록 시작일(첫 실행일) 전은 "참고: 이미 본 기간"
- 결과: engine_state `voltarget`, 새 조정 결정이 나오면 risk_events `VOLTARGET_REBALANCE`
- 주문·위험 관리 경로와 분리. 실패하면 로그만 남기고 30분 뒤 다시 (매매 영향 없음). 계산은 Decimal (엔진 이미지에 numpy 없음)
"""

from __future__ import annotations

import logging
import time as _time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from trader.clock import kst_trade_date, to_kst
from trader.marketdata.stocksim_client import StockSimClient, StockSimError, parse_ts
from trader.storage.store import TradingStore

log = logging.getLogger(__name__)

VOLTARGET_KEY = "voltarget"
SYMBOL = "069500"
RUN_AFTER = time(20, 30)  # KST — 일봉이 확정된 뒤 (시장 폭 기록과 같다)
VOL_DAYS = 20
TARGET_DAYS = 252
W_MIN, W_MAX = Decimal("0.5"), Decimal(1)
BAND = Decimal("0.10")
ANNUAL = Decimal(252)
PAGES = 3  # 200일 × 3 — σ* 에 1년 + 참고 기간 1년
REFERENCE_DAYS = 365
RETRY_SECONDS = 1800.0
ZERO, ONE = Decimal(0), Decimal(1)
Q6 = Decimal("0.000001")


@dataclass(frozen=True, slots=True)
class DayBar:
    day: date  # KST 거래일
    open: Decimal
    close: Decimal


@dataclass(frozen=True, slots=True)
class Costs:
    buy: Decimal  # 매수 수수료율 + 슬리피지
    sell: Decimal  # 매도 수수료율 + 거래세(0) + 슬리피지


def parse_day_bars(candles: Iterable[dict[str, Any]]) -> list[DayBar]:
    """백엔드 일봉 → 날짜순. 형식이 틀린 봉·거래량 0(거래정지)인 날은 뺀다."""
    out: dict[date, DayBar] = {}
    for c in candles:
        try:
            day = kst_trade_date(parse_ts(c["time"]))
            o, cl, v = Decimal(str(c["open"])), Decimal(str(c["close"])), Decimal(str(c["volume"]))
        except (StockSimError, KeyError, InvalidOperation, TypeError):
            continue
        if o > 0 and cl > 0 and v > 0:
            out[day] = DayBar(day, o, cl)
    return [out[k] for k in sorted(out)]


def realized_vol(closes: Sequence[Decimal], n: int = VOL_DAYS) -> list[Decimal | None]:
    """i 번째 = i 날 종가까지 최근 n 개 일간 수익률의 연환산 표본 표준편차 (모자라면 None)."""
    out: list[Decimal | None] = [None] * len(closes)
    rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    for i in range(n, len(closes)):
        w = rets[i - n : i]
        mean = sum(w, ZERO) / n
        var = sum(((r - mean) ** 2 for r in w), ZERO) / (n - 1)
        out[i] = var.sqrt() * ANNUAL.sqrt()
    return out


def target_weights(closes: Sequence[Decimal]) -> list[Decimal | None]:
    """그날 종가 기준 목표 비중 clip(σ*/σ20, 50%, 100%). 계산할 수 없으면 None."""
    vol = realized_vol(closes)
    out: list[Decimal | None] = [None] * len(closes)
    valid = [i for i, v in enumerate(vol) if v is not None]
    if len(valid) < TARGET_DAYS:
        return out
    first = valid[0]
    for i in range(first + TARGET_DAYS - 1, len(closes)):
        window = vol[i - TARGET_DAYS + 1 : i + 1]
        v = vol[i]
        if v is None or v <= 0 or any(x is None for x in window):
            continue
        star = sum((x for x in window if x is not None), ZERO) / TARGET_DAYS
        out[i] = min(max(star / v, W_MIN), W_MAX)
    return out


def week_ends(days: Sequence[date], now: datetime | None = None) -> list[bool]:
    """그 주의 마지막 거래일 (다음 거래일과 ISO 주가 다르다).

    마지막 봉은 다음 봉이 없다 — now(KST)가 같은 주 금요일 이후이거나 다음 주면 주말로 본다 (now 가 없으면 아니다, 검증과 같다).
    """
    out = [days[i].isocalendar()[:2] != days[i + 1].isocalendar()[:2] for i in range(len(days) - 1)]
    if days:
        last = False
        if now is not None:
            k = to_kst(now).date()
            last = k.isocalendar()[:2] != days[-1].isocalendar()[:2] or k.weekday() >= 4
        out.append(last)
    return out


@dataclass(frozen=True, slots=True)
class Point:
    day: date
    weight: Decimal  # 종가 기준 ETF 비중
    value: Decimal  # 그림자 계좌 가치 (시작 1)
    hold: Decimal  # ETF 단순 보유 가치 (시작 1)


@dataclass(frozen=True, slots=True)
class Rebalance:
    decided: date  # 판단한 주말 거래일
    applied: date | None  # 조정한 날 (다음 거래일 시가). 아직이면 None
    before: Decimal  # 판단 시점 비중
    target: Decimal


@dataclass(frozen=True, slots=True)
class Simulation:
    points: list[Point]
    rebalances: list[Rebalance]
    pending: Rebalance | None  # 마지막 주말 판단 — 다음 거래일 시가에 조정할 예정
    trades: int


def simulate(
    bars: Sequence[DayBar], costs: Costs, *, start_after: date | None = None, now: datetime | None = None
) -> Simulation | None:
    """첫 목표 비중이 나온 주말(start_after 이후) 다음 날 시가에 시작한다. 검증의 `swing.voltarget.simulate` 와 같은 계산."""
    w_tgt = target_weights([b.close for b in bars])
    ends = week_ends([b.day for b in bars], now)
    start = next(
        (
            i
            for i in range(len(bars) - 1)
            if ends[i] and w_tgt[i] is not None and (start_after is None or bars[i].day >= start_after)
        ),
        None,
    )
    if start is None:
        return None
    first = w_tgt[start]
    assert first is not None
    units, cash = ZERO, ONE
    pending: Rebalance | None = Rebalance(bars[start].day, None, ZERO, first)
    hold_units = ONE / (bars[start + 1].open * (1 + costs.buy))
    points: list[Point] = []
    done: list[Rebalance] = []
    trades = 0
    for k in range(start + 1, len(bars)):
        o, c = bars[k].open, bars[k].close
        if pending is not None:
            value = units * o + cash
            delta = pending.target * value - units * o
            if delta > 0:
                delta = min(delta, cash / (1 + costs.buy))  # 현금보다 많이 사지 않는다
                units += delta / o
                cash -= delta * (1 + costs.buy)
            elif delta < 0:
                units += delta / o
                cash += -delta * (1 - costs.sell)
            trades += 1
            done.append(Rebalance(pending.decided, bars[k].day, pending.before, pending.target))
            pending = None
        value = units * c + cash
        weight = units * c / value if value > 0 else ZERO
        points.append(Point(bars[k].day, weight, value, hold_units * c))
        t = w_tgt[k]
        if ends[k] and t is not None and abs(t - weight) >= BAND:
            pending = Rebalance(bars[k].day, None, weight, t)
    return Simulation(points, done, pending, trades)


def max_drawdown(values: Sequence[Decimal]) -> Decimal:
    peak, mdd = ZERO, ZERO
    for v in values:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1)
    return mdd


def _f(v: Decimal | None, q: Decimal = Q6) -> str | None:
    return None if v is None else format(v.quantize(q), "f")


def period_stats(points: Sequence[Point], trades: int) -> dict[str, Any] | None:
    """구간 첫날 종가 대비 마지막 날 종가 — 그림자·단순 보유 수익, 최대 낙폭."""
    if len(points) < 2:
        return None
    v0, h0 = points[0].value, points[0].hold
    return {
        "from": points[0].day.isoformat(),
        "to": points[-1].day.isoformat(),
        "return": _f(points[-1].value / v0 - 1),
        "hold_return": _f(points[-1].hold / h0 - 1),
        "mdd": _f(max_drawdown([p.value for p in points])),
        "hold_mdd": _f(max_drawdown([p.hold for p in points])),
        "avg_weight": _f(sum((p.weight for p in points), ZERO) / len(points), Decimal("0.0001")),
        "trades": trades,
    }


def build_doc(
    bars: Sequence[DayBar], costs: Costs, now: datetime, started: date
) -> tuple[dict[str, Any], Rebalance | None] | None:
    """engine_state `voltarget` 문서와 지금 걸린 조정 예정. 기록이 모자라면 None."""
    if not bars:
        return None
    sim = simulate(bars, costs, start_after=bars[-1].day - timedelta(days=REFERENCE_DAYS), now=now)
    if sim is None or not sim.points:
        return None
    closes = [b.close for b in bars]
    vols_all = realized_vol(closes)
    vol, tgt = vols_all[-1], target_weights(closes)[-1]
    recent = [v for v in vols_all[-TARGET_DAYS:] if v is not None]
    star = sum(recent, ZERO) / TARGET_DAYS if len(recent) == TARGET_DAYS else None
    ref = [p for p in sim.points if p.day <= started]
    live = [p for p in sim.points if p.day >= started]

    def trades_in(pts: list[Point]) -> int:
        if not pts:
            return 0
        return sum(
            1 for r in sim.rebalances if r.applied is not None and pts[0].day < r.applied <= pts[-1].day
        )

    last = sim.points[-1]
    doc = {
        "symbol": SYMBOL,
        "checked": kst_trade_date(now).isoformat(),
        "at": now.isoformat(),
        "started": started.isoformat(),
        "data_through": bars[-1].day.isoformat(),
        "rule": {
            "vol_days": VOL_DAYS,
            "target_days": TARGET_DAYS,
            "min_weight": _f(W_MIN, Decimal("0.01")),
            "max_weight": _f(W_MAX, Decimal("0.01")),
            "band": _f(BAND, Decimal("0.01")),
            "buy_cost": _f(costs.buy, Decimal("0.00000001")),
            "sell_cost": _f(costs.sell, Decimal("0.00000001")),
        },
        "latest": {
            "date": bars[-1].day.isoformat(),
            "vol20": _f(vol),
            "vol_star": _f(star),
            "target": _f(tgt, Decimal("0.0001")),
            "weight": _f(last.weight, Decimal("0.0001")),
            "week_end": week_ends([b.day for b in bars], now)[-1],
        },
        "pending": None
        if sim.pending is None
        else {
            "decided": sim.pending.decided.isoformat(),
            "before": _f(sim.pending.before, Decimal("0.0001")),
            "target": _f(sim.pending.target, Decimal("0.0001")),
        },
        "rebalances": [
            {
                "decided": r.decided.isoformat(),
                "applied": None if r.applied is None else r.applied.isoformat(),
                "before": _f(r.before, Decimal("0.0001")),
                "target": _f(r.target, Decimal("0.0001")),
            }
            for r in sim.rebalances
        ],
        "series": [
            {
                "date": p.day.isoformat(),
                "weight": _f(p.weight, Decimal("0.0001")),
                "value": _f(p.value),
                "hold": _f(p.hold),
            }
            for p in sim.points
        ],
        "stats": {
            "reference": period_stats(ref, trades_in(ref)),
            "live": period_stats(live, trades_in(live)),
        },
    }
    return doc, sim.pending


class VolTargetRecorder:
    """엔진 감시 루프가 due() 를 보고 run() 을 별도 작업으로 띄운다. 같은 날은 한 번만."""

    def __init__(
        self, store: TradingStore, client: StockSimClient, costs: Callable[[], Costs] | None = None
    ) -> None:
        self.store = store
        self.client = client
        # 엔진이 운영 설정(수수료·슬리피지)에서 읽어 넣는다 — 설정이 바뀌면 다음 계산부터 따른다
        self.costs: Callable[[], Costs] | None = costs
        self.running = False
        self._next_try = 0.0
        try:
            self.doc: dict[str, Any] = store.get_engine_state(VOLTARGET_KEY) or {}
        except Exception as e:
            log.warning("voltarget read failed", extra={"fields": {"err": str(e)[:200]}})
            self.doc = {}

    def due(self, now: datetime) -> bool:
        k = to_kst(now)
        return (
            not self.running
            and k.weekday() < 5
            and k.time() >= RUN_AFTER
            and self.doc.get("checked") != k.date().isoformat()
            and _time.monotonic() >= self._next_try
        )

    async def run(self, now: datetime) -> dict[str, Any] | None:
        """오늘 기록을 남긴다. 어떤 실패도 밖으로 던지지 않는다 (매매와 무관)."""
        self.running = True
        try:
            return await self._run(now)
        except Exception as e:  # 그림자 기록이 엔진을 멈추면 안 된다
            self._next_try = _time.monotonic() + RETRY_SECONDS
            log.warning("voltarget failed — 30분 뒤 다시", extra={"fields": {"err": repr(e)[:200]}})
            return None
        finally:
            self.running = False

    async def _fetch(self) -> list[DayBar]:
        candles: list[dict[str, Any]] = []
        before: str | None = None
        for _ in range(PAGES):
            page, before = await self.client.history(SYMBOL, before, interval="1d")
            candles.extend(page)
            if not before:
                break
        return parse_day_bars(candles)

    async def _run(self, now: datetime) -> dict[str, Any] | None:
        bars = await self._fetch()
        started_raw = self.doc.get("started")
        started = date.fromisoformat(started_raw) if isinstance(started_raw, str) else kst_trade_date(now)
        if self.costs is None:
            raise RuntimeError("비용 설정이 연결되지 않았다")
        built = build_doc(bars, self.costs(), now, started)
        if built is None:
            self._next_try = _time.monotonic() + RETRY_SECONDS
            log.warning("voltarget skipped — 일봉 기록이 모자라다", extra={"fields": {"bars": len(bars)}})
            return None
        doc, pending = built
        prev_pending = (self.doc.get("pending") or {}).get("decided")
        self.doc = doc
        try:
            self.store.set_engine_state(VOLTARGET_KEY, doc, now, "engine")
        except Exception as e:
            log.warning("voltarget write failed", extra={"fields": {"err": str(e)[:200]}})
        log.warning("voltarget recorded", extra={"fields": {**doc["latest"], "pending": doc["pending"]}})
        if pending is not None and pending.decided.isoformat() != prev_pending:
            try:
                self.store.record_risk_event(
                    "VOLTARGET_REBALANCE",
                    now,
                    symbol=SYMBOL,
                    detail={
                        "decided": pending.decided.isoformat(),
                        "before": _f(pending.before, Decimal("0.0001")),
                        "target": _f(pending.target, Decimal("0.0001")),
                        "vol20": doc["latest"]["vol20"],
                        "vol_star": doc["latest"]["vol_star"],
                    },
                )
            except Exception as e:
                log.warning("risk event write failed", extra={"fields": {"err": str(e)[:200]}})
        return doc

    async def close(self) -> None:
        await self.client.close()
