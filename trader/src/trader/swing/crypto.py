"""코인 시험 C1~C3 (`trader swing crypto`) — BTC·ETH 원화 일봉, 각 코인 단순 보유와 비교 (2026-12-01 사용자 승인, 결과 전에 고정).

데이터: 업비트 공개 일봉(백엔드 `/api/stocksim/crypto/:market/history`, `trader swing crypto-collect`). 봉은 KST 09:00 시작.

규칙 (늘리지 않는다). 주 1회 — 일요일 봉(월요일 08:59 KST 마감) 종가로 판단 → 다음 봉(월요일 09:00) 시가에 매매
| 이름 | 비중 | 근거 |
|---|---|---|
| C1 추세 | 종가 > 200일 이동평균이면 100%, 아니면 0% | 시계열 추세 (주식 7번과 같은 틀) |
| C2 시계열 모멘텀 | 직전 28일 수익률 > 0 이면 100%, 아니면 0% | Liu & Tsyvinski (2021), 1~4주 모멘텀 |
| C3 변동성 타깃 | clip(그날까지 365일 평균 σ20 / 최근 σ20, 50~100%), 지금 비중과 10%p 미만 차이면 그대로 | 3b 와 같은 규칙 (365일 연환산) |

- 나머지는 현금(이자 0), 공매도 없음. 비용 = 바꾼 금액 × (수수료 + 슬리피지), 세금 0
- 세 규칙과 단순 보유는 같은 날(세 규칙 모두 계산되는 첫 일요일 다음 봉 시가)에 시작한다

합격 (규칙마다, BTC·ETH 둘 다): ① 샤프 > 단순 보유 — 전 기간·2022-04-01 전·후 모두 ② 전 기간 최대 낙폭이 단순 보유보다 10%p 이상 작다.
한계: 기간이 약 8년(사이클 2~3번), 초기 원화 가격에 김치 프리미엄 포함. 통과해도 그림자 기록이 필요하다.
"""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
from numpy.lib.stride_tricks import sliding_window_view

from trader.clock import KST
from trader.marketdata.stocksim_client import StockSimClient
from trader.ml.labels import LabelParams
from trader.swing.daily import Daily, _rolling_mean

F = npt.NDArray[np.float64]

MARKETS = ("KRW-BTC", "KRW-ETH")
ANNUAL = 365
SMA_DAYS = 200
MOM_DAYS = 28
VOL_DAYS = 20
TARGET_DAYS = 365
W_MIN, W_MAX = 0.5, 1.0
BAND = 0.10
SPLIT = 20220401
MDD_GAIN = 0.10
DECIDE_WEEKDAY = 6  # 일요일 봉 (월요일 08:59 KST 마감)
RULES = ("C1", "C2", "C3")
RULE_NAMES = {
    "C1": f"C1 추세 (종가 > {SMA_DAYS}일선)",
    "C2": f"C2 시계열 모멘텀 ({MOM_DAYS}일 수익률 > 0)",
    "C3": "C3 변동성 타깃 (50~100%)",
    "BH": "단순 보유",
}
CRASHES: tuple[tuple[str, int, int], ...] = (
    ("2018-11~2019-01 하락", 20181101, 20190131),
    ("2021-11~2022-12 하락 (루나·FTX)", 20211101, 20221231),
)


# ---------------------------------------------------------------- 수집


async def collect_crypto(client: StockSimClient, market: str, out: Path, *, max_pages: int = 60) -> int:
    """마켓 일봉을 처음까지 이어 받아 CSV (time,open,high,low,close,volume, 오래된 것부터)."""
    rows: dict[str, list[str]] = {}
    to: str | None = None
    for _ in range(max_pages):
        candles, to = await client.crypto_history(market, to)
        for c in candles:
            rows[str(c["time"])] = [str(c[k]) for k in ("open", "high", "low", "close", "volume")]
        if not to or not candles:
            break
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time", "open", "high", "low", "close", "volume"])
        for t in sorted(rows):
            w.writerow([t, *rows[t]])
    return len(rows)


# ---------------------------------------------------------------- 목표 비중 (그날 종가까지)


def trend_weight(close: F) -> F:
    sma = _rolling_mean(close, SMA_DAYS)
    w = np.where(close > sma, 1.0, 0.0)
    w[~np.isfinite(sma)] = np.nan
    return w


def momentum_weight(close: F) -> F:
    w = np.full(len(close), np.nan)
    if len(close) > MOM_DAYS:
        w[MOM_DAYS:] = np.where(close[MOM_DAYS:] / close[:-MOM_DAYS] - 1 > 0, 1.0, 0.0)
    return w


def vol_weight(close: F) -> F:
    vol = np.full(len(close), np.nan)
    if len(close) > VOL_DAYS:
        r = close[1:] / close[:-1] - 1
        vol[VOL_DAYS:] = sliding_window_view(r, VOL_DAYS).std(axis=1, ddof=1) * math.sqrt(ANNUAL)
    tgt = np.full(len(close), np.nan)
    ok = np.flatnonzero(np.isfinite(vol))
    if len(ok) >= TARGET_DAYS:
        first = ok[0]
        tgt[first + TARGET_DAYS - 1 :] = sliding_window_view(vol[first:], TARGET_DAYS).mean(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        w: F = np.clip(tgt / vol, W_MIN, W_MAX)
    w[~(np.isfinite(tgt) & np.isfinite(vol) & (vol > 0))] = np.nan
    return w


def targets(d: Daily) -> dict[str, F]:
    return {"C1": trend_weight(d.close), "C2": momentum_weight(d.close), "C3": vol_weight(d.close)}


def decision_days(dates: npt.NDArray[np.int32]) -> npt.NDArray[np.bool_]:
    wd = np.array([date(int(x) // 10000, int(x) // 100 % 100, int(x) % 100).weekday() for x in dates])
    out: npt.NDArray[np.bool_] = wd == DECIDE_WEEKDAY
    return out


# ---------------------------------------------------------------- 시뮬레이션


@dataclass(frozen=True)
class Sim:
    value: F  # 종가 기준 (시작 1)
    weight: F
    trades: int


def simulate(
    d: Daily,
    target: F,
    decide: npt.NDArray[np.bool_],
    start: int,
    p: LabelParams,
    slip_bps: float,
    band: float,
) -> Sim:
    """start 위치의 판단(그날 종가) → start+1 시가부터. 이후 판단일마다 목표와 지금 비중 차이가 band 이상이면 다음 시가에 맞춘다."""
    slip = slip_bps / 10000
    buy_cost = float(p.commission_buy) + slip
    sell_cost = float(p.commission_sell) + float(p.sell_tax) + slip
    units, cash = 0.0, 1.0
    pending: float | None = float(target[start])
    values, weights = [], []
    trades = 0
    for k in range(start + 1, len(d)):
        o, c = float(d.open[k]), float(d.close[k])
        if pending is not None:
            value = units * o + cash
            delta = pending * value - units * o
            if delta > 0:
                delta = min(delta, cash / (1 + buy_cost))
                units += delta / o
                cash -= delta * (1 + buy_cost)
                trades += 1
            elif delta < 0:
                units += delta / o
                cash += -delta * (1 - sell_cost)
                trades += 1
            pending = None
        value = units * c + cash
        values.append(value)
        weights.append(units * c / value if value > 0 else 0.0)
        if decide[k] and np.isfinite(target[k]) and abs(float(target[k]) - weights[-1]) >= band:
            pending = float(target[k])
    return Sim(np.array(values), np.array(weights), trades)


@dataclass(frozen=True)
class Seg:
    name: str
    days: int
    cagr: float
    vol: float
    sharpe: float
    mdd: float
    exposure: float


def _d(x: int) -> date:
    return date(x // 10000, x // 100 % 100, x % 100)


def seg_stats(name: str, dates: npt.NDArray[np.int32], rets: F, weight: F) -> Seg:
    if len(rets) < 2:
        return Seg(name, len(rets), math.nan, math.nan, math.nan, math.nan, math.nan)
    eq = np.cumprod(1 + rets)
    years = max((_d(int(dates[-1])) - _d(int(dates[0]))).days / 365.25, 1e-9)
    sd = float(rets.std(ddof=1))
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    return Seg(
        name=name,
        days=len(rets),
        cagr=float(eq[-1] ** (1 / years) - 1),
        vol=sd * math.sqrt(ANNUAL),
        sharpe=float(rets.mean() / sd * math.sqrt(ANNUAL)) if sd > 0 else math.nan,
        mdd=float((eq / peak - 1).min()),
        exposure=float(weight.mean()),
    )


@dataclass(frozen=True)
class CoinResult:
    market: str
    start: int
    end: int
    stats: dict[str, dict[str, Seg]]  # 구간 → (C1·C2·C3·BH, 스트레스 슬리피지) → 통계
    stats_lo: dict[str, Seg]  # 전 기간, 기본 슬리피지
    trades: dict[str, int]
    crashes: list[tuple[str, dict[str, float]]]
    checks: dict[str, dict[str, bool]]  # 규칙 → 기준 → 성립


@dataclass(frozen=True)
class Result:
    coins: list[CoinResult]
    passed: dict[str, bool]
    params: dict[str, str]
    slips: tuple[float, float]
    started: str


def _rets(v: F) -> F:
    out: F = v / np.concatenate([[1.0], v[:-1]]) - 1
    return out


def run_coin(d: Daily, p: LabelParams, slips: tuple[float, float], split: int = SPLIT) -> CoinResult:
    keep = (d.open > 0) & (d.close > 0)
    d = Daily(d.symbol, d.date[keep], d.open[keep], d.high[keep], d.low[keep], d.close[keep], d.volume[keep])
    tg = targets(d)
    decide = decision_days(d.date)
    ready = decide & np.all([np.isfinite(t) for t in tg.values()], axis=0)
    ready[-1] = False
    if not ready.any():
        raise ValueError(f"{d.symbol}: 세 규칙을 모두 계산할 기록이 부족하다 (약 1년 + 20일)")
    start = int(np.flatnonzero(ready)[0])
    dates = d.date[start + 1 :]
    bh_target = np.ones(len(d))
    sims: dict[str, dict[float, Sim]] = {}
    for key, tgt in [*tg.items(), ("BH", bh_target)]:
        band = BAND if key == "C3" else 0.5  # 0/1 규칙·단순 보유는 띠와 상관없이 바뀔 때만
        never = np.zeros(len(d), dtype=bool) if key == "BH" else decide
        sims[key] = {s: simulate(d, tgt, never, start, p, s, band) for s in slips}
    hi = slips[1]
    cut = f"{split // 10000}-{split // 100 % 100:02d}"
    segs = {
        "full": ("전 기간", np.ones(len(dates), dtype=bool)),
        "p1": (f"앞 기간 ({cut} 전)", dates < split),
        "p2": (f"뒤 기간 ({cut}~)", dates >= split),
    }
    stats: dict[str, dict[str, Seg]] = {}
    for sk, (name, m) in segs.items():
        stats[sk] = {}
        for key, by_slip in sims.items():
            s = by_slip[hi]
            stats[sk][key] = seg_stats(name, dates[m], _rets(s.value)[m], s.weight[m])
    stats_lo = {
        key: seg_stats("전 기간", dates, _rets(v[slips[0]].value), v[slips[0]].weight)
        for key, v in sims.items()
    }
    crashes = []
    for name, a, b in CRASHES:
        m = (dates >= a) & (dates <= b)
        if m.sum() < 2:
            continue
        crashes.append(
            (
                name,
                {
                    key: seg_stats(name, dates[m], _rets(v[hi].value)[m], v[hi].weight[m]).mdd
                    for key, v in sims.items()
                },
            )
        )
    bh = {sk: stats[sk]["BH"] for sk in segs}
    checks = {
        r: {
            "sharpe_full": bool(stats["full"][r].sharpe > bh["full"].sharpe),
            "sharpe_p1": bool(stats["p1"][r].sharpe > bh["p1"].sharpe),
            "sharpe_p2": bool(stats["p2"][r].sharpe > bh["p2"].sharpe),
            "mdd": bool(stats["full"][r].mdd >= bh["full"].mdd + MDD_GAIN),
        }
        for r in RULES
    }
    return CoinResult(
        market=d.symbol,
        start=int(dates[0]),
        end=int(dates[-1]),
        stats=stats,
        stats_lo=stats_lo,
        trades={k: v[hi].trades for k, v in sims.items()},
        crashes=crashes,
        checks=checks,
    )


def run_crypto(
    coins: Sequence[Daily],
    p: LabelParams,
    *,
    slips: tuple[float, float],
    end_before: int | None = None,
    progress: Callable[[str], None] | None = None,
) -> Result:
    say = progress or (lambda _m: None)
    out = []
    for d in coins:
        if end_before is not None:
            m = d.date < end_before
            d = Daily(d.symbol, d.date[m], d.open[m], d.high[m], d.low[m], d.close[m], d.volume[m])
        r = run_coin(d, p, slips)
        say(f"{r.market}: {r.start} ~ {r.end}")
        out.append(r)
    passed = {r: all(all(c.checks[r].values()) for c in out) for r in RULES}
    return Result(out, passed, p.as_dict(), slips, datetime.now(KST).isoformat(timespec="seconds"))


# ---------------------------------------------------------------- 보고서


def _pct(v: float, digits: int = 1) -> str:
    return "—" if not math.isfinite(v) else f"{v * 100:+.{digits}f}%"


def _ymd(v: int) -> str:
    s = str(v)
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


def report_markdown(r: Result) -> str:
    lo, hi = (f"{s:g}" for s in r.slips)
    mark = {True: "✓", False: "✗"}
    out = [
        "# 코인 시험 C1~C3 (BTC·ETH 원화 일봉, 업비트)",
        "",
        "- 판단: 주 1회 일요일 봉(월 08:59 KST 마감) 종가 → 월요일 09:00 시가 매매. 나머지는 현금(이자 0), 공매도 없음",
        f"- 비용: 수수료 매수 {r.params['commission_buy']} · 매도 {r.params['commission_sell']}, 세금 {r.params['sell_tax']}, 슬리피지 {lo}bp / {hi}bp (판정 {hi}bp)",
        f"- 합격(결과 전에 고정, BTC·ETH 둘 다): ① 샤프 > 단순 보유 (전 기간·{_ymd(SPLIT)} 전·후) ② 전 기간 최대 낙폭이 단순 보유보다 {MDD_GAIN:.0%}p 이상 작다",
        "- 한계: 약 8년(사이클 2~3번), 초기 김치 프리미엄 포함, 통과해도 그림자 기록 필요",
        "",
        "## 판정",
        "",
        "| 규칙 | " + " | ".join(f"{c.market} ①전체·앞·뒤 ②낙폭" for c in r.coins) + " | 결과 |",
        "|---|" + "---|" * len(r.coins) + "---|",
    ]
    for rule in RULES:
        cells = []
        for c in r.coins:
            k = c.checks[rule]
            cells.append(
                f"{mark[k['sharpe_full']]}{mark[k['sharpe_p1']]}{mark[k['sharpe_p2']]} {mark[k['mdd']]}"
            )
        out.append(
            f"| {RULE_NAMES[rule]} | "
            + " | ".join(cells)
            + f" | **{'통과' if r.passed[rule] else '실패'}** |"
        )
    for c in r.coins:
        out += ["", f"## {c.market} ({_ymd(c.start)} ~ {_ymd(c.end)})", ""]
        for sk in ("full", "p1", "p2"):
            seg = c.stats[sk]
            out += [
                f"### {next(iter(seg.values())).name} ({hi}bp)",
                "",
                "| | 연평균 | 변동성 | 샤프 | 최대 낙폭 | 평균 비중 | 매매 |",
                "|---|---:|---:|---:|---:|---:|---:|",
            ]
            for key in (*RULES, "BH"):
                s = seg[key]
                tr = c.trades[key] if sk == "full" else ""
                out.append(
                    f"| {RULE_NAMES[key]} | {_pct(s.cagr)} | {s.vol * 100:.0f}% | {s.sharpe:.2f} | {_pct(s.mdd)} | {s.exposure:.0%} | {tr} |"
                )
            out.append("")
        out += [
            f"- 전 기간 {lo}bp 연평균: " + " · ".join(f"{k} {_pct(v.cagr)}" for k, v in c.stats_lo.items()),
            "",
        ]
        if c.crashes:
            out += [
                "| 급락 구간 (구간 안 최대 낙폭) | " + " | ".join((*RULES, "단순 보유")) + " |",
                "|---|" + "---:|" * 4,
            ]
            for name, v in c.crashes:
                out.append(f"| {name} | " + " | ".join(_pct(v[k]) for k in (*RULES, "BH")) + " |")
            out.append("")
    out += [
        "## 읽는 법",
        "",
        "- 샤프 = 연환산 평균 일간 수익 ÷ 연환산 변동성 (365일). 현금 이자 0 이라 현금 비중이 크면 연평균은 낮아진다",
        "- 코인은 단순 보유 수익이 매우 커서, 낙폭을 줄이는 대신 수익을 얼마나 내주는지를 함께 봐야 한다",
        "",
    ]
    return "\n".join(out)


def save(out_dir: Path, r: Result) -> Path:
    d = out_dir / f"crypto-{datetime.now(KST).strftime('%Y%m%d-%H%M%S')}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "report.md").write_text(report_markdown(r), encoding="utf-8")
    payload: dict[str, Any] = asdict(r)
    (d / "result.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return d
