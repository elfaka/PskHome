"""스윙 포트폴리오 시뮬레이션 (`trader swing portfolio`) — 정해진 자금·동시 보유 한도 안에서 날짜순으로 사고판다.

거래당 백테스트(`backtest.py`)는 거래 한 건의 평균이라 계좌가 얼마나 불고 얼마나 빠지는지 모른다.
여기서는 같은 신호·청산 규칙으로 계좌 하나를 굴린다.

하루 순서 (거래일 D):
1. 시가 매수 — 전날 장 마감에 정한 종목. 1종목 금액 = 전날 종가 기준 총자산 ÷ 동시 보유 한도,
   정수 주만, 현금이 모자라면 남은 현금만큼. 0주면 사지 않는다
2. 청산 — 손절·목표·만료 (청산가는 백테스트와 같다). 판 돈은 현금에 들어가 다음 날 매수부터 쓴다
3. 종가 평가 — 보유 종목을 그날 종가(거래정지면 마지막 종가)로 평가해 총자산을 기록한다
4. 다음 날 살 종목 — 그날 신호 중 계좌가 들고 있거나 사기로 한 종목은 빼고, 빈자리(한도 − 보유 − 살 예정)만큼.
   신호가 더 많으면 RSI 낮은 순 (무작위 순서로도 돌려 결과가 순서에 좌우되는지 본다)

동시 보유 한도는 개발 구간 결과로만 고른다: 슬리피지 20bp 에서도 연평균 수익이 코스피보다 높은 것 중
기본 슬리피지 연평균 초과가 가장 큰 것. 최종 확인 구간은 고른 한도로 판단한다.
백테스트용 근사라 float 를 쓴다 (엔진 금액 계산은 Decimal 그대로).
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from trader.clock import KST
from trader.ml.labels import LabelParams
from trader.swing.backtest import Index, Mask, conditions, liquidity_top, split_periods
from trader.swing.daily import Daily, clean, indicators
from trader.swing.exits import ExitRule, outcomes

F = npt.NDArray[np.float64]
I32 = npt.NDArray[np.int32]
Stats = dict[str, float | int | None]

DEFAULT_CONDITION = "과매도 (RSI14 < 30)"
DEFAULT_RULE = ExitRule(20, 2.0, 4.0)
DEFAULT_SLOTS = (5, 10, 20)
RSI = "rsi"
RANDOM = "random"


# ── 신호 ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Signals:
    """판단일마다 조건을 만족한 모든 신호 (거래당 백테스트와 달리 보유 중 신호도 남긴다 — 계좌가 안 샀을 수 있다)."""

    sym: I32
    sig: I32  # 판단일 yyyymmdd
    ent: I32  # 매수일 (다음 거래일)
    ex: I32  # 청산일
    entry: F  # 매수 기준가 (시가, 슬리피지 전)
    exit: F  # 청산가 (슬리피지 전)
    rsi: F  # 판단일 RSI14 (우선순위)

    def __len__(self) -> int:
        return len(self.sym)


def build_signals(
    series: list[Daily],
    index: Index,
    *,
    condition: str,
    rule: ExitRule,
    start: int,
    eligible: list[Mask] | None = None,
) -> Signals:
    cols: dict[str, list[Any]] = {k: [] for k in ("sym", "sig", "ent", "ex", "entry", "exit", "rsi")}
    for s_i, d in enumerate(series):
        ind = indicators(d)
        conds = conditions(ind, d.close, index.market_up(d.date))
        if condition not in conds:
            raise ValueError(f"매수 조건이 없다: {condition!r} (가능: {', '.join(conds)})")
        oc = outcomes(d, ind.atr, rule)
        ok = conds[condition] & (d.date >= start) & (oc.cls >= 0)
        if eligible is not None:
            ok = ok & eligible[s_i]
        t = np.flatnonzero(ok)
        if len(t) == 0:
            continue
        cols["sym"].append(np.full(len(t), s_i, dtype=np.int32))
        cols["sig"].append(d.date[t])
        cols["ent"].append(d.date[t + 1])
        cols["ex"].append(d.date[oc.exit_idx[t]])
        cols["entry"].append(oc.entry[t])
        cols["exit"].append(oc.exit[t])
        cols["rsi"].append(ind.rsi[t])

    def cat(name: str, dtype: Any) -> Any:
        return np.concatenate(cols[name]).astype(dtype) if cols[name] else np.zeros(0, dtype=dtype)

    return Signals(
        sym=cat("sym", np.int32),
        sig=cat("sig", np.int32),
        ent=cat("ent", np.int32),
        ex=cat("ex", np.int32),
        entry=cat("entry", np.float64),
        exit=cat("exit", np.float64),
        rsi=cat("rsi", np.float64),
    )


# ── 계좌 굴리기 ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SimConfig:
    capital: float
    slots: int
    slippage_bps: float
    order: str = RSI  # RSI | RANDOM
    seed: int = 0


@dataclass
class _Position:
    k: int  # 신호 번호
    shares: int
    cost: float  # 수수료·슬리피지 포함 매수 금액


@dataclass(frozen=True)
class Sim:
    cfg: SimConfig
    days: I32
    equity: F  # 그날 종가 기준 총자산
    invested: F  # 그날 종가 기준 보유 평가액
    trade_ent: I32  # 산 거래: 매수일
    trade_ex: I32  # 청산일
    trade_ret: F  # 비용 차감 수익률
    trade_k: npt.NDArray[np.int64]  # 신호 번호
    skipped_sig: I32  # 빈자리가 없어 못 산 신호의 판단일
    no_cash_sig: I32  # 돈이 모자라 0주라 못 산 신호의 판단일


class _Closes:
    """종목별 종가 — 그날 거래가 없으면(거래정지) 마지막 종가."""

    def __init__(self, series: list[Daily]) -> None:
        self.dates = [d.date for d in series]
        self.closes = [d.close for d in series]

    def on(self, s: int, day: int) -> float:
        pos = int(np.searchsorted(self.dates[s], day, side="right")) - 1
        return float(self.closes[s][pos]) if pos >= 0 else math.nan


def simulate(sig: Signals, closes: _Closes, days: I32, p: LabelParams, cfg: SimConfig) -> Sim:
    if cfg.slots < 1 or cfg.capital <= 0:
        raise ValueError("동시 보유 한도는 1 이상, 시작 자금은 0 보다 커야 한다")
    slip = cfg.slippage_bps / 10000
    buy_cost = (1 + slip) * (1 + float(p.commission_buy))
    sell_keep = (1 - slip) * (1 - float(p.commission_sell) - float(p.sell_tax))

    # 판단일별 신호 (우선순위 순)
    if cfg.order == RANDOM:
        prio = np.random.default_rng(cfg.seed).permutation(len(sig)).astype(np.float64)
    elif cfg.order == RSI:
        prio = np.where(np.isfinite(sig.rsi), sig.rsi, np.inf)
    else:
        raise ValueError(f"우선순위가 없다: {cfg.order!r}")
    by_day: dict[int, list[int]] = {}
    for k in np.lexsort((prio, sig.sig)).tolist():
        by_day.setdefault(int(sig.sig[k]), []).append(k)

    cash = cfg.capital
    prev_equity = cfg.capital
    held: dict[int, _Position] = {}  # 종목 → 보유
    pending: dict[int, int] = {}  # 종목 → 살 신호 번호
    eq_out = np.zeros(len(days))
    inv_out = np.zeros(len(days))
    t_ent: list[int] = []
    t_ex: list[int] = []
    t_ret: list[float] = []
    t_k: list[int] = []
    skipped: list[int] = []
    no_cash: list[int] = []

    for di, day in enumerate(days.tolist()):
        # 1. 시가 매수
        budget = prev_equity / cfg.slots
        for s, k in list(pending.items()):
            if int(sig.ent[k]) > day:
                continue
            del pending[s]
            unit = float(sig.entry[k]) * buy_cost
            shares = int(min(budget, cash) // unit) if unit > 0 else 0
            if shares <= 0:
                no_cash.append(int(sig.sig[k]))
                continue
            cost = shares * unit
            cash -= cost
            held[s] = _Position(k, shares, cost)
        # 2. 청산 (판 돈은 다음 날부터)
        for s, pos in list(held.items()):
            if int(sig.ex[pos.k]) > day:
                continue
            got = pos.shares * float(sig.exit[pos.k]) * sell_keep
            cash += got
            t_ent.append(int(sig.ent[pos.k]))
            t_ex.append(int(sig.ex[pos.k]))
            t_ret.append(got / pos.cost - 1)
            t_k.append(pos.k)
            del held[s]
        # 3. 종가 평가
        invested = 0.0
        for s, pos in held.items():
            c = closes.on(s, day)
            invested += pos.shares * (c if math.isfinite(c) else float(sig.entry[pos.k]))
        equity = cash + invested
        eq_out[di], inv_out[di] = equity, invested
        prev_equity = equity
        # 4. 다음 날 살 종목
        free = cfg.slots - len(held) - len(pending)
        for k in by_day.get(day, []):
            s = int(sig.sym[k])
            if s in held or s in pending:
                continue
            if free <= 0:
                skipped.append(day)
                continue
            pending[s] = k
            free -= 1

    return Sim(
        cfg=cfg,
        days=days,
        equity=eq_out,
        invested=inv_out,
        trade_ent=np.array(t_ent, dtype=np.int32),
        trade_ex=np.array(t_ex, dtype=np.int32),
        trade_ret=np.array(t_ret, dtype=np.float64),
        trade_k=np.array(t_k, dtype=np.int64),
        skipped_sig=np.array(skipped, dtype=np.int32),
        no_cash_sig=np.array(no_cash, dtype=np.int32),
    )


# ── 구간 성과 ────────────────────────────────────────────────────────────────


def _to_date(v: int) -> date:
    return date(v // 10000, v // 100 % 100, v % 100)


def _years(a: int, b: int) -> float:
    return max((_to_date(b) - _to_date(a)).days, 1) / 365.25


def _mdd(values: F) -> float:
    peak = np.maximum.accumulate(values)
    return float((values / peak - 1).min())


def segment(sim: Sim, index_close: F, capital: float, lo: int, hi: int) -> Stats:
    """[lo, hi) 거래일의 계좌·코스피 성과. 시작 기준은 구간 바로 전 거래일 종가(첫 구간이면 시작 자금·첫날 코스피 시가 대신 종가)."""
    sel = np.flatnonzero((sim.days >= lo) & (sim.days < hi))
    if len(sel) == 0:
        return {"days": 0}
    a, b = int(sel[0]), int(sel[-1])
    base = sim.equity[a - 1] if a > 0 else capital
    k_base = index_close[a - 1] if a > 0 else index_close[a]
    eq = np.concatenate([[base], sim.equity[a : b + 1]])
    kp = np.concatenate([[k_base], index_close[a : b + 1]])
    yrs = _years(int(sim.days[a - 1]) if a > 0 else int(sim.days[a]), int(sim.days[b]))
    ret = float(eq[-1] / eq[0] - 1)
    k_ret = float(kp[-1] / kp[0] - 1)
    in_ent = (sim.trade_ent >= lo) & (sim.trade_ent < hi)
    closed = (sim.trade_ex >= lo) & (sim.trade_ex < hi)
    with np.errstate(invalid="ignore", divide="ignore"):
        exposure = float(np.nanmean(sim.invested[a : b + 1] / sim.equity[a : b + 1]))
    return {
        "days": len(sel),
        "start": int(sim.days[a]),
        "end": int(sim.days[b]),
        "ret": ret,
        "cagr": float((1 + ret) ** (1 / yrs) - 1) if ret > -1 else -1.0,
        "mdd": _mdd(eq),
        "k_ret": k_ret,
        "k_cagr": float((1 + k_ret) ** (1 / yrs) - 1),
        "k_mdd": _mdd(kp),
        "exposure": exposure,
        "trades": int(in_ent.sum()),
        "win": float((sim.trade_ret[closed] > 0).mean()) if closed.any() else None,
        "avg_trade": float(sim.trade_ret[closed].mean()) if closed.any() else None,
        "skipped": int(((sim.skipped_sig >= lo) & (sim.skipped_sig < hi)).sum()),
        "no_cash": int(((sim.no_cash_sig >= lo) & (sim.no_cash_sig < hi)).sum()),
        "final": float(eq[-1]),
    }


CROWD_BUCKETS = ((1, 10), (10, 30), (30, 100), (100, None))


def crowding(sig: Signals, p: LabelParams, slippage_bps: float, sel: Mask) -> list[dict[str, Any]]:
    """그날 신호가 몇 개였나에 따른 신호당 평균 순수익 — 수익이 폭락일(신호가 한꺼번에 몰린 날)에 몰려 있는지 본다."""
    slip = slippage_bps / 10000
    net = sig.exit * (1 - slip) * (1 - float(p.commission_sell) - float(p.sell_tax))
    net = net / (sig.entry * (1 + slip) * (1 + float(p.commission_buy))) - 1
    _, inv, cnt = np.unique(sig.sig, return_inverse=True, return_counts=True)
    crowd = cnt[inv]
    out: list[dict[str, Any]] = []
    for lo, hi in CROWD_BUCKETS:
        m = sel & (crowd >= lo) & (crowd < (hi if hi is not None else np.iinfo(np.int64).max))
        out.append(
            {
                "label": f"{lo}~{hi - 1}개" if hi is not None else f"{lo}개 이상",
                "days": len(np.unique(sig.sig[m])),
                "n": int(m.sum()),
                "net": float(net[m].mean()) if m.any() else None,
                "win": float((net[m] > 0).mean()) if m.any() else None,
            }
        )
    return out


def _excess(s: Stats) -> float | None:
    c, k = s.get("cagr"), s.get("k_cagr")
    return None if c is None or k is None else float(c) - float(k)


# ── 실행 ─────────────────────────────────────────────────────────────────────


@dataclass
class PortfolioResult:
    condition: str
    rule: ExitRule
    capital: float
    slots: tuple[int, ...]
    slips: tuple[float, float]
    p: LabelParams
    periods: dict[str, tuple[int, int]]  # 이름 → [lo, hi)
    n_signals: int
    table: dict[tuple[int, float], dict[str, Stats]]  # (한도, 슬리피지) → 구간 → 성과
    chosen: int | None
    reason: str
    shown: int
    yearly: list[tuple[int, Stats]]
    random_runs: dict[str, list[Stats]]  # 구간 → 무작위 순서 결과들 (shown 한도, 기본 슬리피지)
    equity: dict[int, F]  # 한도 → 기본 슬리피지 총자산
    days: I32
    index_close: F
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def holdout_pass(self) -> bool:
        if self.chosen is None:
            return False
        h = self.table[(self.chosen, self.slips[0])]["holdout"]
        hs = self.table[(self.chosen, self.slips[1])]["holdout"]
        e, es = _excess(h), _excess(hs)
        return e is not None and es is not None and e > 0 and es > 0


def run_portfolio(
    series: list[Daily],
    index: Index,
    p: LabelParams,
    *,
    condition: str = DEFAULT_CONDITION,
    rule: ExitRule = DEFAULT_RULE,
    capital: float = 10_000_000,
    slots: tuple[int, ...] = DEFAULT_SLOTS,
    slips: tuple[float, float] = (10.0, 20.0),
    start: int = 20140701,
    exclude_from: int = 20260814,
    holdout_frac: float = 0.15,
    universe_top: int = 300,
    random_runs: int = 5,
    progress: Callable[[str], None] = lambda _: None,
) -> PortfolioResult:
    if not slots:
        raise ValueError("동시 보유 한도를 하나 이상 넣는다")
    series = [d for d in (clean(d) for d in series) if len(d) > 0]
    per = split_periods(index.date, start=start, exclude_from=exclude_from, holdout_frac=holdout_frac)
    periods = {
        "dev": (per.start, per.holdout_start),
        "holdout": (per.holdout_start, per.exclude_from),
        "seen": (per.exclude_from, per.end + 1),
    }
    progress(
        f"개발 {per.start}~{per.holdout_start} 전 · 최종 확인 {per.holdout_start}~{per.exclude_from} 전 · "
        f"이미 본 기간 {per.exclude_from}~{per.end} (참고)"
    )
    eligible = liquidity_top(series, universe_top) if universe_top > 0 else None
    sig = build_signals(series, index, condition=condition, rule=rule, start=start, eligible=eligible)
    progress(f"신호 {len(sig)}개 ({condition} · {rule.name})")
    keep = index.date >= start
    days, index_close = index.date[keep], index.close[keep]
    closes = _Closes(series)

    table: dict[tuple[int, float], dict[str, Stats]] = {}
    equity: dict[int, F] = {}
    sims: dict[tuple[int, float], Sim] = {}
    for n in slots:
        for slip in slips:
            sim = simulate(sig, closes, days, p, SimConfig(capital, n, slip))
            sims[(n, slip)] = sim
            table[(n, slip)] = {
                name: segment(sim, index_close, capital, lo, hi) for name, (lo, hi) in periods.items()
            }
            progress(f"  한도 {n}종목 · 슬리피지 {slip:g}bp: 최종 {sim.equity[-1]:,.0f}원")
        equity[n] = sims[(n, slips[0])].equity

    # 개발 구간으로만 한도를 고른다
    ok: list[tuple[float, int]] = []
    for n in slots:
        e, es = _excess(table[(n, slips[0])]["dev"]), _excess(table[(n, slips[1])]["dev"])
        if e is not None and es is not None and es > 0:
            ok.append((e, n))
    if ok:
        chosen: int | None = max(ok)[1]
        reason = f"개발 구간에서 슬리피지 {slips[1]:g}bp 에도 연평균 수익이 코스피보다 높은 한도 중 {slips[0]:g}bp 초과가 가장 크다"
    else:
        chosen = None
        reason = f"개발 구간에서 슬리피지 {slips[1]:g}bp 에 연평균 수익이 코스피보다 높은 한도가 없다"
    shown = (
        chosen
        if chosen is not None
        else max(slots, key=lambda n: _excess(table[(n, slips[0])]["dev"]) or -9.0)
    )

    base = sims[(shown, slips[0])]
    yearly: list[tuple[int, Stats]] = []
    for y in sorted({int(d) // 10000 for d in days.tolist()}):
        yearly.append((y, segment(base, index_close, capital, y * 10000, (y + 1) * 10000)))

    rand: dict[str, list[Stats]] = {name: [] for name in periods}
    for seed in range(1, random_runs + 1):
        sim = simulate(sig, closes, days, p, SimConfig(capital, shown, slips[0], RANDOM, seed))
        for name, (lo, hi) in periods.items():
            rand[name].append(segment(sim, index_close, capital, lo, hi))
    if random_runs:
        progress(f"  무작위 순서 {random_runs}번 (한도 {shown}종목)")

    return PortfolioResult(
        condition=condition,
        rule=rule,
        capital=capital,
        slots=tuple(slots),
        slips=slips,
        p=p,
        periods=periods,
        n_signals=len(sig),
        table=table,
        chosen=chosen,
        reason=reason,
        shown=shown,
        yearly=yearly,
        random_runs=rand,
        equity=equity,
        days=days,
        index_close=index_close,
        data={
            "symbols": len(series),
            "universe_top": universe_top,
            "crowding": crowding(sig, p, slips[0], sig.ex < per.holdout_start),
        },
    )


# ── 보고서 ───────────────────────────────────────────────────────────────────

PERIOD_NAMES = {"dev": "개발 구간", "holdout": "최종 확인 구간", "seen": "이미 본 기간 (참고)"}


def _pct(v: Any, digits: int = 1) -> str:
    return "-" if v is None else f"{float(v) * 100:+.{digits}f}%"


def _share(v: Any) -> str:
    return "-" if v is None else f"{float(v) * 100:.0f}%"


def _won(v: Any) -> str:
    return "-" if v is None else f"{float(v):,.0f}원"


def _row(name: str, s: Stats) -> str:
    if not s.get("days"):
        return f"| {name} | - | - | - | - | - | - | - | - | - | - |"
    return (
        f"| {name} | {_pct(s['ret'])} | {_pct(s['cagr'])} | {_pct(s['mdd'])} | {_pct(s['k_cagr'])} | {_pct(s['k_mdd'])} "
        f"| **{_pct(_excess(s))}** | {_share(s['exposure'])} | {s['trades']} | {_share(s['win'])} | {s['skipped']} |"
    )


HEADER = [
    "| 한도·슬리피지 | 총수익 | 연평균 | 최대 낙폭 | 코스피 연평균 | 코스피 최대 낙폭 | 연평균 − 코스피 | 평균 투자 비중 | 매수 | 이긴 거래 | 놓친 신호 |",
    "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
]


def report_markdown(r: PortfolioResult, version: str) -> str:
    lo_d, hi_d = r.periods["dev"]
    lo_h, hi_h = r.periods["holdout"]
    lo_s, _ = r.periods["seen"]
    out = [
        f"# 스윙 포트폴리오 {version}",
        "",
        f"- 설정: **{r.condition} · {r.rule.name}**, 매수 대상은 판단일마다 그날까지 60거래일 평균 거래대금 상위 "
        f"{r.data.get('universe_top')}종목 ({r.data.get('symbols')}종목 중), 신호 {r.n_signals:,}개",
        f"- 시작 자금 {_won(r.capital)} · 1종목 금액 = 전날 종가 기준 총자산 ÷ 동시 보유 한도 (정수 주) · 신호가 많으면 RSI 낮은 순",
        f"- 비용: 매수 수수료 {r.p.commission_buy} · 매도 수수료 {r.p.commission_sell} · 거래세 {r.p.sell_tax} · "
        f"슬리피지 {r.slips[0]:g}bp (민감도 {r.slips[1]:g}bp)",
        f"- 기간: 개발 {lo_d}~{hi_d} 전 · **최종 확인 {lo_h}~{hi_h} 전** · 이미 본 기간 {lo_s}~ 는 참고만. "
        "계좌는 처음부터 끝까지 이어서 굴리고 구간별로 잘라 본다",
        "- 코스피 = 같은 기간 지수 단순 보유 (배당 빼고). 남는 편향: 상장폐지 종목이 빠져 있다. 상·하한가로 못 사고 못 파는 경우는 반영하지 않았다",
        "",
        "## 결론",
        "",
    ]
    if r.chosen is None:
        out.append(f"고른 한도 없음 — {r.reason}. 아래는 참고로 {r.shown}종목.")
    else:
        h = r.table[(r.chosen, r.slips[0])]["holdout"]
        hs = r.table[(r.chosen, r.slips[1])]["holdout"]
        verdict = "**통과**" if r.holdout_pass else "**실패 → 실전 후보 아님**"
        out.append(f"고른 한도: **{r.chosen}종목** — {r.reason}.")
        out.append("")
        out.append(
            f"최종 확인 구간: 연평균 {_pct(h.get('cagr'))} (코스피 {_pct(h.get('k_cagr'))}), "
            f"연평균 − 코스피 {r.slips[0]:g}bp {_pct(_excess(h))} · {r.slips[1]:g}bp {_pct(_excess(hs))}, "
            f"최대 낙폭 {_pct(h.get('mdd'))} (코스피 {_pct(h.get('k_mdd'))}) → {verdict}"
        )
    for name in ("dev", "holdout", "seen"):
        out += ["", f"## {PERIOD_NAMES[name]}", "", *HEADER]
        for n in r.slots:
            for slip in r.slips:
                mark = " ← 고름" if n == r.chosen and slip == r.slips[0] else ""
                out.append(_row(f"{n}종목 · {slip:g}bp{mark}", r.table[(n, slip)][name]))
    out += [
        "",
        f"## 신호가 몰린 날 vs 한산한 날 (개발 구간 모든 신호, 동시 보유 한도 없이 · {r.slips[0]:g}bp)",
        "",
        "거래당 백테스트의 평균은 신호가 한꺼번에 몰린 날(시장 폭락 뒤)이 끌어올린다. 계좌는 그날 빈자리만큼만 살 수 있다.",
        "",
        "| 그날 신호 수 | 그런 날 | 신호 | 신호당 순수익 | 이긴 신호 |",
        "|---|---:|---:|---:|---:|",
    ]
    for c in r.data.get("crowding", []):
        out.append(f"| {c['label']} | {c['days']} | {c['n']:,} | {_pct(c['net'], 2)} | {_share(c['win'])} |")
    out += [
        "",
        f"## 신호 고르는 순서 — RSI 낮은 순 vs 무작위 ({r.shown}종목 · {r.slips[0]:g}bp)",
        "",
        "| 구간 | RSI 낮은 순 연평균 − 코스피 | 무작위 최저 | 무작위 중간 | 무작위 최고 | RSI 낮은 순 최대 낙폭 | 무작위 최대 낙폭 범위 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name in ("dev", "holdout", "seen"):
        runs = r.random_runs.get(name) or []
        ex = sorted(v for v in (_excess(s) for s in runs) if v is not None)
        dd = sorted(float(s["mdd"]) for s in runs if s.get("mdd") is not None)  # type: ignore[arg-type]
        base = r.table[(r.shown, r.slips[0])][name]
        if ex:
            out.append(
                f"| {PERIOD_NAMES[name]} | {_pct(_excess(base))} | {_pct(ex[0])} | {_pct(ex[len(ex) // 2])} | "
                f"{_pct(ex[-1])} | {_pct(base.get('mdd'))} | {_pct(dd[0])} ~ {_pct(dd[-1])} |"
            )
    out += [
        "",
        f"## 해마다 ({r.shown}종목 · {r.slips[0]:g}bp)",
        "",
        "| 해 | 계좌 | 코스피 | 계좌 − 코스피 | 최대 낙폭 | 코스피 최대 낙폭 | 평균 투자 비중 | 매수 | 놓친 신호 | 연말 총자산 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for y, s in r.yearly:
        if not s.get("days"):
            continue
        diff = float(s["ret"]) - float(s["k_ret"])  # type: ignore[arg-type]
        out.append(
            f"| {y} | {_pct(s['ret'])} | {_pct(s['k_ret'])} | {_pct(diff)} | {_pct(s['mdd'])} | {_pct(s['k_mdd'])} "
            f"| {_share(s['exposure'])} | {s['trades']} | {s['skipped']} | {_won(s['final'])} |"
        )
    out.append("")
    return "\n".join(out)


def save(out_dir: Path, r: PortfolioResult) -> Path:
    version = f"portfolio-{datetime.now(KST):%Y%m%d-%H%M%S}"
    d = out_dir / version
    d.mkdir(parents=True, exist_ok=True)
    meta = {
        "version": version,
        "condition": r.condition,
        "rule": r.rule.name,
        "capital": r.capital,
        "slots": list(r.slots),
        "slips": list(r.slips),
        "costs": r.p.as_dict(),
        "periods": {k: list(v) for k, v in r.periods.items()},
        "signals": r.n_signals,
        "chosen": r.chosen,
        "shown": r.shown,
        "reason": r.reason,
        "holdout_pass": r.holdout_pass,
        "table": {f"{n}@{slip:g}bp": v for (n, slip), v in r.table.items()},
        "yearly": [{"year": y, **s} for y, s in r.yearly],
        "random": r.random_runs,
        "data": r.data,
    }
    (d / "result.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["date,kospi," + ",".join(f"slots{n}" for n in r.slots)]
    for i, day in enumerate(r.days.tolist()):
        vals = ",".join(f"{r.equity[n][i]:.0f}" for n in r.slots)
        lines.append(f"{day},{r.index_close[i]:.2f},{vals}")
    (d / "equity.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (d / "report.md").write_text(report_markdown(r, version), encoding="utf-8")
    return d
