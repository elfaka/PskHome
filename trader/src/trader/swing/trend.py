"""지수 추세 전략 검증 (`trader swing trend`) — 코스피200 ETF 를 들고, 추세가 꺾이면 현금으로 피한다.

규칙은 결과를 보기 전에 정했다 (2026-12-01 사용자 승인):
- 매달 마지막 거래일 종가 > 200일 단순 이동평균 → 다음 거래일 시가에 전액 매수(또는 계속 보유)
- 아래(같으면 아래로 본다) → 다음 거래일 시가에 전액 매도, 현금(이자 0)
- 첫 200거래일은 판단하지 않는다. 단순 보유는 첫 판단일 다음 날 시가에 사서 끝까지 들고 있다
통과 = 전체 기간(기본 슬리피지)에서 최대 낙폭 크기가 단순 보유의 2/3 이하이고, 연평균 수익이 단순 보유보다 2%p 넘게 낮지 않음.
참고 변형(판단에 쓰지 않음): 매일 판단, 이동평균 ±1% 여유(위로 1% 넘으면 사고 아래로 1% 넘으면 판다).
백테스트용 근사라 float 를 쓴다 (엔진 금액 계산은 Decimal 그대로).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from trader.clock import KST
from trader.ml.labels import LabelParams
from trader.swing.daily import Daily, clean

F = npt.NDArray[np.float64]
I32 = npt.NDArray[np.int32]
Mask = npt.NDArray[np.bool_]
Stats = dict[str, Any]

SMA_DAYS = 200
MAIN = "monthly"
VARIANTS = {
    "monthly": "월말 판단 (고정 규칙)",
    "daily": "매일 판단 (참고)",
    "band": "매일 판단 · ±1% 여유 (참고)",
}
MDD_RATIO = 2 / 3  # 최대 낙폭이 단순 보유의 이만큼 이하
CAGR_GAP = 0.02  # 연평균 수익이 단순 보유보다 이만큼 넘게 낮으면 실패
BAND = 0.01


def sma(x: F, n: int) -> F:
    """그날 종가까지의 n일 단순 평균 (n 일이 안 되면 nan)."""
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        c = np.concatenate([[0.0], np.cumsum(x)])
        out[n - 1 :] = (c[n:] - c[:-n]) / n
    return out


def month_ends(dates: I32) -> Mask:
    """그 달의 마지막 거래일. 마지막 행은 다음 날을 모르니 판단일이 아니다."""
    ym = dates // 100
    out = np.zeros(len(dates), dtype=bool)
    out[:-1] = ym[:-1] != ym[1:]
    return out


def target_position(d: Daily, variant: str, n: int = SMA_DAYS) -> npt.NDArray[np.int8]:
    """판단일 i 장 마감 뒤 정한 목표 (1 보유 · 0 현금 · −1 판단 안 함 = 앞의 목표 유지). 다음 날 시가에 실행한다."""
    avg = sma(d.close, n)
    ok = np.isfinite(avg)
    out = np.full(len(d), -1, dtype=np.int8)
    if variant == "monthly":
        day = ok & month_ends(d.date)
        out[day] = (d.close[day] > avg[day]).astype(np.int8)
    elif variant == "daily":
        out[ok] = (d.close[ok] > avg[ok]).astype(np.int8)
    elif variant == "band":
        up = ok & (d.close > avg * (1 + BAND))
        down = ok & (d.close < avg * (1 - BAND))
        out[up] = 1
        out[down] = 0
    else:
        raise ValueError(f"변형이 없다: {variant!r}")
    return out


@dataclass(frozen=True)
class Run:
    equity: F  # 그날 종가 기준 총자산
    held: Mask  # 그날 장 마감에 ETF 를 들고 있었나
    trades: int  # 사고판 횟수 (한 번 사고 팔면 2)


def simulate(
    d: Daily, target: npt.NDArray[np.int8], start: int, p: LabelParams, slippage_bps: float, capital: float
) -> Run:
    """start(첫 판단일) 부터. 판단일 i 의 목표를 i+1 시가에 실행한다."""
    slip = slippage_bps / 10000
    buy = (1 + slip) * (1 + float(p.commission_buy))
    sell = (1 - slip) * (1 - float(p.commission_sell) - float(p.sell_tax))
    n = len(d)
    eq = np.full(n, np.nan)
    held = np.zeros(n, dtype=bool)
    cash, units, want, trades = capital, 0.0, 0, 0
    for i in range(start, n):
        # 어제 장 마감에 정한 목표를 오늘 시가에
        if i > start:
            if want == 1 and units == 0:
                units = cash / (d.open[i] * buy)
                cash = 0.0
                trades += 1
            elif want == 0 and units > 0:
                cash = units * d.open[i] * sell
                units = 0.0
                trades += 1
        eq[i] = cash + units * d.close[i]
        held[i] = units > 0
        if target[i] >= 0:
            want = int(target[i])
    return Run(eq, held, trades)


def buy_and_hold(d: Daily, start: int, p: LabelParams, slippage_bps: float, capital: float) -> Run:
    always = np.ones(len(d), dtype=np.int8)
    return simulate(d, always, start, p, slippage_bps, capital)


# ── 성과 ─────────────────────────────────────────────────────────────────────


def _to_date(v: int) -> date:
    return date(v // 10000, v // 100 % 100, v % 100)


def stats(dates: I32, eq: F, held: Mask, lo: int, hi: int) -> Stats:
    """[lo, hi) 거래일. 시작 기준은 구간 바로 전 거래일 종가 (첫 구간이면 첫날)."""
    idx = np.flatnonzero((dates >= lo) & (dates < hi) & np.isfinite(eq))
    if len(idx) < 2:
        return {"days": len(idx)}
    a, b = int(idx[0]), int(idx[-1])
    if a > 0 and np.isfinite(eq[a - 1]):
        a -= 1
    e = eq[a : b + 1]
    yrs = max((_to_date(int(dates[b])) - _to_date(int(dates[a]))).days, 1) / 365.25
    ret = float(e[-1] / e[0] - 1)
    daily = e[1:] / e[:-1] - 1
    peak = np.maximum.accumulate(e)
    years: dict[int, float] = {}
    ys = dates[a : b + 1] // 10000
    for y in np.unique(ys).tolist():
        pos = np.flatnonzero(ys == y)
        first = max(int(pos[0]) - 1, 0)  # 전년 마지막 날 종가부터
        years[int(y)] = float(e[int(pos[-1])] / e[first] - 1)
    return {
        "days": int(b - a),
        "start": int(dates[a]),
        "end": int(dates[b]),
        "ret": ret,
        "cagr": float((1 + ret) ** (1 / yrs) - 1) if ret > -1 else -1.0,
        "mdd": float((e / peak - 1).min()),
        "vol": float(daily.std() * np.sqrt(252)),
        "in_market": float(held[a + 1 : b + 1].mean()),
        "worst_year": min(years.items(), key=lambda kv: kv[1]) if years else None,
        "years": years,
    }


def verdict(s: Stats, bh: Stats) -> tuple[bool, str]:
    if "cagr" not in s or "cagr" not in bh:
        return False, "데이터가 부족하다"
    mdd_ok = abs(s["mdd"]) <= abs(bh["mdd"]) * MDD_RATIO
    cagr_ok = s["cagr"] >= bh["cagr"] - CAGR_GAP
    parts = [
        f"최대 낙폭 {s['mdd'] * 100:.1f}% (단순 보유 {bh['mdd'] * 100:.1f}%의 {abs(s['mdd']) / abs(bh['mdd']) * 100:.0f}%) "
        + ("≤ 2/3 ✓" if mdd_ok else "> 2/3 ✗"),
        f"연평균 {s['cagr'] * 100:+.1f}% (단순 보유 {bh['cagr'] * 100:+.1f}%, 차이 {(s['cagr'] - bh['cagr']) * 100:+.1f}%p) "
        + ("≥ −2%p ✓" if cagr_ok else "< −2%p ✗"),
    ]
    return mdd_ok and cagr_ok, " · ".join(parts)


# ── 실행 ─────────────────────────────────────────────────────────────────────


@dataclass
class TrendResult:
    p: LabelParams
    slips: tuple[float, float]
    symbol: str
    dates: I32
    close: F
    start: int  # 첫 판단일 위치
    periods: dict[str, tuple[int, int]]
    table: dict[tuple[str, float], dict[str, Stats]]  # (변형|bh, 슬리피지) → 구간 → 성과
    trades: dict[tuple[str, float], int]
    passed: bool
    reason: str
    switches: list[dict[str, Any]]  # 고정 규칙의 매수·매도 날짜
    equity: dict[str, F]  # 기본 슬리피지 곡선 (monthly, bh)


def run_trend(
    d: Daily,
    p: LabelParams,
    *,
    slips: tuple[float, float] = (10.0, 20.0),
    capital: float = 10_000_000,
    split: int = 20140701,
    end_before: int | None = None,
    progress: Callable[[str], None] = lambda _: None,
) -> TrendResult:
    """end_before: 이 날짜부터는 뺀다 (장중에 받은 오늘 봉처럼 덜 찬 날)."""
    d = clean(d)
    if end_before is not None:
        keep = d.date < end_before
        d = replace(
            d,
            date=d.date[keep],
            open=d.open[keep],
            high=d.high[keep],
            low=d.low[keep],
            close=d.close[keep],
            volume=d.volume[keep],
        )
    if len(d) < SMA_DAYS + 60:
        raise ValueError(f"일봉이 너무 적다: {len(d)}일 (최소 {SMA_DAYS + 60}일)")
    start = SMA_DAYS - 1
    first, last = int(d.date[start]), int(d.date[-1])
    periods = {"all": (first, last + 1), "early": (first, split), "late": (split, last + 1)}
    progress(f"{d.symbol}: {int(d.date[0])}~{last}, 첫 판단일 {first}")
    table: dict[tuple[str, float], dict[str, Stats]] = {}
    trades: dict[tuple[str, float], int] = {}
    equity: dict[str, F] = {}
    for slip in slips:
        runs = {v: simulate(d, target_position(d, v), start, p, slip, capital) for v in VARIANTS}
        runs["bh"] = buy_and_hold(d, start, p, slip, capital)
        for name, r in runs.items():
            table[(name, slip)] = {
                k: stats(d.date, r.equity, r.held, lo, hi) for k, (lo, hi) in periods.items()
            }
            trades[(name, slip)] = r.trades
            if slip == slips[0] and name in (MAIN, "bh"):
                equity[name] = r.equity
    passed, reason = verdict(table[(MAIN, slips[0])]["all"], table[("bh", slips[0])]["all"])
    tgt = target_position(d, MAIN)
    switches: list[dict[str, Any]] = []
    want = 0
    for i in range(start, len(d) - 1):
        if tgt[i] >= 0 and int(tgt[i]) != want:
            want = int(tgt[i])
            switches.append(
                {"decided": int(d.date[i]), "at": int(d.date[i + 1]), "action": "매수" if want else "매도"}
            )
    return TrendResult(
        p, slips, d.symbol, d.date, d.close, start, periods, table, trades, passed, reason, switches, equity
    )


# ── 보고서 ───────────────────────────────────────────────────────────────────

PERIOD_NAMES = {"all": "전체", "early": "앞 구간", "late": "뒤 구간"}


def _pct(v: Any, digits: int = 1) -> str:
    return "-" if v is None else f"{float(v) * 100:+.{digits}f}%"


def _ymd(v: int) -> str:
    return f"{v // 10000}-{v // 100 % 100:02d}-{v % 100:02d}"


def report_markdown(r: TrendResult, version: str) -> str:
    base = r.slips[0]
    a = r.table[(MAIN, base)]["all"]
    out = [
        f"# 지수 추세 전략 {version}",
        "",
        f"- 대상: {r.symbol} 일봉 (코스피200 ETF). 첫 판단일 {_ymd(int(r.dates[r.start]))} · 마지막 {_ymd(int(r.dates[-1]))}",
        f"- **고정 규칙**: 매달 마지막 거래일 종가 > {SMA_DAYS}일 이동평균이면 다음 거래일 시가에 전액 매수·보유, 아니면 다음 거래일 시가에 전액 매도 → 현금(이자 0)",
        f"- 비용: 매수 수수료 {r.p.commission_buy} · 매도 수수료 {r.p.commission_sell} · 거래세 {r.p.sell_tax} · 슬리피지 {base:g}bp (민감도 {r.slips[1]:g}bp)",
        "- **통과 기준 (미리 정함)**: 전체 기간에서 최대 낙폭 크기가 단순 보유의 2/3 이하 **그리고** 연평균 수익이 단순 보유보다 2%p 넘게 낮지 않음",
        "- 단순 보유 = 같은 첫 판단일 다음 날 시가에 사서 끝까지. 참고 변형은 판단에 쓰지 않는다. "
        "한계: 토스 ETF 가격에 분배금이 들어 있는지 확인 안 됨 (두 쪽 같은 데이터). 현금 이자 0 은 전략에 불리한 가정",
        "",
        "## 결론",
        "",
        f"{'**통과**' if r.passed else '**실패**'} — {r.reason}",
        "",
        f"투자 기간 {a['in_market'] * 100:.0f}% · 사고판 횟수 {r.trades[(MAIN, base)]}번 (단순 보유 1번)",
    ]
    for key in ("all", "early", "late"):
        lo, hi = r.periods[key]
        out += [
            "",
            f"## {PERIOD_NAMES[key]} ({_ymd(r.table[(MAIN, base)][key].get('start', lo))} ~ {_ymd(r.table[(MAIN, base)][key].get('end', hi))})",
            "",
            "| 전략 · 슬리피지 | 총수익 | 연평균 | 최대 낙폭 | 변동성(연) | 투자 기간 | 최악의 해 | 사고판 횟수 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for name in (*VARIANTS, "bh"):
            for slip in r.slips:
                s = r.table[(name, slip)][key]
                if s.get("cagr") is None:
                    continue
                label = VARIANTS.get(name, "단순 보유")
                bold = name == MAIN and slip == base
                wy = s.get("worst_year")
                out.append(
                    f"| {'**' if bold else ''}{label} · {slip:g}bp{'**' if bold else ''} | {_pct(s['ret'])} | {_pct(s['cagr'])} | {_pct(s['mdd'])} "
                    f"| {s['vol'] * 100:.1f}% | {s['in_market'] * 100:.0f}% | {f'{wy[0]} {_pct(wy[1])}' if wy else '-'} "
                    f"| {r.trades[(name, slip)] if key == 'all' else '-'} |"
                )
    m = r.table[(MAIN, base)]["all"]["years"]
    b = r.table[("bh", base)]["all"]["years"]
    out += [
        "",
        f"## 해마다 ({base:g}bp)",
        "",
        "| 해 | 고정 규칙 | 단순 보유 | 차이 |",
        "|---|---:|---:|---:|",
    ]
    for y in sorted(m):
        out.append(f"| {y} | {_pct(m[y])} | {_pct(b.get(y))} | {_pct(m[y] - b.get(y, 0.0))} |")
    out += ["", "## 고정 규칙의 매수·매도", "", "| 판단일 (월말) | 실행일 | 매매 |", "|---|---|---|"]
    for sw in r.switches:
        out.append(f"| {_ymd(sw['decided'])} | {_ymd(sw['at'])} | {sw['action']} |")
    out.append("")
    return "\n".join(out)


def save(out_dir: Path, r: TrendResult) -> Path:
    version = f"trend-{datetime.now(KST):%Y%m%d-%H%M%S}"
    d = out_dir / version
    d.mkdir(parents=True, exist_ok=True)
    meta = {
        "version": version,
        "symbol": r.symbol,
        "costs": r.p.as_dict(),
        "slips": list(r.slips),
        "rule": f"monthly close > SMA{SMA_DAYS} → hold, else cash (next open)",
        "criteria": {"mdd_ratio": MDD_RATIO, "cagr_gap": CAGR_GAP},
        "passed": r.passed,
        "reason": r.reason,
        "periods": {k: list(v) for k, v in r.periods.items()},
        "table": {f"{n}@{s:g}bp": v for (n, s), v in r.table.items()},
        "trades": {f"{n}@{s:g}bp": v for (n, s), v in r.trades.items()},
        "switches": r.switches,
    }
    (d / "result.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["date,close,trend,buy_and_hold"]
    for i in range(r.start, len(r.dates)):
        lines.append(f"{int(r.dates[i])},{r.close[i]:.2f},{r.equity[MAIN][i]:.0f},{r.equity['bh'][i]:.0f}")
    (d / "equity.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (d / "report.md").write_text(report_markdown(r, version), encoding="utf-8")
    return d
