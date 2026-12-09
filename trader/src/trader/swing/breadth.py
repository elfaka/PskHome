"""시장 폭(과매도 종목 비율) 기준 지수 매수 검증 (`trader swing breadth`).

S-3 포트폴리오 시뮬에서 과매도 신호의 수익은 신호가 한꺼번에 몰린 폭락일에 몰려 있었다.
개별 종목 대신 시장 전체가 과매도일 때 지수(코스피200 ETF 가정)를 사서 며칠 보유하면 나은지 본다.

- 시장 폭: 판단일 장 마감 기준, 그날 거래대금 상위 N종목 중 RSI14 < 30 비율 (그날까지의 값만)
- 비율 ≥ 기준인 날 → 다음 거래일 지수 시가 매수 → 매수일 포함 H거래일째 종가 매도. 보유 중 신호는 무시
- 안 들고 있을 때는 현금 (이자 없음)
- 비교 기준: 같은 보유일로 "아무 날" 산 평균(같은 구간의 모든 날), 그리고 같은 횟수로 겹치지 않게 무작위로 산 것 여러 번
- 조합(기준 × 보유일)은 개발 구간에서만 고르고 최종 확인 구간은 한 번만 본다
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from trader.clock import KST
from trader.ml.labels import LabelParams
from trader.swing.backtest import Index, liquidity_top, split_periods
from trader.swing.daily import Daily, clean, indicators
from trader.swing.portfolio import _mdd, _years

F = npt.NDArray[np.float64]
I64 = npt.NDArray[np.int64]
Stats = dict[str, Any]

THRESHOLDS = (0.10, 0.15, 0.20, 0.30, 0.40)
HOLDS = (5, 10, 20, 40)
RSI_BELOW = 30.0
MIN_STOCKS = 50  # 비율을 낼 최소 종목 수
MIN_ENTRIES = 5
PERIOD_NAMES = {"dev": "개발 구간", "holdout": "최종 확인 구간", "seen": "이미 본 기간 (참고)"}


# ── 시장 폭 ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Breadth:
    ratio: F  # 지수 날짜별 과매도 비율 (계산 못 하면 nan)
    oversold: I64
    total: I64


def market_breadth(
    series: list[Daily], index: Index, *, universe_top: int, min_stocks: int = MIN_STOCKS
) -> Breadth:
    """지수 날짜마다: 그날 매수 대상(거래대금 상위 N, 0 이면 전부) 중 RSI14 < 30 인 종목 비율."""
    eligible = liquidity_top(series, universe_top)
    n = len(index.date)
    over = np.zeros(n, dtype=np.int64)
    total = np.zeros(n, dtype=np.int64)
    for s_i, d in enumerate(series):
        rsi = indicators(d).rsi
        ok = eligible[s_i] & np.isfinite(rsi)
        pos = np.searchsorted(index.date, d.date)
        pos_c = np.clip(pos, 0, n - 1)
        ok &= index.date[pos_c] == d.date
        np.add.at(total, pos_c[ok], 1)
        np.add.at(over, pos_c[ok & (rsi < RSI_BELOW)], 1)
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = np.where(total >= min_stocks, over / np.maximum(total, 1), np.nan)
    return Breadth(ratio, over, total)


# ── 거래 ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Costs:
    buy: float  # 매수 1원당 실제 지출 배수
    sell: float  # 매도 1원당 실제 수령 배수

    @staticmethod
    def of(p: LabelParams, slippage_bps: float) -> Costs:
        slip = slippage_bps / 10000
        return Costs(
            (1 + slip) * (1 + float(p.commission_buy)),
            (1 - slip) * (1 - float(p.commission_sell) - float(p.sell_tax)),
        )


def trade_net(index: Index, i: I64, hold: int, c: Costs) -> F:
    """판단일 위치 i → 다음 날 시가 매수, i + hold 날 종가 매도의 비용 차감 수익률."""
    out: F = index.close[i + hold] * c.sell / (index.open[i + 1] * c.buy) - 1
    return out


def entries(signal: npt.NDArray[np.bool_], hold: int) -> I64:
    """신호 판단일 위치 (보유 중 신호는 무시 — 청산일 장 마감부터 다시 판단). i + hold 가 범위 밖이면 뺀다."""
    out: list[int] = []
    free_from = 0
    last = len(signal) - 1 - hold
    for i in np.flatnonzero(signal).tolist():
        if i > last:
            break
        if i >= free_from:
            out.append(i)
            free_from = i + hold
    return np.array(out, dtype=np.int64)


def random_means(candidates: I64, k: int, hold: int, net_all: F, runs: int, rng: np.random.Generator) -> F:
    """후보 판단일 중 k 번을 겹치지 않게 무작위로 골라 산 평균 수익, runs 번."""
    out = np.full(runs, np.nan)
    if k == 0 or len(candidates) == 0:
        return out
    for r in range(runs):
        taken: list[int] = []
        busy: set[int] = set()
        for i in rng.permutation(candidates).tolist():
            if any(j in busy for j in range(i - hold + 1, i + hold)):
                continue
            taken.append(i)
            busy.add(i)
            if len(taken) == k:
                break
        out[r] = float(net_all[taken].mean())
    return out


# ── 계좌 ─────────────────────────────────────────────────────────────────────


def account_curve(
    index: Index, ent: I64, hold: int, c: Costs, capital: float
) -> tuple[F, npt.NDArray[np.bool_]]:
    """신호 때만 전액 지수, 나머지 현금. (그날 종가 기준 총자산, 그날 지수를 들고 있었나)."""
    n = len(index.date)
    eq = np.full(n, np.nan)
    held = np.zeros(n, dtype=bool)
    cash = capital
    cursor = 0
    for i in ent.tolist():
        eq[cursor : i + 1] = cash
        units = cash / (index.open[i + 1] * c.buy)
        span = slice(i + 1, i + hold + 1)
        eq[span] = units * index.close[span]
        held[span] = True
        cash = units * index.close[i + hold] * c.sell
        eq[i + hold] = cash
        cursor = i + hold + 1
    eq[cursor:] = cash
    return eq, held


def curve_stats(
    dates: npt.NDArray[np.int32],
    eq: F,
    held: npt.NDArray[np.bool_],
    close: F,
    capital: float,
    lo: int,
    hi: int,
) -> Stats:
    sel = np.flatnonzero((dates >= lo) & (dates < hi))
    if len(sel) == 0:
        return {"days": 0}
    a, b = int(sel[0]), int(sel[-1])
    base = eq[a - 1] if a > 0 else capital
    k_base = close[a - 1] if a > 0 else close[a]
    e = np.concatenate([[base], eq[a : b + 1]])
    k = np.concatenate([[k_base], close[a : b + 1]])
    yrs = _years(int(dates[a - 1]) if a > 0 else int(dates[a]), int(dates[b]))
    ret, k_ret = float(e[-1] / e[0] - 1), float(k[-1] / k[0] - 1)
    return {
        "days": len(sel),
        "ret": ret,
        "cagr": float((1 + ret) ** (1 / yrs) - 1) if ret > -1 else -1.0,
        "mdd": _mdd(e),
        "k_ret": k_ret,
        "k_cagr": float((1 + k_ret) ** (1 / yrs) - 1),
        "k_mdd": _mdd(k),
        "in_market": float(held[a : b + 1].mean()),
    }


# ── 실행 ─────────────────────────────────────────────────────────────────────


@dataclass
class BreadthResult:
    p: LabelParams
    slips: tuple[float, float]
    capital: float
    universe_top: int
    periods: dict[str, tuple[int, int]]
    breadth: Breadth
    dates: npt.NDArray[np.int32]
    grid: dict[tuple[float, int], dict[str, Stats]]  # (기준, 보유일) → 구간 → 거래 성과
    chosen: tuple[float, int] | None
    reason: str
    shown: tuple[float, int]
    account: dict[str, dict[str, Stats]]  # 슬리피지 이름 → 구간 → 계좌 성과 (shown)
    trades: list[dict[str, Any]]  # shown 의 거래 목록
    days_over: dict[float, dict[str, int]]  # 기준 → 구간 → 비율이 기준 이상인 날 수
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def holdout_pass(self) -> bool:
        if self.chosen is None:
            return False
        h = self.grid[self.chosen]["holdout"]
        return bool(h.get("n")) and h["excess"] > 0 and h["excess_s"] > 0


def _period_of(
    dates: npt.NDArray[np.int32], periods: dict[str, tuple[int, int]], ent: I64, hold: int
) -> dict[str, I64]:
    sig_d, ent_d, ex_d = dates[ent], dates[ent + 1], dates[ent + hold]
    lo_d, hi_d = periods["dev"]
    lo_h, hi_h = periods["holdout"]
    lo_s, _ = periods["seen"]
    return {
        "dev": ent[(sig_d >= lo_d) & (ex_d < hi_d)],
        "holdout": ent[(ent_d >= lo_h) & (ex_d < hi_h)],
        "seen": ent[ent_d >= lo_s],
    }


def _all_days(
    dates: npt.NDArray[np.int32], periods: dict[str, tuple[int, int]], hold: int, ok: npt.NDArray[np.bool_]
) -> dict[str, I64]:
    """같은 보유일로 "아무 날" 산 경우의 판단일 (구간 규칙은 실제 거래와 같다)."""
    return _period_of(
        dates, periods, np.flatnonzero(ok)[np.flatnonzero(ok) + hold < len(dates)].astype(np.int64), hold
    )


def run_breadth(
    series: list[Daily],
    index: Index,
    p: LabelParams,
    *,
    thresholds: tuple[float, ...] = THRESHOLDS,
    holds: tuple[int, ...] = HOLDS,
    slips: tuple[float, float] = (10.0, 20.0),
    capital: float = 10_000_000,
    start: int = 20140701,
    exclude_from: int = 20260814,
    holdout_frac: float = 0.15,
    universe_top: int = 300,
    random_runs: int = 200,
    seed: int = 7,
    min_stocks: int = MIN_STOCKS,
    fixed: tuple[float, int] | None = None,
    holdout_start: int | None = None,
    progress: Callable[[str], None] = lambda _: None,
) -> BreadthResult:
    if not thresholds or not holds:
        raise ValueError("기준 비율과 보유일을 하나 이상 넣는다")
    series = [d for d in (clean(d) for d in series) if len(d) > 0]
    if fixed is not None and fixed not in {(t, h) for t in thresholds for h in holds}:
        raise ValueError(f"미리 정한 조합 {fixed} 이 기준·보유일 목록에 없다")
    per = split_periods(index.date, start=start, exclude_from=exclude_from, holdout_frac=holdout_frac)
    h_start = per.holdout_start if holdout_start is None else holdout_start
    if not start <= h_start < exclude_from:
        raise ValueError("최종 확인 시작은 시작일과 이미 본 기간 사이여야 한다")
    if fixed is None and h_start == start:
        raise ValueError("개발 구간이 없으면 조합을 미리 정해야 한다 (--fixed)")
    periods = {
        "dev": (per.start, h_start),
        "holdout": (h_start, per.exclude_from),
        "seen": (per.exclude_from, per.end + 1),
    }
    progress(
        f"개발 {per.start}~{h_start} 전 · 최종 확인 {h_start}~{per.exclude_from} 전 · "
        f"이미 본 기간 {per.exclude_from}~{per.end} (참고)"
    )
    br = market_breadth(series, index, universe_top=universe_top, min_stocks=min_stocks)
    dates = index.date
    valid = np.isfinite(br.ratio) & (dates >= start) & np.isfinite(index.open) & (index.open > 0)
    progress(f"시장 폭 계산: {int(valid.sum())}일, 최대 {np.nanmax(br.ratio[valid]) * 100:.0f}%")
    costs = {slip: Costs.of(p, slip) for slip in slips}
    rng = np.random.default_rng(seed)

    grid: dict[tuple[float, int], dict[str, Stats]] = {}
    for hold in holds:
        base_days = _all_days(dates, periods, hold, valid)
        net_all = {slip: np.full(len(dates), np.nan) for slip in slips}
        idx_ok = np.flatnonzero(valid)
        idx_ok = idx_ok[idx_ok + hold < len(dates)]
        for slip in slips:
            net_all[slip][idx_ok] = trade_net(index, idx_ok, hold, costs[slip])
        for thr in thresholds:
            with np.errstate(invalid="ignore"):
                sig = valid & (br.ratio >= thr)
            ent = entries(sig, hold)
            by = _period_of(dates, periods, ent, hold)
            grid[(thr, hold)] = {}
            for name, e in by.items():
                b = base_days[name]
                n = len(e)
                base, base_s = (
                    (float(np.nanmean(net_all[slips[0]][b])), float(np.nanmean(net_all[slips[1]][b])))
                    if len(b)
                    else (math.nan, math.nan)  # 빈 구간 (개발 구간 없이 미리 정한 조합만 볼 때)
                )
                if n == 0:
                    grid[(thr, hold)][name] = {"n": 0, "base": base, "base_s": base_s}
                    continue
                net, net_s = net_all[slips[0]][e], net_all[slips[1]][e]
                rand = random_means(b, n, hold, net_all[slips[0]], random_runs, rng)
                grid[(thr, hold)][name] = {
                    "n": n,
                    "net": float(net.mean()),
                    "net_s": float(net_s.mean()),
                    "win": float((net > 0).mean()),
                    "worst": float(net.min()),
                    "base": base,
                    "base_s": base_s,
                    "excess": float(net.mean()) - base,
                    "excess_s": float(net_s.mean()) - base_s,
                    "rand_pct": float(np.mean(rand < net.mean())) if np.isfinite(rand).any() else None,
                    "rand_mid": float(np.nanmedian(rand)) if np.isfinite(rand).any() else None,
                }
        progress(f"  보유 {hold}일 끝")

    ok = [
        (s["excess"], key)
        for key, v in grid.items()
        if (s := v["dev"]).get("n", 0) >= MIN_ENTRIES and s["excess_s"] > 0
    ]
    chosen: tuple[float, int] | None
    if fixed is not None:
        chosen = fixed
        reason = "검증 전에 미리 정한 조합이다 (이 실행의 결과로 고르지 않았다)"
    elif ok:
        chosen = max(ok)[1]
        reason = (
            f"개발 구간 진입 {MIN_ENTRIES}번 이상, 슬리피지 {slips[1]:g}bp 에서도 같은 보유일 아무 날 평균보다 높은 것 중 "
            f"{slips[0]:g}bp 초과가 가장 크다"
        )
    else:
        chosen = None
        reason = f"개발 구간에서 진입 {MIN_ENTRIES}번 이상이면서 {slips[1]:g}bp 에도 아무 날 평균보다 나은 조합이 없다"
    shown = chosen or max(grid, key=lambda k: grid[k]["dev"].get("excess", -9.0))

    thr, hold = shown
    with np.errstate(invalid="ignore"):
        ent = entries(valid & (br.ratio >= thr), hold)
    account: dict[str, dict[str, Stats]] = {}
    for slip in slips:
        eq, held = account_curve(index, ent, hold, costs[slip], capital)
        keep = dates >= start
        account[f"{slip:g}bp"] = {
            name: curve_stats(dates[keep], eq[keep], held[keep], index.close[keep], capital, lo, hi)
            for name, (lo, hi) in periods.items()
        }
    net = trade_net(index, ent, hold, costs[slips[0]]) if len(ent) else np.zeros(0)
    trades = [
        {
            "signal": int(dates[i]),
            "entry": int(dates[i + 1]),
            "exit": int(dates[i + hold]),
            "ratio": float(br.ratio[i]),
            "net": float(r),
            "kospi_before": float(index.close[i] / index.close[max(i - 20, 0)] - 1),
        }
        for i, r in zip(ent.tolist(), net.tolist(), strict=True)
    ]
    days_over: dict[float, dict[str, int]] = {}
    for t in thresholds:
        with np.errstate(invalid="ignore"):
            m = valid & (br.ratio >= t)
        days_over[t] = {
            name: int((m & (dates >= lo) & (dates < hi)).sum()) for name, (lo, hi) in periods.items()
        }

    return BreadthResult(
        p=p,
        slips=slips,
        capital=capital,
        universe_top=universe_top,
        periods=periods,
        breadth=br,
        dates=dates,
        grid=grid,
        chosen=chosen,
        reason=reason,
        shown=shown,
        account=account,
        trades=trades,
        days_over=days_over,
        data={"symbols": len(series), "random_runs": random_runs, "fixed": fixed is not None},
    )


# ── 보고서 ───────────────────────────────────────────────────────────────────


def _pct(v: Any, digits: int = 2) -> str:
    return "-" if v is None else f"{float(v) * 100:+.{digits}f}%"


def _share(v: Any) -> str:
    return "-" if v is None else f"{float(v) * 100:.0f}%"


def _setting(key: tuple[float, int]) -> str:
    return f"과매도 비율 ≥ {key[0] * 100:g}% · 보유 {key[1]}일"


def _ymd(v: int) -> str:
    return f"{v // 10000}-{v // 100 % 100:02d}-{v % 100:02d}"


def report_markdown(r: BreadthResult, version: str) -> str:
    lo_d, hi_d = r.periods["dev"]
    lo_h, hi_h = r.periods["holdout"]
    lo_s, _ = r.periods["seen"]
    out = [
        f"# 시장 폭 검증 {version}",
        "",
        f"- 시장 폭 = 판단일 장 마감 기준, 그날 거래대금 상위 {r.universe_top}종목 중 RSI14 < 30 비율 ({r.data['symbols']}종목 일봉)",
        "- 매매: 비율 ≥ 기준인 날 → 다음 거래일 코스피 시가 매수(코스피200 ETF 가정) → 매수일 포함 보유일째 종가 매도. "
        "보유 중 신호는 무시, 나머지는 현금",
        f"- 비용: 매수 수수료 {r.p.commission_buy} · 매도 수수료 {r.p.commission_sell} · 거래세 {r.p.sell_tax} · "
        f"슬리피지 {r.slips[0]:g}bp (민감도 {r.slips[1]:g}bp)",
        f"- 기간: 개발 {lo_d}~{hi_d} 전 · **최종 확인 {lo_h}~{hi_h} 전** · 이미 본 기간 {lo_s}~ 는 참고만",
        "- **아무 날 평균** = 같은 구간에서 매일 사서 같은 보유일 들고 판 평균. **초과** = 거래 평균 − 아무 날 평균. "
        f"**무작위 상위** = 같은 횟수로 겹치지 않게 아무 날 산 것 {r.data['random_runs']}번 중 실제보다 못한 비율",
        "- 한계: 2014년 이후 큰 폭락이 몇 번 없어 진입이 적다 — 통과해도 '가능성 있음' 정도. 지수 배당·ETF 보수·추적 오차 없음. "
        "상장폐지 종목이 빠져 비율이 낮게 잡힐 수 있다",
        "",
        "## 결론",
        "",
    ]
    if r.chosen is None:
        out.append(f"고른 조합 없음 — {r.reason}. 아래는 참고로 {_setting(r.shown)}.")
    else:
        h = r.grid[r.chosen]["holdout"]
        verdict = "**통과**" if r.holdout_pass else "**실패 → 실전 후보 아님**"
        h_n = int(r.grid[r.chosen]["holdout"].get("n", 0))
        if r.holdout_pass and h_n < MIN_ENTRIES:
            verdict += f" — 단, 진입이 {h_n}번뿐이라 통계적으로는 판단하기 어렵다 (우연일 수 있다)"
        word = "미리 정한 조합" if r.data.get("fixed") else "고른 조합"
        out.append(f"{word}: **{_setting(r.chosen)}** — {r.reason}.")
        out.append("")
        if h.get("n"):
            out.append(
                f"최종 확인 구간: 진입 {h['n']}번, 거래당 {_pct(h['net'])} (아무 날 평균 {_pct(h['base'])}), "
                f"초과 {r.slips[0]:g}bp {_pct(h['excess'])} · {r.slips[1]:g}bp {_pct(h['excess_s'])}, "
                f"무작위 상위 {_share(h['rand_pct'])} → {verdict}"
            )
        else:
            out.append(f"최종 확인 구간: 진입 0번 → {verdict} (판단할 거래가 없다)")
    out += [
        "",
        "## 과매도 비율이 기준 이상인 날 수",
        "",
        "| 기준 | 개발 구간 | 최종 확인 구간 | 이미 본 기간 |",
        "|---|---:|---:|---:|",
    ]
    for thr, cnt in r.days_over.items():
        out.append(f"| ≥ {thr * 100:g}% | {cnt['dev']} | {cnt['holdout']} | {cnt['seen']} |")
    for name in ("dev", "holdout", "seen"):
        if r.periods[name][0] >= r.periods[name][1]:
            continue
        out += [
            "",
            f"## {PERIOD_NAMES[name]} — 거래당",
            "",
            "| 조합 | 진입 | 이긴 거래 | 거래당 10bp | 거래당 20bp | 아무 날 평균 | 초과 10bp | 초과 20bp | 무작위 상위 | 가장 나쁜 거래 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for key, by_period in r.grid.items():
            s = by_period[name]
            mark = " ← 고름" if key == r.chosen else ""
            if not s.get("n"):
                out.append(f"| {_setting(key)}{mark} | 0 | - | - | - | {_pct(s['base'])} | - | - | - | - |")
                continue
            out.append(
                f"| {_setting(key)}{mark} | {s['n']} | {_share(s['win'])} | {_pct(s['net'])} | {_pct(s['net_s'])} "
                f"| {_pct(s['base'])} | **{_pct(s['excess'])}** | {_pct(s['excess_s'])} | {_share(s['rand_pct'])} "
                f"| {_pct(s['worst'])} |"
            )
    out += [
        "",
        f"## 계좌 기준 — {_setting(r.shown)} (신호 때만 전액 지수, 나머지 현금)",
        "",
        "| 구간 · 슬리피지 | 총수익 | 연평균 | 최대 낙폭 | 투자 기간 | 코스피 총수익 | 코스피 연평균 | 코스피 최대 낙폭 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name in ("dev", "holdout", "seen"):
        for slip, acc in r.account.items():
            s = acc[name]
            if not s.get("days"):
                continue
            out.append(
                f"| {PERIOD_NAMES[name]} · {slip} | {_pct(s['ret'], 1)} | {_pct(s['cagr'], 1)} | {_pct(s['mdd'], 1)} "
                f"| {_share(s['in_market'])} | {_pct(s['k_ret'], 1)} | {_pct(s['k_cagr'], 1)} | {_pct(s['k_mdd'], 1)} |"
            )
    out += [
        "",
        f"## 거래 목록 — {_setting(r.shown)} ({r.slips[0]:g}bp)",
        "",
        "| 판단일 | 매수일 | 매도일 | 과매도 비율 | 직전 20일 코스피 | 순수익 |",
        "|---|---|---|---:|---:|---:|",
    ]
    for tr in r.trades:
        out.append(
            f"| {_ymd(tr['signal'])} | {_ymd(tr['entry'])} | {_ymd(tr['exit'])} | {_share(tr['ratio'])} "
            f"| {_pct(tr['kospi_before'], 1)} | {_pct(tr['net'])} |"
        )
    out.append("")
    return "\n".join(out)


def save(out_dir: Path, r: BreadthResult) -> Path:
    version = f"breadth-{datetime.now(KST):%Y%m%d-%H%M%S}"
    d = out_dir / version
    d.mkdir(parents=True, exist_ok=True)
    meta = {
        "version": version,
        "costs": r.p.as_dict(),
        "slips": list(r.slips),
        "universe_top": r.universe_top,
        "periods": {k: list(v) for k, v in r.periods.items()},
        "chosen": None if r.chosen is None else _setting(r.chosen),
        "shown": _setting(r.shown),
        "reason": r.reason,
        "holdout_pass": r.holdout_pass,
        "grid": {_setting(k): v for k, v in r.grid.items()},
        "account": r.account,
        "trades": r.trades,
        "days_over": {f"{t:g}": v for t, v in r.days_over.items()},
        "data": r.data,
    }
    (d / "result.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["date,oversold,total,ratio"]
    for i, day in enumerate(r.dates.tolist()):
        ratio = r.breadth.ratio[i]
        lines.append(
            f"{day},{r.breadth.oversold[i]},{r.breadth.total[i]},{'' if not np.isfinite(ratio) else f'{ratio:.4f}'}"
        )
    (d / "breadth.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (d / "report.md").write_text(report_markdown(r, version), encoding="utf-8")
    return d
