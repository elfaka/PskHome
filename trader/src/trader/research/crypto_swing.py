"""코인 중간 주기 추세 시험 W-0·W-1 (`trader research crypto-swing`) — docs/crypto-swing-plan.md (결과를 보기 전에 고정).

- W-0: 수집한 1분봉을 4시간봉(UTC 4시간 경계 = KST 09·13·17·21·01·05시)·일봉(KST 09:00)으로 묶고, K-0 일봉과 종가를 대조한다.
- W-1: 규칙 T1 4시간 돌파(20/10)·T2 4시간 EMA20>EMA60·T3 일봉 돌파(20/10) vs 단순 보유 vs C2, 그리고 C2 와 반반 섞기.
  판단은 봉 종가, 매매는 다음 봉 시가, 보유 100%/현금 0%. 비용 = 바꾼 금액 × (수수료 0.05% + 슬리피지 10·20bp).
  성과는 일봉 종가(KST 09:00) 평가액의 일간 수익률, 샤프 연 365일.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
from numpy.lib.stride_tricks import sliding_window_view

from trader.clock import KST
from trader.research.crypto_ml import DAY, FEE, Bars, Minutes, _epoch_min, bars, ema, read_minutes
from trader.research.daily import read_daily

F = npt.NDArray[np.float64]
B = npt.NDArray[np.bool_]
I64 = npt.NDArray[np.int64]

MARKETS = ("KRW-BTC", "KRW-ETH")
SLIP_BPS = (10.0, 20.0)
START = _epoch_min(2019, 1, 1)  # 첫 매매 봉 시작 (KST 2019-01-01 09:00)
END = _epoch_min(2026, 12, 1)  # 마지막 평가 = 2026-11-30 일봉 종가
WARMUP = _epoch_min(2018, 11, 1)
SPLIT = _epoch_min(2022, 4, 1)
ANNUAL = 365
MDD_GAIN = 0.10
BOOT_N = 2000
BOOT_BLOCK = 20
BOOT_MIN = 0.80
FOUR_H = 240
RULES = ("T1", "T2", "T3")
RULE_NAMES = {
    "T1": "T1 4시간 돌파 (20/10봉)",
    "T2": "T2 4시간 EMA20>EMA60",
    "T3": "T3 일봉 돌파 (20/10일)",
    "C2": "C2 28일 모멘텀 (주 1회, 운영 중)",
    "BH": "단순 보유",
}


# ---------------------------------------------------------------- 신호 (봉 k 종가까지 → 봉 k+1 시가에 반영할 보유 여부)


def _prev_max(x: F, n: int) -> F:
    """x[k-n .. k-1] 최대 (모자라면 nan)."""
    out = np.full(len(x), np.nan)
    if len(x) > n:
        out[n:] = sliding_window_view(x, n).max(axis=1)[:-1]
    return out


def _prev_min(x: F, n: int) -> F:
    out = np.full(len(x), np.nan)
    if len(x) > n:
        out[n:] = sliding_window_view(x, n).min(axis=1)[:-1]
    return out


def donchian(b: Bars, enter: int = 20, leave: int = 10) -> F:
    """종가 > 직전 enter 봉 최고가면 보유, 보유 중 종가 < 직전 leave 봉 최저가면 현금. 계산 불가 구간은 nan."""
    hi, lo = _prev_max(b.h, enter), _prev_min(b.low, leave)
    out = np.full(len(b.c), np.nan)
    pos = 0.0
    for k in range(len(b.c)):
        if not (np.isfinite(hi[k]) and np.isfinite(lo[k])):
            continue
        if pos == 0.0 and b.c[k] > hi[k]:
            pos = 1.0
        elif pos == 1.0 and b.c[k] < lo[k]:
            pos = 0.0
        out[k] = pos
    return out


def ema_trend(b: Bars, fast: int = 20, slow: int = 60) -> F:
    out = np.where(ema(b.c, fast) > ema(b.c, slow), 1.0, 0.0)
    out[:slow] = np.nan  # 준비 구간
    return out


def kst_weekday(t: I64) -> npt.NDArray[np.int64]:
    """봉 시작 epoch 분 → KST 요일 (월 0 … 일 6)."""
    return ((t + 9 * 60) // DAY + 3) % 7


def c2_signal(d: Bars, days: int = 28) -> F:
    """일요일 일봉 종가의 28일 수익률 > 0 이면 보유 — 다른 날은 직전 판단 유지 (K-0·운영 엔진과 같다)."""
    out = np.full(len(d.c), np.nan)
    cur = math.nan
    sunday = kst_weekday(d.t) == 6
    for k in range(len(d.c)):
        if sunday[k] and k >= days:
            cur = 1.0 if d.c[k] / d.c[k - days] - 1 > 0 else 0.0
        out[k] = cur
    return out


# ---------------------------------------------------------------- 시뮬레이션


@dataclass
class Run:
    """일봉 종가 시각별 평가액(시작 1)·보유 비율, 왕복 거래."""

    day_end: I64  # 일봉이 끝나는 시각 (epoch 분)
    value: F
    exposure: F
    trades_net: F
    trades_gross: F
    switches: int


def simulate(b: Bars, signal: F, slip_bps: float, start: int = START, end: int = END) -> Run:
    """signal[k] = 봉 k 종가 판단 → 봉 k+1 시가에 보유(1)/현금(0) 으로 바꾼다. start 에 시작하는 봉부터 end 에 끝나는 봉까지."""
    cost = FEE + slip_bps / 10000
    bar_len = int(b.t[1] - b.t[0]) if len(b.t) > 1 else DAY
    k0 = int(np.searchsorted(b.t, start))
    k1 = int(np.searchsorted(b.t + bar_len, end, side="right"))
    units, cash = 0.0, 1.0
    entry_cost = entry_open = 0.0
    nets: list[float] = []
    gross: list[float] = []
    days: list[int] = []
    vals: list[float] = []
    expo: list[float] = []
    switches = 0
    for k in range(k0, k1):
        want = signal[k - 1] if k > 0 else math.nan
        o, c = float(b.o[k]), float(b.c[k])
        if np.isfinite(want):
            if want == 1.0 and units == 0.0:
                units = cash / (o * (1 + cost))
                entry_cost, entry_open = cash, o
                cash = 0.0
                switches += 1
            elif want == 0.0 and units > 0.0:
                cash = units * o * (1 - cost)
                nets.append(cash / entry_cost - 1)
                gross.append(o / entry_open - 1)
                units = 0.0
                switches += 1
        end_t = int(b.t[k]) + bar_len
        if end_t % DAY == 0:  # 일봉 종가 시각 (KST 09:00)
            v = units * c + cash
            days.append(end_t)
            vals.append(v)
            expo.append(units * c / v if v > 0 else 0.0)
    return Run(
        np.array(days, np.int64), np.array(vals), np.array(expo), np.array(nets), np.array(gross), switches
    )


def buy_hold(d: Bars, slip_bps: float) -> Run:
    return simulate(d, np.ones(len(d.c)), slip_bps)


def mix(a: Run, b: Run, slip_bps: float) -> Run:
    """매일 KST 09:00 에 a·b 를 50:50 으로 맞춘다. 한쪽만 코인을 들고 있을 때 옮기는 금액만 사고판다고 본다."""
    if not np.array_equal(a.day_end, b.day_end):
        raise ValueError("두 결과의 날짜가 다르다")
    cost = FEE + slip_bps / 10000
    ra = np.r_[a.value[0], a.value[1:] / a.value[:-1]] - 1  # 첫날: 시작 1 대비
    rb = np.r_[b.value[0], b.value[1:] / b.value[:-1]] - 1
    v = 1.0
    vals = np.empty(len(ra))
    for i in range(len(ra)):
        va, vb = 0.5 * v * (1 + ra[i]), 0.5 * v * (1 + rb[i])
        tot = va + vb
        moved = abs(va - tot / 2) * abs(a.exposure[i] - b.exposure[i])
        v = tot - moved * cost
        vals[i] = v
    return Run(a.day_end, vals, (a.exposure + b.exposure) / 2, np.array([]), np.array([]), 0)


# ---------------------------------------------------------------- 성과


def daily_returns(r: Run) -> F:
    out: F = np.r_[r.value[0], r.value[1:] / r.value[:-1]] - 1.0
    return out


def sharpe(rets: F) -> float:
    sd = float(rets.std(ddof=1)) if len(rets) > 1 else 0.0
    return float(rets.mean() / sd * math.sqrt(ANNUAL)) if sd > 0 else math.nan


def mdd(rets: F) -> float:
    eq = np.cumprod(1 + rets)
    return float((eq / np.maximum.accumulate(np.r_[1.0, eq])[1:] - 1).min()) if len(eq) else 0.0


@dataclass
class Seg:
    cagr: float
    vol: float
    sharpe: float
    mdd: float
    exposure: float


SEGMENTS = (("full", START, END), ("p1", START, SPLIT), ("p2", SPLIT, END))


def seg(r: Run, a: int, b: int) -> Seg:
    m = (r.day_end > a) & (r.day_end <= b)
    x = daily_returns(r)[m]
    n = len(x)
    return Seg(
        float(np.prod(1 + x) ** (ANNUAL / n) - 1) if n else math.nan,
        float(x.std(ddof=1) * math.sqrt(ANNUAL)) if n > 1 else math.nan,
        sharpe(x),
        mdd(x),
        float(r.exposure[m].mean()) if n else math.nan,
    )


def block_bootstrap_share(x: F, y: F, n: int = BOOT_N, block: int = BOOT_BLOCK, seed: int = 0) -> float:
    """같은 날 묶음으로 블록 부트스트랩 — sharpe(x) > sharpe(y) 비율."""
    rng = np.random.default_rng(seed)
    t = len(x)
    if t < block:
        return 0.0
    nb = math.ceil(t / block)
    wins = 0
    for _ in range(n):
        starts = rng.integers(0, t - block + 1, nb)
        idx = (starts[:, None] + np.arange(block)).ravel()[:t]
        if sharpe(x[idx]) > sharpe(y[idx]):
            wins += 1
    return wins / n


def yearly(r: Run) -> dict[int, float]:
    out: dict[int, float] = {}
    x = daily_returns(r)
    for t, v in zip(r.day_end.tolist(), x.tolist(), strict=True):
        y = datetime.fromtimestamp((t - DAY) * 60, UTC).astimezone(KST).year  # 그 일봉이 시작한 KST 날짜의 해
        out[y] = (1 + out.get(y, 0.0)) * (1 + v) - 1
    return out


# ---------------------------------------------------------------- W-0 대조


def compare_daily(d: Bars, csv_path: Path) -> dict[str, Any]:
    """1분봉으로 묶은 일봉 종가 vs 업비트 일봉(K-0 수집본) 종가."""
    ref = read_daily(csv_path)
    kst_dates = [
        int(datetime.fromtimestamp(int(t) * 60, UTC).astimezone(KST).strftime("%Y%m%d")) for t in d.t.tolist()
    ]
    pos = {int(x): i for i, x in enumerate(ref.date.tolist())}
    diffs, opens = [], []
    for k, day in enumerate(kst_dates):
        i = pos.get(day)
        if i is None or not (START <= int(d.t[k]) < END):
            continue
        diffs.append(abs(float(d.c[k]) / float(ref.close[i]) - 1))
        opens.append(abs(float(d.o[k]) / float(ref.open[i]) - 1))
    a, o = np.array(diffs), np.array(opens)
    return {
        "days": len(a),
        "close_max_diff": float(a.max()) if len(a) else None,
        "close_mean_diff": float(a.mean()) if len(a) else None,
        "close_days_over_0_1pct": int((a > 0.001).sum()),
        "open_max_diff": float(o.max()) if len(o) else None,
    }


# ---------------------------------------------------------------- W-1


@dataclass
class Coin:
    market: str
    w0: dict[str, Any]
    stats: dict[str, dict[str, dict[str, Seg]]]  # 슬리피지 → 전략 → 구간
    trades: dict[str, dict[str, Any]]  # 전략 → 왕복 거래 요약 (10bp)
    yearly: dict[str, dict[int, float]]  # 전략 → 연도별 (10bp)
    corr_c2: dict[str, float]
    mix_stats: dict[str, dict[str, dict[str, Seg]]]  # 슬리피지 → 규칙 → 구간 (C2 와 반반)
    boot: dict[str, float]  # 규칙 → 섞은 것 샤프 > C2 비율 (20bp, 전 기간)
    checks: dict[str, dict[str, bool]]


def signals(b4: Bars, d1: Bars) -> dict[str, tuple[Bars, F]]:
    return {
        "T1": (b4, donchian(b4)),
        "T2": (b4, ema_trend(b4)),
        "T3": (d1, donchian(d1)),
        "C2": (d1, c2_signal(d1)),
    }


def run_coin(m: Minutes, market: str, daily_csv: Path | None) -> Coin:
    b4, d1 = bars(m, FOUR_H), bars(m, DAY)
    sig = signals(b4, d1)
    stats: dict[str, dict[str, dict[str, Seg]]] = {}
    mix_stats: dict[str, dict[str, dict[str, Seg]]] = {}
    runs: dict[float, dict[str, Run]] = {}
    for s in SLIP_BPS:
        rr = {k: simulate(bb, sg, s) for k, (bb, sg) in sig.items()}
        rr["BH"] = buy_hold(d1, s)
        runs[s] = rr
        stats[str(s)] = {k: {n: seg(r, a, b) for n, a, b in SEGMENTS} for k, r in rr.items()}
        mix_stats[str(s)] = {
            k: {n: seg(mix(rr["C2"], rr[k], s), a, b) for n, a, b in SEGMENTS} for k in RULES
        }
    r10, r20 = runs[SLIP_BPS[0]], runs[SLIP_BPS[1]]
    trades = {
        k: {
            "round_trips": len(r.trades_net),
            "net_mean": float(r.trades_net.mean()) if len(r.trades_net) else None,
            "gross_mean": float(r.trades_gross.mean()) if len(r.trades_gross) else None,
            "win_rate": float((r.trades_net > 0).mean()) if len(r.trades_net) else None,
            "per_year": len(r.trades_net) / ((END - START) / DAY / ANNUAL),
        }
        for k, r in r10.items()
    }
    c2r = daily_returns(r10["C2"])
    corr = {k: float(np.corrcoef(daily_returns(r10[k]), c2r)[0, 1]) for k in RULES}
    boot = {
        k: block_bootstrap_share(daily_returns(mix(r20["C2"], r20[k], SLIP_BPS[1])), daily_returns(r20["C2"]))
        for k in RULES
    }
    checks: dict[str, dict[str, bool]] = {}
    for k in RULES:
        c: dict[str, bool] = {}
        c["1_sharpe_vs_hold"] = all(
            stats[str(s)][k][n].sharpe > stats[str(s)]["BH"][n].sharpe
            for s in SLIP_BPS
            for n, _, _ in SEGMENTS
        )
        c["2_mdd"] = stats["10.0"][k]["full"].mdd >= stats["10.0"]["BH"]["full"].mdd + MDD_GAIN
        c["3_mix_beats_c2"] = all(
            mix_stats["20.0"][k][n].sharpe > stats["20.0"]["C2"][n].sharpe for n in ("full", "p2")
        )
        c["4_bootstrap"] = boot[k] >= BOOT_MIN
        checks[k] = c
    w0 = compare_daily(d1, daily_csv) if daily_csv is not None and daily_csv.exists() else {}
    return Coin(
        market, w0, stats, trades, {k: yearly(r) for k, r in r10.items()}, corr, mix_stats, boot, checks
    )


def run_swing(
    minutes_dir: Path, daily_dir: Path, out_root: Path, progress: Callable[[str], None] = print
) -> Path:
    coins = []
    for mk in MARKETS:
        progress(f"{mk} 1분봉 읽는 중")
        m = read_minutes(minutes_dir / f"{mk}.csv.gz").slice(WARMUP, END + DAY)
        coins.append(run_coin(m, mk, daily_dir / f"{mk}.csv"))
    out = out_root / f"crypto-swing-{datetime.now(KST).strftime('%Y%m%d-%H%M%S')}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").write_text(
        json.dumps([asdict(c) for c in coins], ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    (out / "report.md").write_text(report_markdown(coins), encoding="utf-8")
    return out


# ---------------------------------------------------------------- 보고서


def _pct(v: float | None, d: int = 1) -> str:
    return "—" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v * 100:+.{d}f}%"


def verdicts(coins: list[Coin]) -> dict[str, bool]:
    return {k: all(all(c.checks[k].values()) for c in coins) for k in RULES}


CHECK_NAMES = {
    "1_sharpe_vs_hold": "① 샤프>보유",
    "2_mdd": "② 낙폭",
    "3_mix_beats_c2": "③ 섞기>C2",
    "4_bootstrap": "④ 부트스트랩",
}


def report_markdown(coins: list[Coin]) -> str:
    v = verdicts(coins)
    out = [
        "# 코인 중간 주기 추세 시험 W-0·W-1",
        "",
        f"기간 {date(2019, 1, 1)} ~ 2026-11-30 (일봉 종가 KST 09:00), 2022-04-01 전·후. 수수료 0.05%, 슬리피지 10·20bp. 계획서 docs/crypto-swing-plan.md (결과 전에 고정).",
        "주의: 2025-12 ~ 2026-11 은 K-0·분봉 M-4 에서 이미 본 기간이다.",
        "",
        "## 판정 (BTC·ETH 둘 다 통과해야 합격)",
        "",
        "| 규칙 | BTC | ETH | 판정 |",
        "|---|---|---|---|",
    ]
    mark = {True: "○", False: "×"}
    for k in RULES:
        cells = [" ".join(f"{CHECK_NAMES[n]}{mark[ok]}" for n, ok in c.checks[k].items()) for c in coins]
        out.append(f"| {RULE_NAMES[k]} | {cells[0]} | {cells[1]} | {'**합격**' if v[k] else '탈락'} |")
    for c in coins:
        out += ["", f"## {c.market}", ""]
        if c.w0:
            out.append(
                f"W-0 일봉 대조 ({c.w0['days']:,}일): 종가 차이 평균 {c.w0['close_mean_diff'] * 100:.4f}% · 최대 {c.w0['close_max_diff'] * 100:.3f}%"
                f" · 0.1% 넘는 날 {c.w0['close_days_over_0_1pct']} · 시가 최대 {c.w0['open_max_diff'] * 100:.3f}%"
            )
            out.append("")
        out += [
            "| 전략 | 구간 | 연수익 10bp | 샤프 10bp | 샤프 20bp | 최대 낙폭 | 보유 비율 | C2 반반 샤프 20bp |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for k in (*RULES, "C2", "BH"):
            for n, label in (("full", "전체"), ("p1", "~2022-03"), ("p2", "2022-04~")):
                s10, s20 = c.stats["10.0"][k][n], c.stats["20.0"][k][n]
                mx = f"{c.mix_stats['20.0'][k][n].sharpe:.2f}" if k in RULES else "—"
                out.append(
                    f"| {RULE_NAMES[k]} | {label} | {_pct(s10.cagr)} | {s10.sharpe:.2f} | {s20.sharpe:.2f} | {_pct(s10.mdd)} | {s10.exposure:.0%} | {mx} |"
                )
        out += [
            "",
            "| 전략 | 왕복 거래 | 연 거래 | 승률 | 거래당 순 10bp | 비용 전 | C2 상관 | 부트스트랩 (섞기>C2) |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for k in (*RULES, "C2"):
            t = c.trades[k]
            wr = "—" if t["win_rate"] is None else f"{t['win_rate'] * 100:.0f}%"
            corr = f"{c.corr_c2[k]:.2f}" if k in RULES else "—"
            bt = f"{c.boot[k] * 100:.0f}%" if k in RULES else "—"
            out.append(
                f"| {RULE_NAMES[k]} | {t['round_trips']} | {t['per_year']:.1f} | {wr} | {_pct(t['net_mean'], 2)} | {_pct(t['gross_mean'], 2)} | {corr} | {bt} |"
            )
        years = sorted(c.yearly["BH"])
        out += [
            "",
            "| 연도 (10bp) | " + " | ".join(str(y) for y in years) + " |",
            "|---|" + "---|" * len(years),
        ]
        for k in (*RULES, "C2", "BH"):
            out.append(f"| {k} | " + " | ".join(_pct(c.yearly[k].get(y), 0) for y in years) + " |")
    out.append("")
    return "\n".join(out)
