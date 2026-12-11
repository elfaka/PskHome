"""종목 선정 효과 측정 — 자동 선정(외국인·기관 순매수 상위) 종목이 그날 지수보다 나았는지 기록만 한다 (보완 B, 2026-12-11).

신호 성과의 기준선은 "같은 종목·같은 날" 비교라 종목 고르기 자체의 효과는 보이지 않는다. 그 빈자리를 채운다.

정의
- 대상: 자동 선정(risk_events UNIVERSE_SELECTED)이 있었던 날, 그날 **첫** 선정의 종목 (장 전 08:50 선정. 장중 재선정은 보지 않는다)
- 종목 수익률: 그날 정규장(09:00 이상 15:30 미만) 첫 체결가 → 마지막 체결가 (엔진 quotes 기록).
  엔진이 늦게 떴거나 일찍 멈춰 첫 체결이 09:10 뒤이거나 마지막 체결이 15:00 전이면 그 종목은 뺀다
- 기준: 코스피200 ETF 069500, 같은 정의 (백엔드 1분봉: 09:00 이상 15:30 미만 봉의 첫 시가 → 마지막 종가)
- 초과 = 선정 종목 단순 평균 − 기준. 수익률이 있는 종목이 절반 미만이면 그날은 NO_DATA. 비용은 빼지 않는다

안전
- 주문·위험 관리 경로와 분리. 평일 15:45 KST 이후 하루 한 번 엔진 감시 루프가 별도 작업으로 띄우고, 실패는 로그만 남긴다
- 최근 30일 중 아직 없는 날을 채운다. 네트워크는 stocksim_client(GET, 069500 1분봉 페이지)
- 결과: engine_state `universe_perf`. 계산은 Decimal
"""

from __future__ import annotations

import logging
import time as _time
from collections.abc import Iterable, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from trader.clock import KST, kst_trade_date, to_kst
from trader.marketdata.stocksim_client import StockSimClient, StockSimError, parse_ts
from trader.storage.store import TradingStore

log = logging.getLogger(__name__)

UNIVERSE_PERF_KEY = "universe_perf"
BENCH = "069500"
RUN_AFTER = time(15, 45)  # KST — 정규장이 끝난 뒤
OPEN, CLOSE = time(9, 0), time(15, 30)
OPEN_BY, CLOSE_FROM = time(9, 10), time(15, 0)  # 이 안에 첫·마지막 체결이 없으면 그 종목은 뺀다
LOOKBACK_DAYS = 30
MAX_PAGES = 45  # 069500 1분봉 200개 × 45 ≈ 23거래일
KEEP_DAYS = 400
RETRY_SECONDS = 1800.0
RET_Q = Decimal("0.000001")
ZERO = Decimal(0)


def _f(x: Decimal) -> str:
    return format(x.quantize(RET_Q), "f")


def first_selections(events: Iterable[tuple[datetime, dict[str, Any]]]) -> dict[date, list[str]]:
    """거래일마다 첫 선정의 종목 (시각순 기록)."""
    out: dict[date, list[str]] = {}
    for ts, detail in events:
        try:
            day = date.fromisoformat(str(detail.get("date"))) if detail.get("date") else kst_trade_date(ts)
        except ValueError:
            continue
        syms = detail.get("symbols")
        if day in out or not isinstance(syms, list):
            continue
        clean = [s for s in syms if isinstance(s, str) and s]
        if clean:
            out[day] = clean
    return out


def session_bars(candles: Iterable[dict[str, Any]]) -> dict[date, tuple[Decimal, Decimal]]:
    """1분봉 → 거래일별 (정규장 첫 봉 시가, 마지막 봉 종가). 형식이 틀린 봉은 뺀다."""
    rows: list[tuple[datetime, Decimal, Decimal]] = []
    for c in candles:
        try:
            ts = to_kst(parse_ts(c["time"]))
            o, cl = Decimal(str(c["open"])), Decimal(str(c["close"]))
        except (StockSimError, KeyError, InvalidOperation, TypeError):
            continue
        if OPEN <= ts.time() < CLOSE and o > 0 and cl > 0:
            rows.append((ts, o, cl))
    rows.sort(key=lambda r: r[0])
    out: dict[date, tuple[Decimal, Decimal]] = {}
    for ts, o, cl in rows:
        d = ts.date()
        out[d] = (out[d][0], cl) if d in out else (o, cl)
    return out


def _at(day: date, t: time) -> datetime:
    return datetime.combine(day, t, KST)


def day_record(
    day: date,
    symbols: Sequence[str],
    prices: dict[str, tuple[datetime, Decimal, datetime, Decimal] | None],
    bench: tuple[Decimal, Decimal] | None,
) -> dict[str, Any]:
    rets: list[dict[str, Any]] = []
    for sym in symbols:
        p = prices.get(sym)
        if p is None:
            rets.append({"symbol": sym, "ret": None})
            continue
        o_ts, o, c_ts, c = p
        if to_kst(o_ts).time() > OPEN_BY or to_kst(c_ts).time() < CLOSE_FROM or o <= 0:
            rets.append({"symbol": sym, "ret": None})
            continue
        rets.append({"symbol": sym, "ret": _f(c / o - 1)})
    have = [Decimal(r["ret"]) for r in rets if r["ret"] is not None]
    rec: dict[str, Any] = {"date": day.isoformat(), "symbols": rets}
    if bench is None:
        return {**rec, "status": "NO_DATA", "reason": "기준(069500) 1분봉 없음"}
    if len(have) * 2 < len(symbols) or not have:
        return {**rec, "status": "NO_DATA", "reason": "시세가 있는 종목이 절반 미만"}
    avg = sum(have, ZERO) / len(have)
    b = bench[1] / bench[0] - 1
    return {**rec, "status": "OK", "n": len(have), "avg": _f(avg), "bench": _f(b), "excess": _f(avg - b)}


def stats(days: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """OK 인 날의 초과 수익 요약 — 날짜가 표본 단위다 (같은 날 종목들은 독립이 아니다)."""
    ok = [d for d in days if d.get("status") == "OK"]
    ex = [Decimal(d["excess"]) for d in ok]
    n = len(ex)
    out: dict[str, Any] = {
        "days": n,
        "avg_excess": None,
        "sd": None,
        "t": None,
        "win_rate": None,
        "avg": None,
        "bench": None,
    }
    if n == 0:
        return out
    mean = sum(ex, ZERO) / n
    out["avg_excess"] = _f(mean)
    out["avg"] = _f(sum((Decimal(d["avg"]) for d in ok), ZERO) / n)
    out["bench"] = _f(sum((Decimal(d["bench"]) for d in ok), ZERO) / n)
    out["win_rate"] = format((Decimal(sum(1 for x in ex if x > 0)) / n).quantize(Decimal("0.0001")), "f")
    if n >= 2:
        sd = (sum(((x - mean) ** 2 for x in ex), ZERO) / (n - 1)).sqrt()
        out["sd"] = _f(sd)
        if sd > 0:
            out["t"] = format((mean / (sd / Decimal(n).sqrt())).quantize(Decimal("0.0001")), "f")
    return out


class UniversePerfRecorder:
    """엔진 감시 루프가 due() 를 보고 run() 을 별도 작업으로 띄운다. 같은 날은 한 번만."""

    def __init__(self, store: TradingStore, client: StockSimClient) -> None:
        self.store = store
        self.client = client
        self.running = False
        self._next_try = 0.0
        try:
            self.doc: dict[str, Any] = store.get_engine_state(UNIVERSE_PERF_KEY) or {}
        except Exception as e:
            log.warning("universe_perf read failed", extra={"fields": {"err": str(e)[:200]}})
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
        """빠진 날을 채워 남긴다. 어떤 실패도 밖으로 던지지 않는다 (매매와 무관)."""
        self.running = True
        try:
            return await self._run(now)
        except Exception as e:  # 측정이 엔진을 멈추면 안 된다
            self._next_try = _time.monotonic() + RETRY_SECONDS
            log.warning("universe_perf failed — 30분 뒤 다시", extra={"fields": {"err": repr(e)[:200]}})
            return None
        finally:
            self.running = False

    async def _bench(self, oldest: date) -> dict[date, tuple[Decimal, Decimal]]:
        """069500 1분봉을 oldest 날 전체가 들어올 때까지 (최대 MAX_PAGES) 과거로 받는다."""
        candles: list[dict[str, Any]] = []
        before: str | None = None
        for _ in range(MAX_PAGES):
            page, before = await self.client.history(BENCH, before)
            candles.extend(page)
            days = [to_kst(parse_ts(c["time"])).date() for c in page[:1] if "time" in c]
            if not before or (days and days[0] < oldest):
                break
        return session_bars(candles)

    async def _run(self, now: datetime) -> dict[str, Any] | None:
        today = kst_trade_date(now)
        selections = first_selections(self.store.universe_selections(now - timedelta(days=LOOKBACK_DAYS)))
        known = {str(d.get("date")) for d in self.doc.get("days") or [] if isinstance(d, dict)}
        todo = sorted(d for d in selections if d <= today and d.isoformat() not in known)
        added: list[dict[str, Any]] = []
        if todo:
            bench = await self._bench(todo[0])
            for day in todo:
                syms = selections[day]
                prices = {s: self.store.session_prices(s, _at(day, OPEN), _at(day, CLOSE)) for s in syms}
                added.append(day_record(day, syms, prices, bench.get(day)))
        days = [d for d in self.doc.get("days") or [] if isinstance(d, dict)] + added
        days = sorted(days, key=lambda d: str(d.get("date")))[-KEEP_DAYS:]
        self.doc = {
            "checked": today.isoformat(),
            "bench": BENCH,
            "days": days,
            "stats": stats(days),
            "at": now.isoformat(),
        }
        try:
            self.store.set_engine_state(UNIVERSE_PERF_KEY, self.doc, now, "engine")
        except Exception as e:
            log.warning("universe_perf write failed", extra={"fields": {"err": str(e)[:200]}})
        if added:
            log.warning(
                "universe_perf recorded",
                extra={"fields": {"added": [d["date"] for d in added], **self.doc["stats"]}},
            )
        return self.doc

    async def close(self) -> None:
        await self.client.close()
