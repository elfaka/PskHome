"""시장 폭(과매도 종목 비율) 그림자 기록 — 매일 한 번, 주문과 상관없이 기록만 한다 (S-5, 2026-12-01 사용자 결정).

검증(`trader swing breadth`)에서 "과매도 비율 ≥ 30%" 는 미리 정한 40일 보유로는 실패했고, 사후에 본 5일 반등은 근거가 아니다.
남은 확인 방법은 앞으로의 실제 기간뿐이라, 매일 비율을 계산해 남긴다.
신호일(≥ 30%)마다 069500 다음 거래일 시가 매수 → 5·40거래일 뒤 종가 매도의 비용 뒤 수익을 채운다
(검증 `swing.breadth.trade_net` 과 같은 정의, 비용 = 수수료 + 슬리피지, 거래세 0). 비교: 기록 시작 뒤 아무 날에 샀다면의 평균.

계산 (`swing.breadth.market_breadth` 와 같은 정의)
- 대상: 상장 보통주 (STOCK·보통주·스팩 제외, 백엔드 /api/stocksim/universe)
- 종목마다 최근 일봉 한 페이지(최대 200일, /api/stocksim/history?interval=1d). 거래량 0 인 날(거래정지)은 뺀다
- 그날 거래한 종목 중 60거래일 평균 거래대금(종가×거래량) 상위 300 → 그중 RSI14(와일더) < 30 비율
- 일봉 종가·거래량은 NXT 애프터마켓(~20:00)까지 바뀐다 → 평일 KST 20:30 이후 계산한다

안전
- 주문·위험 관리 경로와 분리. 엔진 감시 루프가 별도 작업으로 띄우고, 실패하면 로그만 남긴다 (매매에 영향 없음)
- 네트워크는 stocksim_client(GET). 조회 실패가 5% 를 넘으면 그날은 기록하지 않고 30분 뒤 다시 시도한다
- 결과: engine_state `breadth` (최근 기록) · 비율 ≥ 30% 면 risk_events `BREADTH_SIGNAL`
- 지표 계산은 Decimal (엔진 이미지에는 numpy 가 없다)
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time as _time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any

from trader.clock import kst_trade_date, to_kst
from trader.collect import common_stocks
from trader.marketdata.stocksim_client import StockSimClient, StockSimError, parse_ts
from trader.storage.store import TradingStore
from trader.voltarget import Costs, DayBar, parse_day_bars

log = logging.getLogger(__name__)

BREADTH_KEY = "breadth"
RUN_AFTER = time(20, 30)  # KST — NXT 애프터마켓이 끝나 일봉이 확정된 뒤
THRESHOLD = Decimal("0.30")
TOP = 300
LIQUIDITY_DAYS = 60
RSI_DAYS = 14
MIN_STOCKS = 50  # 그날 거래한 매수 대상이 이보다 적으면 휴장일로 본다
MAX_FAIL_RATIO = Decimal("0.05")
RETRY_SECONDS = 1800.0
KEEP_DAYS = 400
CONCURRENCY = 3

HUNDRED = Decimal(100)
ETF = "069500"  # 사후 성과를 재는 코스피200 ETF
HOLDS = (5, 40)  # 거래일
RET_Q = Decimal("0.000001")


@dataclass(frozen=True, slots=True)
class Bar:
    day: date  # KST 거래일
    close: Decimal
    volume: Decimal


def parse_candles(candles: Iterable[dict[str, Any]]) -> list[Bar]:
    """백엔드 일봉 → 날짜순 Bar. 형식이 틀린 봉·거래량 0(거래정지)인 날은 뺀다."""
    out: dict[date, Bar] = {}
    for c in candles:
        try:
            day = kst_trade_date(parse_ts(c["time"]))
            close = Decimal(str(c["close"]))
            volume = Decimal(str(c["volume"]))
        except (StockSimError, KeyError, InvalidOperation, TypeError):
            continue
        if close > 0 and volume > 0:
            out[day] = Bar(day, close, volume)
    return [out[k] for k in sorted(out)]


def rsi(closes: Sequence[Decimal], n: int = RSI_DAYS) -> Decimal | None:
    """마지막 날 RSI — 와일더 방식 (처음 n 개 변화의 단순 평균에서 시작). `swing.daily._rsi` 와 같다."""
    if len(closes) <= n:
        return None
    diffs = [b - a for a, b in itertools.pairwise(closes)]
    gains = [d if d > 0 else Decimal(0) for d in diffs]
    losses = [-d if d < 0 else Decimal(0) for d in diffs]
    ag = sum(gains[:n], Decimal(0)) / n
    al = sum(losses[:n], Decimal(0)) / n
    for g, lo in zip(gains[n:], losses[n:], strict=True):
        ag = (ag * (n - 1) + g) / n
        al = (al * (n - 1) + lo) / n
    if al == 0:
        return HUNDRED
    return HUNDRED - HUNDRED / (1 + ag / al)


def avg_trading_value(bars: Sequence[Bar], n: int = LIQUIDITY_DAYS) -> Decimal | None:
    if len(bars) < n:
        return None
    return sum((b.close * b.volume for b in bars[-n:]), Decimal(0)) / n


@dataclass(frozen=True, slots=True)
class Reading:
    day: date
    oversold: int
    total: int
    ratio: Decimal | None  # total 이 MIN_STOCKS 보다 적으면 None (휴장일)

    def record(self) -> dict[str, Any]:
        return {
            "date": self.day.isoformat(),
            "oversold": self.oversold,
            "total": self.total,
            "ratio": None if self.ratio is None else format(self.ratio.quantize(Decimal("0.0001")), "f"),
        }


@dataclass(frozen=True, slots=True)
class Summary:
    """종목 하나의 그날 값 — 일봉을 받자마자 줄여 둔다 (엔진 메모리 한도 256MB: 2,500종목 × 200일 Decimal 을 다 들고 있지 않는다)."""

    tv: Decimal  # 60거래일 평균 거래대금
    rsi: Decimal | None


def summarize(bars: Sequence[Bar], day: date) -> Summary | None:
    """그날(day) 거래했고 60거래일이 쌓였으면 요약. day 뒤의 봉은 쓰지 않는다."""
    upto = [b for b in bars if b.day <= day]
    if not upto or upto[-1].day != day:
        return None  # 그날 거래하지 않았다
    tv = avg_trading_value(upto)
    if tv is None:
        return None
    return Summary(tv, rsi([b.close for b in upto]))


def rank(summaries: dict[str, Summary | None], day: date, top: int = TOP) -> Reading:
    """거래대금 상위 top 중 RSI 가 있는 종목의 과매도(RSI < 30) 비율."""
    ranked = [(s.tv, sym, s.rsi) for sym, s in summaries.items() if s is not None]
    ranked.sort(key=lambda x: (-x[0], x[1]))
    chosen = [r for r in ranked[:top] if r[2] is not None]
    total = len(chosen)
    oversold = sum(1 for _, _, v in chosen if v is not None and v < 30)
    ratio = Decimal(oversold) / Decimal(total) if total >= MIN_STOCKS else None
    return Reading(day, oversold, total, ratio)


def compute(bars_by_symbol: dict[str, list[Bar]], day: date, top: int = TOP) -> Reading:
    """그날(day) 거래한 종목 중 거래대금 상위 top 의 과매도 비율. day 뒤의 봉은 쓰지 않는다."""
    return rank({sym: summarize(bars, day) for sym, bars in bars_by_symbol.items()}, day, top)


def _ret(x: Decimal) -> str:
    return format(x.quantize(RET_Q), "f")


def _trade(etf: Sequence[DayBar], i: int, hold: int, costs: Costs) -> dict[str, Any]:
    """i 날 신호 → i+1 날 시가 매수, i+hold 날 종가 매도의 비용 뒤 수익. 아직 그날이 안 왔으면 대기."""
    if i + hold >= len(etf):
        return {"status": "PENDING"}
    paid = etf[i + 1].open * (1 + costs.buy)
    got = etf[i + hold].close * (1 - costs.sell)
    return {"status": "DONE", "exit_date": etf[i + hold].day.isoformat(), "ret": _ret(got / paid - 1)}


def _done(o: dict[str, Any]) -> bool:
    return all(isinstance(o.get(f"r{h}"), dict) and o[f"r{h}"].get("status") == "DONE" for h in HOLDS)


def outcomes(
    history: Sequence[dict[str, Any]],
    etf: Sequence[DayBar],
    costs: Costs,
    prev: Sequence[dict[str, Any]] = (),
    threshold: Decimal = THRESHOLD,
) -> list[dict[str, Any]]:
    """신호일(비율 ≥ threshold)마다 5·40거래일 뒤 성과. 다 끝난 것은 이전 값을 그대로 둔다 (ETF 일봉 한 페이지 밖으로 밀려나도)."""
    pos = {b.day: i for i, b in enumerate(etf)}
    old = {o.get("date"): o for o in prev if isinstance(o, dict)}
    out: list[dict[str, Any]] = []
    for h in history:
        try:
            ratio = Decimal(str(h["ratio"]))
            day = date.fromisoformat(str(h["date"]))
        except (KeyError, InvalidOperation, ValueError):
            continue
        if ratio < threshold:
            continue
        before = old.get(day.isoformat())
        if before is not None and _done(before):
            out.append(before)
            continue
        i = pos.get(day)
        if i is None:
            out.append(before or {"date": day.isoformat(), "ratio": h["ratio"], "status": "NO_DATA"})
            continue
        rec: dict[str, Any] = {"date": day.isoformat(), "ratio": h["ratio"]}
        if i + 1 < len(etf):
            rec["entry_date"] = etf[i + 1].day.isoformat()
            rec["entry"] = format(etf[i + 1].open, "f")
        for hold in HOLDS:
            rec[f"r{hold}"] = _trade(etf, i, hold, costs)
        out.append(rec)
    return out


def baseline(etf: Sequence[DayBar], since: date, costs: Costs) -> dict[str, Any]:
    """since 이후 아무 날에 신호와 같은 방식으로 샀다면의 평균 (비교용)."""
    out: dict[str, Any] = {}
    for hold in HOLDS:
        rets = [
            etf[i + hold].close * (1 - costs.sell) / (etf[i + 1].open * (1 + costs.buy)) - 1
            for i, b in enumerate(etf)
            if b.day >= since and i + hold < len(etf)
        ]
        out[f"r{hold}"] = {"avg": _ret(sum(rets, Decimal(0)) / len(rets)) if rets else None, "n": len(rets)}
    return out


class BreadthRecorder:
    """엔진 감시 루프가 due() 를 보고 run() 을 별도 작업으로 띄운다. 같은 날은 한 번만."""

    def __init__(
        self, store: TradingStore, client: StockSimClient, costs: Callable[[], Costs] | None = None
    ) -> None:
        self.store = store
        self.client = client
        # 사후 성과 비용 — 엔진이 운영 설정(수수료·슬리피지)에서 읽어 넣는다
        self.costs: Callable[[], Costs] | None = costs
        self.running = False
        self._next_try = 0.0
        try:
            self.doc: dict[str, Any] = store.get_engine_state(BREADTH_KEY) or {}
        except Exception as e:
            log.warning("breadth read failed", extra={"fields": {"err": str(e)[:200]}})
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

    async def run(self, now: datetime) -> Reading | None:
        """오늘 비율을 계산해 남긴다. 어떤 실패도 밖으로 던지지 않는다 (매매와 무관)."""
        self.running = True
        try:
            return await self._run(now)
        except Exception as e:  # 그림자 기록이 엔진을 멈추면 안 된다
            self._next_try = _time.monotonic() + RETRY_SECONDS
            log.warning("breadth failed — 30분 뒤 다시", extra={"fields": {"err": repr(e)[:200]}})
            return None
        finally:
            self.running = False

    async def _run(self, now: datetime) -> Reading | None:
        day = kst_trade_date(now)
        symbols = common_stocks(await self.client.universe())
        sem = asyncio.Semaphore(CONCURRENCY)
        failed: list[str] = []

        async def one(sym: str) -> tuple[str, Summary | None]:
            async with sem:
                try:
                    candles, _ = await self.client.history(sym, interval="1d")
                except StockSimError:
                    failed.append(sym)
                    return sym, None
                return sym, summarize(parse_candles(candles), day)

        started = _time.monotonic()
        got = dict(await asyncio.gather(*(one(s) for s in symbols)))
        if symbols and Decimal(len(failed)) / Decimal(len(symbols)) > MAX_FAIL_RATIO:
            self._next_try = _time.monotonic() + RETRY_SECONDS
            log.warning(
                "breadth skipped — 조회 실패가 많다, 30분 뒤 다시",
                extra={"fields": {"failed": len(failed), "symbols": len(symbols)}},
            )
            return None
        reading = rank(got, day)
        etf = await self._etf()
        self._save(reading, len(symbols), len(failed), now, _time.monotonic() - started, etf)
        return reading

    async def _etf(self) -> list[DayBar] | None:
        """사후 성과용 ETF 일봉 한 페이지. 실패해도 비율 기록은 남긴다 (성과는 다음 날 다시)."""
        try:
            candles, _ = await self.client.history(ETF, interval="1d")
        except Exception as e:  # 사후 성과는 덤 — 어떤 실패도 비율 기록을 막지 않는다
            log.warning("breadth etf fetch failed", extra={"fields": {"err": str(e)[:200]}})
            return None
        return parse_day_bars(candles)

    def _save(
        self,
        r: Reading,
        symbols: int,
        failed: int,
        now: datetime,
        seconds: float,
        etf: Sequence[DayBar] | None = None,
    ) -> None:
        history = [h for h in self.doc.get("history") or [] if h.get("date") != r.day.isoformat()]
        if r.ratio is not None:
            history.append(r.record())
        history = sorted(history, key=lambda h: str(h.get("date")))[-KEEP_DAYS:]
        signal = r.ratio is not None and r.ratio >= THRESHOLD
        prev_out = self.doc.get("outcomes") or []
        prev_base = self.doc.get("baseline")
        out, base = prev_out, prev_base
        if etf and self.costs is not None and history:
            costs = self.costs()
            out = outcomes(history, etf, costs, prev_out)
            base = baseline(etf, date.fromisoformat(str(history[0]["date"])), costs)
        self.doc = {
            "checked": r.day.isoformat(),
            "latest": {
                **r.record(),
                "signal": signal,
                "symbols": symbols,
                "failed": failed,
                "seconds": round(seconds),
            },
            "threshold": format(THRESHOLD, "f"),
            "top": TOP,
            "history": history,
            "outcomes": out,
            "baseline": base,
            "holds": list(HOLDS),
            "at": now.isoformat(),
        }
        try:
            self.store.set_engine_state(BREADTH_KEY, self.doc, now, "engine")
        except Exception as e:
            log.warning("breadth write failed", extra={"fields": {"err": str(e)[:200]}})
        if r.ratio is None:
            log.info(
                "breadth — 휴장일로 보고 기록하지 않음",
                extra={"fields": {"date": r.day.isoformat(), "total": r.total}},
            )
            return
        log.warning(
            "breadth recorded",
            extra={"fields": {**r.record(), "signal": signal, "failed": failed, "seconds": round(seconds)}},
        )
        if signal:
            try:
                self.store.record_risk_event(
                    "BREADTH_SIGNAL", now, detail={**r.record(), "threshold": format(THRESHOLD, "f")}
                )
            except Exception as e:
                log.warning("risk event write failed", extra={"fields": {"err": str(e)[:200]}})

    async def close(self) -> None:
        await self.client.close()
