"""스윙(며칠 보유) 백테스트 (`trader swing backtest`) — 코스피를 그냥 들고 있는 것보다 나은가.

기간 나누기 (날짜 순서):
    [ 개발 구간 (start ~) ............................ ][ 최종 확인 (마지막 holdout_frac) ][ 이미 본 기간 (exclude_from ~, 참고만) ]
- 개발 구간: 매수 조건 × 청산 규칙 조합을 모두 평가한다. 거래는 최종 확인 구간 시작 전에 청산된 것만
- walk-forward: 개발 구간 안에서 해마다 "그 전 해까지 청산된 거래"로 고른 설정을 그 해에 적용한 성과
- 최종 확인: 개발 구간 전체로 고른 설정 하나를 마지막에 한 번만 본다
- 이미 본 기간: 1분봉 학습(2026-11-30)에서 최종 확인으로 쓴 기간 — 고르는 데도 확인에도 쓰지 않고 참고로만 보인다

고르는 기준: 거래 수 ≥ `min_trades` 이고 **슬리피지 `stress_bps`(20bp) 에서도 코스피 대비 초과 수익 > 0** 인 것 중
기본 슬리피지 초과 수익이 가장 큰 것. 없으면 "실전 후보 없음".
초과 수익 = 거래 순수익 − 같은 기간(매수일 시가 → 청산일 종가) 코스피 수익률.
같은 종목은 보유 중에 다시 사지 않는다. 동시 보유 한도·자금 배분은 따지지 않는 거래당 근사다.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from trader.clock import KST
from trader.ml.labels import STOP, TAKE, TIMEOUT, LabelParams
from trader.swing.daily import Daily, Indicators, clean, indicators, read_daily
from trader.swing.exits import ExitRule, outcomes

F = npt.NDArray[np.float64]
Mask = npt.NDArray[np.bool_]
Stats = dict[str, float | int | None]

HOLDS = (3, 5, 10, 20)
ATR_COMBOS: tuple[tuple[float | None, float | None], ...] = ((None, None), (1.5, 3.0), (2.0, 4.0), (3.0, 6.0))
MARKET_FILTER = " + 코스피 60일선 위"
ALL = "전부 (조건 없음)"


def exit_rules() -> list[ExitRule]:
    return [ExitRule(h, s, t) for s, t in ATR_COMBOS for h in HOLDS]


def base_conditions(ind: Indicators, close: F) -> dict[str, Mask]:
    """판단일 장 마감 기준 매수 조건 (그날까지의 값만). nan 비교는 False."""
    with np.errstate(invalid="ignore"):
        return {
            ALL: np.ones(len(close), dtype=bool),
            "추세 (종가 > 20일선 > 60일선)": (close > ind.sma20) & (ind.sma20 > ind.sma60),
            "눌림 (60일선 위 · 5일 −5% 이하)": (close > ind.sma60) & (ind.ret5 <= -0.05),
            "돌파 (20일 최고 종가 넘음 · 거래량 1.5배)": (close > ind.high20) & (ind.vol_ratio >= 1.5),
            "과매도 (RSI14 < 30)": ind.rsi < 30,
        }


def conditions(ind: Indicators, close: F, market_up: Mask) -> dict[str, Mask]:
    base = base_conditions(ind, close)
    out = dict(base)
    for name, m in base.items():
        out[name + MARKET_FILTER] = m & market_up
    return out


# ── 지수 ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Index:
    date: npt.NDArray[np.int32]
    open: F
    close: F
    up: Mask  # 종가 > 60일 평균

    def market_up(self, dates: npt.NDArray[np.int32]) -> Mask:
        """그날(판단일) 코스피가 60일선 위인가. 지수 없는 날은 False."""
        pos = np.searchsorted(self.date, dates)
        pos_c = np.clip(pos, 0, len(self.date) - 1)
        out: Mask = (self.date[pos_c] == dates) & self.up[pos_c]
        return out

    def ret(self, entry_dates: npt.NDArray[np.int32], exit_dates: npt.NDArray[np.int32]) -> F:
        """매수일 시가 → 청산일 종가 수익률. 그날 지수가 없으면 nan."""
        out = np.full(len(entry_dates), np.nan)
        if len(self.date) == 0:
            return out
        a = np.clip(np.searchsorted(self.date, entry_dates), 0, len(self.date) - 1)
        b = np.clip(np.searchsorted(self.date, exit_dates), 0, len(self.date) - 1)
        ok = (self.date[a] == entry_dates) & (self.date[b] == exit_dates)
        out[ok] = self.close[b[ok]] / self.open[a[ok]] - 1
        return out


def load_index(path: Path) -> Index:
    d = read_daily(path)
    keep = (d.open > 0) & (d.close > 0)
    close = d.close[keep]
    sma60 = np.full(len(close), np.nan)
    if len(close) >= 60:
        c = np.concatenate([[0.0], np.cumsum(close)])
        sma60[59:] = (c[60:] - c[:-60]) / 60
    with np.errstate(invalid="ignore"):
        up = close > sma60
    return Index(d.date[keep], d.open[keep], close, up)


# ── 거래 목록 ────────────────────────────────────────────────────────────────


@dataclass
class Trades:
    settings: list[tuple[str, ExitRule]]  # (매수 조건, 청산 규칙)
    setting: npt.NDArray[np.int32]
    sym: npt.NDArray[np.int16]
    signal_date: npt.NDArray[np.int32]
    entry_date: npt.NDArray[np.int32]
    exit_date: npt.NDArray[np.int32]
    entry: F
    exit: F
    cls: npt.NDArray[np.int8]
    days: npt.NDArray[np.int16]  # 보유 거래일 (매수일 포함)
    index_ret: F
    symbols: list[str]
    _cache: dict[Any, F] = field(default_factory=dict, repr=False)

    def __len__(self) -> int:
        return len(self.setting)

    def net(self, p: LabelParams, slippage_bps: float) -> F:
        """거래별 비용 차감 수익률 (한 번 계산해 둔다 — 거래가 수백만 건이다)."""
        key = ("net", p.commission_buy, p.commission_sell, p.sell_tax, slippage_bps)
        if key not in self._cache:
            slip = slippage_bps / 10000
            cost_in = self.entry * (1 + slip) * (1 + float(p.commission_buy))
            got = self.exit * (1 - slip) * (1 - float(p.commission_sell) - float(p.sell_tax))
            self._cache[key] = got / cost_in - 1
        return self._cache[key]

    def gross(self) -> F:
        if "gross" not in self._cache:
            self._cache["gross"] = self.exit / self.entry - 1
        return self._cache["gross"]

    def setting_name(self, k: int) -> str:
        cond, rule = self.settings[k]
        return f"{cond} · {rule.name}"


def _non_overlapping(signals: npt.NDArray[np.intp], exit_idx: npt.NDArray[np.int64]) -> list[int]:
    """보유 중에는 다시 사지 않는다 — 청산일(그날 장 마감 판단)부터 다음 매수 판단."""
    taken: list[int] = []
    free_from = -1
    for i in signals.tolist():
        if i >= free_from:
            taken.append(i)
            free_from = int(exit_idx[i])
    return taken


LIQUIDITY_DAYS = 60


def liquidity_top(series: list[Daily], top: int) -> list[Mask]:
    """판단일마다 그날까지 60거래일 평균 거래대금(종가×거래량) 상위 `top` 종목 = True. top ≤ 0 이면 모두 True.

    그날 알 수 있는 값만 쓴다 — "지금 큰 종목" 으로 과거를 고르는 편향을 줄인다.
    """
    if top <= 0:
        return [np.ones(len(d), dtype=bool) for d in series]
    tvs = []
    for d in series:
        tv = d.close * d.volume
        m = np.full(len(d), np.nan)
        if len(d) >= LIQUIDITY_DAYS:
            c = np.concatenate([[0.0], np.cumsum(tv)])
            m[LIQUIDITY_DAYS - 1 :] = (c[LIQUIDITY_DAYS:] - c[:-LIQUIDITY_DAYS]) / LIQUIDITY_DAYS
        tvs.append(m)
    sid = np.concatenate([np.full(len(d), i, dtype=np.int32) for i, d in enumerate(series)])
    pos = np.concatenate([np.arange(len(d)) for d in series])
    dates = np.concatenate([d.date for d in series])
    tv_all = np.concatenate(tvs)
    ok = np.isfinite(tv_all)
    sid, pos, dates, tv_all = sid[ok], pos[ok], dates[ok], tv_all[ok]
    order = np.lexsort((-tv_all, dates))  # 날짜순, 같은 날은 거래대금 큰 순
    d_sorted = dates[order]
    first_of_day = np.flatnonzero(np.concatenate([[True], d_sorted[1:] != d_sorted[:-1]]))
    group_start = np.repeat(first_of_day, np.diff(np.concatenate([first_of_day, [len(order)]])))
    rank = np.arange(len(order)) - group_start
    out = [np.zeros(len(d), dtype=bool) for d in series]
    chosen = order[rank < top]
    for s_i, i in zip(sid[chosen].tolist(), pos[chosen].tolist(), strict=True):
        out[s_i][i] = True
    return out


def build_trades(
    series: list[Daily],
    index: Index,
    *,
    start: int,
    rules: list[ExitRule] | None = None,
    eligible: list[Mask] | None = None,
    progress: Callable[[str], None] = lambda _: None,
) -> Trades:
    rules = rules or exit_rules()
    settings: list[tuple[str, ExitRule]] = []
    key: dict[tuple[str, ExitRule], int] = {}
    names = ("setting", "sym", "i", "e", "entry", "exit", "cls", "sig", "ent_d", "ex_d")
    cols: dict[str, list[Any]] = {k: [] for k in names}
    for s_i, d in enumerate(series):
        if s_i and s_i % 200 == 0:
            progress(f"  거래 만드는 중 {s_i}/{len(series)}종목")
        ind = indicators(d)
        conds = conditions(ind, d.close, index.market_up(d.date))
        in_range = d.date >= start
        if eligible is not None:
            in_range = in_range & eligible[s_i]
        for rule in rules:
            oc = outcomes(d, ind.atr, rule)
            ok = in_range & (oc.cls >= 0)
            for cond, mask in conds.items():
                k = key.setdefault((cond, rule), len(settings))
                if k == len(settings):
                    settings.append((cond, rule))
                taken = _non_overlapping(np.flatnonzero(mask & ok), oc.exit_idx)
                if not taken:
                    continue
                t = np.array(taken, dtype=np.int64)
                cols["setting"].append(np.full(len(t), k, dtype=np.int32))
                cols["sym"].append(np.full(len(t), s_i, dtype=np.int16))
                cols["i"].append(t)
                cols["e"].append(oc.exit_idx[t])
                cols["entry"].append(oc.entry[t])
                cols["exit"].append(oc.exit[t])
                cols["cls"].append(oc.cls[t])
                cols["sig"].append(d.date[t])
                cols["ent_d"].append(d.date[t + 1])
                cols["ex_d"].append(d.date[oc.exit_idx[t]])

    def cat(name: str, dtype: Any) -> Any:
        return np.concatenate(cols[name]).astype(dtype) if cols[name] else np.zeros(0, dtype=dtype)

    sym = cat("sym", np.int16)
    i, e = cat("i", np.int64), cat("e", np.int64)
    sig, ent_d, ex_d = cat("sig", np.int32), cat("ent_d", np.int32), cat("ex_d", np.int32)
    return Trades(
        settings=settings,
        setting=cat("setting", np.int32),
        sym=sym,
        signal_date=sig,
        entry_date=ent_d,
        exit_date=ex_d,
        entry=cat("entry", np.float64),
        exit=cat("exit", np.float64),
        cls=cat("cls", np.int8),
        days=(e - i).astype(np.int16),
        index_ret=index.ret(ent_d, ex_d),
        symbols=[d.symbol for d in series],
    )


# ── 성과 ─────────────────────────────────────────────────────────────────────


def stats(t: Trades, sel: Mask, p: LabelParams, slips: tuple[float, float]) -> Stats:
    base, stress = slips
    n = int(sel.sum())
    if n == 0:
        return {"n": 0}
    order = np.argsort(t.exit_date[sel], kind="mergesort")
    net = t.net(p, base)[sel]
    net_s = t.net(p, stress)[sel]
    idx = t.index_ret[sel]
    gains, losses = net[net > 0].sum(), -net[net < 0].sum()
    eq = np.cumsum(net[order])
    peak = np.maximum.accumulate(np.concatenate([[0.0], eq]))[1:]
    cls = t.cls[sel]
    return {
        "n": n,
        "win": float((net > 0).mean()),
        "take": float((cls == TAKE).mean()),
        "stop": float((cls == STOP).mean()),
        "timeout": float((cls == TIMEOUT).mean()),
        "gross": float(t.gross()[sel].mean()),
        "net": float(net.mean()),
        "net_s": float(net_s.mean()),
        "index": float(np.nanmean(idx)),
        "excess": float(np.nanmean(net - idx)),
        "excess_s": float(np.nanmean(net_s - idx)),
        "pf": float(gains / losses) if losses > 0 else None,
        "mdd": float((peak - eq).max()),
        "days": float(t.days[sel].mean()),
    }


@dataclass(frozen=True)
class Periods:
    start: int
    holdout_start: int
    exclude_from: int
    end: int

    def dev(self, t: Trades) -> Mask:
        return (t.signal_date >= self.start) & (t.exit_date < self.holdout_start)

    def holdout(self, t: Trades) -> Mask:
        return (t.entry_date >= self.holdout_start) & (t.exit_date < self.exclude_from)

    def seen(self, t: Trades) -> Mask:
        return t.entry_date >= self.exclude_from


def split_periods(
    index_dates: npt.NDArray[np.int32], *, start: int, exclude_from: int, holdout_frac: float
) -> Periods:
    days = index_dates[(index_dates >= start) & (index_dates < exclude_from)]
    if len(days) < 250:
        raise ValueError(f"기간이 너무 짧다: 지수 {len(days)}일 (최소 250일)")
    n_hold = max(1, int(len(days) * holdout_frac))
    return Periods(start, int(days[-n_hold]), exclude_from, int(index_dates[-1]))


def pick(
    t: Trades, sel: Mask, p: LabelParams, slips: tuple[float, float], min_trades: int
) -> tuple[int | None, int | None]:
    """(고른 설정, 참고용 — 후보가 없을 때 기본 슬리피지 초과 수익이 가장 큰 설정)."""
    k = len(t.settings)
    ok = sel & np.isfinite(t.index_ret)
    if not ok.any():
        return None, None
    ex = t.net(p, slips[0]) - t.index_ret
    ex_s = t.net(p, slips[1]) - t.index_ret
    n = np.bincount(t.setting[ok], minlength=k)
    with np.errstate(invalid="ignore", divide="ignore"):
        m10 = np.bincount(t.setting[ok], weights=ex[ok], minlength=k) / n
        m20 = np.bincount(t.setting[ok], weights=ex_s[ok], minlength=k) / n
    enough = n >= min_trades
    fallback = int(np.nanargmax(np.where(enough, m10, -np.inf))) if enough.any() else None
    cand = enough & (m20 > 0)
    chosen = int(np.nanargmax(np.where(cand, m10, -np.inf))) if cand.any() else None
    return chosen, fallback


@dataclass
class WfYear:
    year: int
    setting: int | None
    stats: Stats
    baseline: Stats  # 같은 청산 규칙, 조건 없음


@dataclass
class Result:
    p: LabelParams
    slips: tuple[float, float]
    periods: Periods
    min_trades: int
    trades: Trades
    dev: dict[int, Stats]
    chosen: int | None
    reason: str
    shown: int | None
    holdout: dict[str, Stats]
    seen: dict[str, Stats]
    wf: list[WfYear]
    wf_total: Stats
    yearly: list[tuple[int, Stats, Stats]]  # (해, 고른 설정, 같은 청산·조건 없음)
    data: dict[str, Any]

    @property
    def holdout_pass(self) -> bool:
        """고른 설정이 최종 확인 구간에서도 슬리피지 민감도까지 코스피를 이겼나."""
        if self.chosen is None:
            return False
        s = self.holdout.get(self.trades.setting_name(self.chosen), {})
        return bool((s.get("n") or 0) > 0 and (s.get("excess_s") or 0) > 0)


def _baseline_of(t: Trades, k: int) -> int:
    _, rule = t.settings[k]
    return t.settings.index((ALL, rule))


def _year(d: npt.NDArray[np.int32]) -> npt.NDArray[np.int32]:
    return (d // 10000).astype(np.int32)


def walk_forward(
    t: Trades,
    per: Periods,
    p: LabelParams,
    slips: tuple[float, float],
    min_trades: int,
    *,
    warmup_years: int = 2,
) -> tuple[list[WfYear], Stats]:
    dev = per.dev(t)
    first = per.start // 10000 + warmup_years
    last = per.holdout_start // 10000
    years: list[WfYear] = []
    picked = np.zeros(len(t), dtype=bool)
    for y in range(first, last + 1):
        train = dev & (t.exit_date < y * 10000 + 101)
        test_rows = dev & (_year(t.entry_date) == y)
        k, _ = pick(t, train, p, slips, min_trades)
        if k is None:
            years.append(WfYear(y, None, {"n": 0}, {"n": 0}))
            continue
        m = test_rows & (t.setting == k)
        picked |= m
        b = test_rows & (t.setting == _baseline_of(t, k))
        years.append(WfYear(y, k, stats(t, m, p, slips), stats(t, b, p, slips)))
    return years, stats(t, picked, p, slips)


def run(
    series: list[Daily],
    index: Index,
    p: LabelParams,
    *,
    slips: tuple[float, float] = (10.0, 20.0),
    start: int = 20140701,
    exclude_from: int = 20260814,
    holdout_frac: float = 0.15,
    min_trades: int = 200,
    universe_top: int = 0,
    progress: Callable[[str], None] = lambda _: None,
) -> Result:
    series = [d for d in (clean(d) for d in series) if len(d) > 0]
    per = split_periods(index.date, start=start, exclude_from=exclude_from, holdout_frac=holdout_frac)
    progress(
        f"개발 {per.start}~{per.holdout_start} 전 · 최종 확인 {per.holdout_start}~{per.exclude_from} 전 · "
        f"이미 본 기간 {per.exclude_from}~{per.end} (참고)"
    )
    eligible = liquidity_top(series, universe_top) if universe_top > 0 else None
    t = build_trades(series, index, start=start, eligible=eligible, progress=progress)
    progress(f"설정 {len(t.settings)}개 · 거래 {len(t)}건")
    dev = per.dev(t)
    dev_stats = {k: stats(t, dev & (t.setting == k), p, slips) for k in range(len(t.settings))}
    chosen, fallback = pick(t, dev, p, slips, min_trades)
    if chosen is None:
        reason = f"슬리피지 {slips[1]:g}bp 에서도 코스피 대비 초과 수익이 남고 거래가 {min_trades}건 이상인 설정이 없다"
    else:
        reason = f"슬리피지 {slips[1]:g}bp 에서도 코스피를 이긴 설정 중 {slips[0]:g}bp 초과 수익이 가장 크다"
    shown = chosen if chosen is not None else fallback
    progress(f"개발 구간 결론: {reason}")
    wf, wf_total = walk_forward(t, per, p, slips, min_trades)

    holdout: dict[str, Stats] = {}
    seen: dict[str, Stats] = {}
    yearly: list[tuple[int, Stats, Stats]] = []
    if shown is not None:
        cond, rule = t.settings[shown]
        compare = {
            t.setting_name(shown): shown,
            f"{ALL} · {rule.name}": _baseline_of(t, shown),
        }
        if rule.stop_mult is not None:
            compare[f"{cond} · 보유 {rule.hold}일"] = t.settings.index((cond, ExitRule(rule.hold)))
        h, s = per.holdout(t), per.seen(t)
        for name, k in compare.items():
            holdout[name] = stats(t, h & (t.setting == k), p, slips)
            seen[name] = stats(t, s & (t.setting == k), p, slips)
        b = _baseline_of(t, shown)
        for y in sorted(set(_year(t.entry_date[t.setting == shown]).tolist())):
            in_y = _year(t.entry_date) == y
            yearly.append(
                (
                    y,
                    stats(t, in_y & (t.setting == shown), p, slips),
                    stats(t, in_y & (t.setting == b), p, slips),
                )
            )
    data = {
        "symbols": [d.symbol for d in series],
        "first": {d.symbol: int(d.date[0]) for d in series if len(d)},
        "clipped": sum(d.clipped for d in series),
        "halted": sum(d.halted for d in series),
        "index": [int(index.date[0]), int(index.date[-1])],
        "universe_top": universe_top,
    }
    return Result(
        p,
        slips,
        per,
        min_trades,
        t,
        dev_stats,
        chosen,
        reason,
        shown,
        holdout,
        seen,
        wf,
        wf_total,
        yearly,
        data,
    )


# ── 보고서 ───────────────────────────────────────────────────────────────────


def _pct(v: Any, digits: int = 2) -> str:
    return "—" if v is None else f"{v * 100:+.{digits}f}%"


def _share(v: Any) -> str:
    return "—" if v is None else f"{v * 100:.0f}%"


def _num(v: Any, digits: int = 2) -> str:
    return "—" if v is None else f"{v:.{digits}f}"


def _row(name: str, s: Stats) -> str:
    if not s.get("n"):
        return f"| {name} | 0 | — | — | — | — | — | — | — | — | — |"
    return (
        f"| {name} | {s['n']} | {_share(s['win'])} | {_share(s['take'])}/{_share(s['stop'])}/{_share(s['timeout'])} | "
        f"{_pct(s['gross'])} | {_pct(s['net'])} | {_pct(s['net_s'])} | {_pct(s['index'])} | "
        f"**{_pct(s['excess'])}** | {_pct(s['excess_s'])} | {_num(s['days'], 1)} |"
    )


def _header(first: str = "설정") -> list[str]:
    return [
        f"| {first} | 거래 수 | 순수익 > 0 | 목표/손절/만료 | 비용 전 | 순수익 10bp | 순수익 20bp | 같은 기간 코스피 | "
        "코스피 대비 10bp | 코스피 대비 20bp | 평균 보유일 |",
        "|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|",
    ]


def report_markdown(r: Result, version: str) -> str:
    p, per, t = r.p, r.periods, r.trades
    base, stress = (f"{s:g}bp" for s in r.slips)
    lines = [
        f"# 스윙 백테스트 {version}",
        "",
        f"- 데이터: 일봉 {len(r.data['symbols'])}종목 (수정주가), 코스피 {r.data['index'][0]}~{r.data['index'][1]}. "
        f"가격제한폭 밖 고·저가 {r.data['clipped']}일 잘라 씀, 거래정지 {r.data['halted']}일 뺌",
        "- 매매: 장 마감 뒤 판단 → 다음 거래일 시가 매수 → 손절·목표(일봉 ATR14 배수, 같은 날 둘 다면 손절, 시가 갭은 시가) 또는 최대 보유일 종가",
        f"- 비용: 매수 수수료 {p.commission_buy} · 매도 수수료 {p.commission_sell} · 거래세 {p.sell_tax} · 슬리피지 {base} (민감도 {stress})",
        f"- 기간: 개발 {per.start}~ (최종 확인 전 청산) · **최종 확인 {per.holdout_start}~{per.exclude_from} 전 (마지막에 한 번만)** · "
        f"이미 본 기간 {per.exclude_from}~{per.end} 은 참고만",
        "- **코스피 대비** = 거래 순수익 − 같은 기간(매수일 시가 → 청산일 종가) 코스피 수익률. 이게 0 보다 커야 지수를 그냥 사는 것보다 낫다",
        (
            f"- 매수 대상: 판단일마다 그날까지 60거래일 평균 거래대금 상위 **{r.data['universe_top']}종목** "
            "(그날 알 수 있는 값으로 고른다). 남는 편향: 상장폐지 종목은 목록에 없어 빠진다"
            if r.data.get("universe_top")
            else "- 주의: 종목은 지금 시점에 고른 것이라(살아남은·커진 종목) 결과가 실제보다 좋게 나올 수 있다"
        ),
        "- 동시 보유 한도·자금 배분은 따지지 않은 거래당 평균이다. 코스닥 종목도 코스피와 비교한다",
        "",
        "## 결론",
        "",
    ]
    if r.chosen is None:
        lines.append(
            f"**실전 후보 없음** — {r.reason}."
            + (
                " 아래 최종 확인은 참고로 개발 구간 10bp 초과 수익이 가장 컸던 설정이다."
                if r.shown is not None
                else ""
            )
        )
    else:
        lines.append(f"고른 설정: **{t.setting_name(r.chosen)}** — {r.reason}.")
        h = r.holdout.get(t.setting_name(r.chosen), {})
        verdict = "**통과**" if r.holdout_pass else "**실패 — 실전 후보 아님**"
        lines += [
            "",
            f"최종 확인 구간: 코스피 대비 {base} {_pct(h.get('excess'))}, {stress} {_pct(h.get('excess_s'))} "
            f"(거래 {h.get('n', 0)}건) → {verdict}",
        ]
    lines += [
        "",
        f"## 개발 구간 — 코스피 대비({base}) 상위 15개 (거래 {r.min_trades}건 이상)",
        "",
        *_header(),
    ]
    ranked = sorted(
        (k for k, s in r.dev.items() if (s.get("n") or 0) >= r.min_trades),
        key=lambda k: -float(r.dev[k]["excess"] or -1),
    )
    for k in ranked[:15]:
        mark = " ← 고름" if k == r.chosen else ""
        lines.append(_row(t.setting_name(k) + mark, r.dev[k]))
    lines += ["", "### 기준선 — 조건 없이 보유일만", "", *_header()]
    for hold in HOLDS:
        k = t.settings.index((ALL, ExitRule(hold)))
        lines.append(_row(t.setting_name(k), r.dev[k]))

    lines += [
        "",
        "## walk-forward — 해마다 그 전 해까지로 고른 설정을 그 해에 적용",
        "",
        f"| 해 | 고른 설정 | 거래 수 | 코스피 대비 {base} | 코스피 대비 {stress} | 같은 청산·조건 없음 {base} |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for w in r.wf:
        name = "후보 없음 (매매 안 함)" if w.setting is None else t.setting_name(w.setting)
        lines.append(
            f"| {w.year} | {name} | {w.stats.get('n', 0)} | {_pct(w.stats.get('excess'))} | "
            f"{_pct(w.stats.get('excess_s'))} | {_pct(w.baseline.get('excess'))} |"
        )
    tot = r.wf_total
    lines.append(
        f"| **합계** | | {tot.get('n', 0)} | **{_pct(tot.get('excess'))}** | {_pct(tot.get('excess_s'))} | |"
    )

    if r.shown is not None:
        lines += ["", "## 최종 확인 구간 (고르는 데 쓰지 않은 기간, 한 번만)", "", *_header("비교")]
        for name, s in r.holdout.items():
            lines.append(_row(name, s))
        lines += ["", "## 연도별 — 고른 설정 vs 같은 청산·조건 없음 (매수일 기준)", ""]
        lines += [
            f"| 해 | 거래 수 | 순수익 {base} | 코스피 대비 {base} | 코스피 대비 {stress} | 조건 없음 코스피 대비 {base} |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for y, s, b in r.yearly:
            lines.append(
                f"| {y} | {s.get('n', 0)} | {_pct(s.get('net'))} | {_pct(s.get('excess'))} | {_pct(s.get('excess_s'))} | "
                f"{_pct(b.get('excess'))} |"
            )
        lines += ["", f"## 참고 — 이미 본 기간 {per.exclude_from}~ (판단에 쓰지 않음)", "", *_header("비교")]
        for name, s in r.seen.items():
            lines.append(_row(name, s))
    return "\n".join(lines) + "\n"


def save(out_dir: Path, r: Result) -> Path:
    version = f"swing-{datetime.now(KST):%Y%m%d-%H%M%S}"
    d = out_dir / version
    d.mkdir(parents=True, exist_ok=True)
    t = r.trades
    meta = {
        "version": version,
        "costs": r.p.as_dict(),
        "slips": list(r.slips),
        "periods": {
            "start": r.periods.start,
            "holdout_start": r.periods.holdout_start,
            "exclude_from": r.periods.exclude_from,
            "end": r.periods.end,
        },
        "min_trades": r.min_trades,
        "chosen": None if r.chosen is None else t.setting_name(r.chosen),
        "shown": None if r.shown is None else t.setting_name(r.shown),
        "reason": r.reason,
        "holdout_pass": r.holdout_pass,
        "data": r.data,
        "dev": {t.setting_name(k): s for k, s in r.dev.items()},
        "walk_forward": [
            {
                "year": w.year,
                "setting": None if w.setting is None else t.setting_name(w.setting),
                "stats": w.stats,
            }
            for w in r.wf
        ],
        "walk_forward_total": r.wf_total,
        "holdout": r.holdout,
        "seen": r.seen,
        "yearly": [{"year": y, "chosen": s, "baseline": b} for y, s, b in r.yearly],
    }
    (d / "result.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "report.md").write_text(report_markdown(r, version), encoding="utf-8")
    return d


def load_series(
    data_dir: Path, symbols: list[str], index_path: Path | None = None
) -> tuple[list[Daily], Index]:
    """종목 일봉과 기준 지수(기본 data_dir/index/KOSPI.csv, 다른 일봉 파일도 된다 — 예: 코스피200 ETF)."""
    stock_dir = data_dir / "stocks"
    names = symbols or sorted(p.stem for p in stock_dir.glob("*.csv"))
    missing = [s for s in names if not (stock_dir / f"{s}.csv").exists()]
    if missing:
        raise ValueError(f"일봉 파일이 없다: {', '.join(missing)} (trader ml collect --interval 1d)")
    idx_path = index_path or data_dir / "index" / "KOSPI.csv"
    if not idx_path.exists():
        raise ValueError(f"기준 지수 일봉이 없다: {idx_path}")
    return [read_daily(stock_dir / f"{s}.csv", s) for s in names], load_index(idx_path)
