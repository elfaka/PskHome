"""3b 변동성 타깃팅 (`trader swing voltarget`) — 코스피200 ETF 비중을 최근 변동성에 반비례로 50~100% (2026-12-01 사용자 승인, 결과 전에 고정).

가설: 최근 변동성이 클 때 비중을 줄이면 같은 평균 비중으로 그냥 들고 있는 것보다 위험 대비 수익이 좋다 (Moreira & Muir 2017).

규칙 (하나만)
- σ20 = 최근 20거래일 일간 수익률 표준편차 × √252, σ* = 그날까지 252거래일 σ20 평균 (그날 알 수 있는 값만)
- 비중 = clip(σ* / σ20, 0.5, 1.0), 나머지 현금 (이자 0 — 보수적)
- 매주 마지막 거래일 종가로 계산 → 다음 거래일 시가에 조정. 지금 비중(가격 변동 반영)과 10%p 미만 차이면 그대로
- 비용: 바꾼 금액 × (수수료 + 슬리피지), 거래세는 인자 (주식형 ETF 는 0)

합격 기준 (둘 다)
1. 샤프 > 같은 평균 비중 고정 혼합 — 이자 0 이면 고정 혼합의 샤프는 ETF 와 같다. 전 기간·앞 기간(2014-07 전)·뒤 기간 모두
2. 전 기간 최대 낙폭이 ETF 단순 보유보다 5%p 이상 작다
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
from numpy.lib.stride_tricks import sliding_window_view

from trader.clock import KST
from trader.swing.costs import LabelParams
from trader.swing.daily import Daily

F = npt.NDArray[np.float64]

VOL_DAYS = 20
TARGET_DAYS = 252
W_MIN, W_MAX = 0.5, 1.0
BAND = 0.10
SPLIT = 20140701
MDD_GAIN = 0.05
ANNUAL = 252
CRASHES: tuple[tuple[str, int, int], ...] = (
    ("2008 금융위기", 20080101, 20081231),
    ("2020-03 코로나", 20200101, 20200630),
    ("2026-06~10 하락", 20260601, 20261031),
)


def realized_vol(close: F, n: int = VOL_DAYS) -> F:
    """i 번째 값 = i 날 종가까지 최근 n 개 일간 수익률의 연환산 표준편차 (모자라면 nan)."""
    out = np.full(len(close), np.nan)
    if len(close) > n:
        r = close[1:] / close[:-1] - 1
        out[n:] = sliding_window_view(r, n).std(axis=1, ddof=1) * math.sqrt(ANNUAL)
    return out


def target_weight(close: F) -> F:
    """그날 종가 기준 목표 비중 (σ* / σ20, 50~100%). 계산할 수 없으면 nan."""
    vol = realized_vol(close)
    tgt = np.full(len(close), np.nan)
    ok = np.flatnonzero(np.isfinite(vol))
    if len(ok) >= TARGET_DAYS:
        first = ok[0]
        tgt[first + TARGET_DAYS - 1 :] = sliding_window_view(vol[first:], TARGET_DAYS).mean(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        w = np.clip(tgt / vol, W_MIN, W_MAX)
    w[~(np.isfinite(tgt) & np.isfinite(vol) & (vol > 0))] = np.nan
    return w


def week_ends(dates: npt.NDArray[np.int32]) -> npt.NDArray[np.bool_]:
    """그 주의 마지막 거래일 (다음 거래일과 ISO 주가 다르다). 마지막 날은 다음 날이 없어 False."""
    weeks = np.array(
        [date(int(d) // 10000, int(d) // 100 % 100, int(d) % 100).isocalendar()[:2] for d in dates]
    )
    out = np.zeros(len(dates), dtype=bool)
    if len(dates) > 1:
        out[:-1] = (weeks[:-1] != weeks[1:]).any(axis=1)
    return out


@dataclass(frozen=True)
class Sim:
    dates: npt.NDArray[np.int32]
    value: F  # 종가 기준 계좌 가치 (시작 1)
    weight: F  # 종가 기준 ETF 비중
    trades: int
    turnover: float  # 바꾼 금액 합 / 평균 가치


def simulate(d: Daily, p: LabelParams, slip_bps: float, *, band: float = BAND) -> Sim:
    """첫 목표 비중이 나온 주말 다음 날 시가에 시작한다. 그 전 날짜는 결과에 넣지 않는다."""
    w_tgt = target_weight(d.close)
    ends = week_ends(d.date)
    slip = slip_bps / 10000
    buy_cost = float(p.commission_buy) + slip
    sell_cost = float(p.commission_sell) + float(p.sell_tax) + slip
    start = next((i for i in range(len(d) - 1) if ends[i] and np.isfinite(w_tgt[i])), None)
    if start is None:
        raise ValueError("목표 비중을 계산할 기록이 부족하다 (약 1년 + 20일 필요)")
    units, cash = 0.0, 1.0
    pending: float | None = float(w_tgt[start])
    values, weights, days = [], [], []
    trades, traded = 0, 0.0
    for k in range(start + 1, len(d)):
        o, c = float(d.open[k]), float(d.close[k])
        if pending is not None:
            value = units * o + cash
            delta = pending * value - units * o
            if delta > 0:
                delta = min(delta, cash / (1 + buy_cost))  # 현금보다 많이 사지 않는다 (빚 없음)
                units += delta / o
                cash -= delta * (1 + buy_cost)
            elif delta < 0:
                units += delta / o
                cash += -delta * (1 - sell_cost)
            trades += 1
            traded += abs(delta)
            pending = None
        value = units * c + cash
        values.append(value)
        weights.append(units * c / value if value > 0 else 0.0)
        days.append(int(d.date[k]))
        if ends[k] and np.isfinite(w_tgt[k]) and abs(float(w_tgt[k]) - weights[-1]) >= band:
            pending = float(w_tgt[k])
    v = np.array(values)
    return Sim(
        np.array(days, dtype=np.int32),
        v,
        np.array(weights),
        trades,
        float(traded / np.mean(v)) if len(v) else 0.0,
    )


def buy_and_hold(
    d: Daily, start_date: int, p: LabelParams, slip_bps: float
) -> tuple[npt.NDArray[np.int32], F]:
    """start_date 시가에 전부 사서 들고 있는 종가 가치 (시작 1, 첫 매수 비용 포함)."""
    k0 = int(np.searchsorted(d.date, start_date))
    cost = float(p.commission_buy) + slip_bps / 10000
    units = (1 - cost) / float(d.open[k0])
    return d.date[k0:], units * d.close[k0:]


def _daily_returns(dates: npt.NDArray[np.int32], value: F, first_value: float = 1.0) -> F:
    prev = np.concatenate([[first_value], value[:-1]])
    out: F = value / prev - 1
    return out


@dataclass(frozen=True)
class Seg:
    name: str
    days: int
    cagr: float
    vol: float
    sharpe: float
    mdd: float


def seg_stats(name: str, dates: npt.NDArray[np.int32], rets: F) -> Seg:
    if len(rets) < 2:
        return Seg(name, len(rets), math.nan, math.nan, math.nan, math.nan)
    eq = np.cumprod(1 + rets)
    a = date(int(dates[0]) // 10000, int(dates[0]) // 100 % 100, int(dates[0]) % 100)
    b = date(int(dates[-1]) // 10000, int(dates[-1]) // 100 % 100, int(dates[-1]) % 100)
    years = max((b - a).days / 365.25, 1e-9)
    sd = float(rets.std(ddof=1))
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    return Seg(
        name=name,
        days=len(rets),
        cagr=float(eq[-1] ** (1 / years) - 1),
        vol=sd * math.sqrt(ANNUAL),
        sharpe=float(rets.mean() / sd * math.sqrt(ANNUAL)) if sd > 0 else math.nan,
        mdd=float((eq / peak - 1).min()),
    )


@dataclass(frozen=True)
class Result:
    start: int
    end: int
    avg_weight: float
    min_weight: float
    trades: int
    turnover: float
    stats: dict[str, dict[str, Seg]]  # 구간 → (vt10, vt20, etf, mix) → 통계
    crashes: list[
        tuple[str, float, float, float]
    ]  # 이름, 변동성 타깃(20bp) 낙폭, ETF 낙폭, 그 구간 평균 비중
    checks: dict[str, bool]
    params: dict[str, str]
    slips: tuple[float, float]
    weights_sample: list[tuple[int, float]]
    started: str

    @property
    def passed(self) -> bool:
        return all(self.checks.values())


def run_voltarget(
    d: Daily,
    p: LabelParams,
    *,
    slips: tuple[float, float],
    split: int = SPLIT,
    end_before: int | None = None,
    progress: Callable[[str], None] | None = None,
) -> Result:
    say = progress or (lambda _m: None)
    keep = (d.open > 0) & (d.close > 0)
    if end_before is not None:
        keep &= d.date < end_before
    d = Daily(d.symbol, d.date[keep], d.open[keep], d.high[keep], d.low[keep], d.close[keep], d.volume[keep])
    sims = {f"{s:g}": simulate(d, p, s) for s in slips}
    lo, hi = (f"{s:g}" for s in slips)
    base = sims[hi]
    start = int(base.dates[0])
    say(f"시작 {start} · 매매 {base.trades}번 · 평균 비중 {base.weight.mean():.0%}")
    etf_d, etf_v = buy_and_hold(d, start, p, slips[1])
    assert np.array_equal(etf_d, base.dates)
    etf_r = _daily_returns(etf_d, etf_v)
    w_bar = float(base.weight.mean())
    mix_r = w_bar * etf_r
    series = {
        f"vt{lo}": _daily_returns(base.dates, sims[lo].value),
        f"vt{hi}": _daily_returns(base.dates, base.value),
        "etf": etf_r,
        "mix": mix_r,
    }
    segs = {
        "full": ("전 기간", np.ones(len(base.dates), dtype=bool)),
        "p1": (f"앞 기간 ({split // 10000}-{split // 100 % 100:02d} 전)", base.dates < split),
        "p2": (f"뒤 기간 ({split // 10000}-{split // 100 % 100:02d}~)", base.dates >= split),
    }
    st: dict[str, dict[str, Seg]] = {}
    for key, (name, m) in segs.items():
        st[key] = {k: seg_stats(name, base.dates[m], r[m]) for k, r in series.items()}
    crashes = []
    for name, a, b in CRASHES:
        m = (base.dates >= a) & (base.dates <= b)
        if m.sum() < 2:
            continue
        crashes.append(
            (
                name,
                seg_stats(name, base.dates[m], series[f"vt{hi}"][m]).mdd,
                seg_stats(name, base.dates[m], etf_r[m]).mdd,
                float(base.weight[m].mean()),
            )
        )
    vt = f"vt{hi}"
    checks = {
        "sharpe_full": bool(st["full"][vt].sharpe > st["full"]["mix"].sharpe),
        "sharpe_p1": bool(st["p1"][vt].sharpe > st["p1"]["mix"].sharpe),
        "sharpe_p2": bool(st["p2"][vt].sharpe > st["p2"]["mix"].sharpe),
        "mdd": bool(st["full"][vt].mdd >= st["full"]["etf"].mdd + MDD_GAIN),
    }
    sample_idx = np.linspace(0, len(base.dates) - 1, min(len(base.dates), 400)).astype(int)
    return Result(
        start=start,
        end=int(base.dates[-1]),
        avg_weight=w_bar,
        min_weight=float(base.weight.min()),
        trades=base.trades,
        turnover=base.turnover,
        stats=st,
        crashes=crashes,
        checks=checks,
        params=p.as_dict(),
        slips=slips,
        weights_sample=[(int(base.dates[i]), float(base.weight[i])) for i in sample_idx],
        started=datetime.now(KST).isoformat(timespec="seconds"),
    )


def _pct(v: float, digits: int = 1) -> str:
    return "—" if not math.isfinite(v) else f"{v * 100:+.{digits}f}%"


def _ymd(v: int) -> str:
    s = str(v)
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


def report_markdown(r: Result) -> str:
    lo, hi = (f"{s:g}" for s in r.slips)
    mark = {True: "✓", False: "✗"}
    c = r.checks
    out = [
        "# 3b 변동성 타깃팅 검증 (코스피200 ETF)",
        "",
        f"- 기간: {_ymd(r.start)} ~ {_ymd(r.end)} · 매매 {r.trades}번 · 평균 비중 {r.avg_weight:.0%} (최저 {r.min_weight:.0%}) · 연 회전 {r.turnover / max((r.end // 10000 - r.start // 10000), 1):.2f}배",
        f"- 규칙: 비중 = clip(그날까지 1년 평균 σ20 / 최근 σ20, {W_MIN:.0%}~{W_MAX:.0%}), 주말 계산 → 다음 날 시가, {BAND:.0%}p 미만 차이는 그대로. 현금 이자 0",
        f"- 비용: 수수료 매수 {r.params['commission_buy']} · 매도 {r.params['commission_sell']}, 거래세 {r.params['sell_tax']}, 슬리피지 {lo}bp / {hi}bp",
        f"- 고정 혼합 = ETF {r.avg_weight:.0%} + 현금 (매일 같은 비중, 비용 없음 — 이자 0 이면 샤프가 ETF 와 같다)",
        "",
        "## 판정",
        "",
        f"- ① 샤프 > 고정 혼합: 전 기간 {mark[c['sharpe_full']]} · 앞 {mark[c['sharpe_p1']]} · 뒤 {mark[c['sharpe_p2']]}",
        f"- ② 전 기간 최대 낙폭이 ETF 보다 {MDD_GAIN:.0%}p 이상 작다: {mark[c['mdd']]}",
        f"- **{'통과' if r.passed else '실패'}**",
        "",
    ]
    names = {
        f"vt{lo}": f"변동성 타깃 ({lo}bp)",
        f"vt{hi}": f"변동성 타깃 ({hi}bp)",
        "etf": "ETF 단순 보유",
        "mix": "고정 혼합",
    }
    for key in ("full", "p1", "p2"):
        seg = r.stats[key]
        out += [
            f"## {next(iter(seg.values())).name}",
            "",
            "| | 연평균 | 변동성 | 샤프 | 최대 낙폭 |",
            "|---|---:|---:|---:|---:|",
        ]
        for k, s in seg.items():
            out.append(
                f"| {names[k]} | {_pct(s.cagr)} | {s.vol * 100:.1f}% | {s.sharpe:.2f} | {_pct(s.mdd)} |"
            )
        out.append("")
    out += [
        "## 급락 구간 (구간 안 고점 대비 최대 낙폭)",
        "",
        f"| 구간 | 변동성 타깃 ({hi}bp) | ETF | 구간 평균 비중 |",
        "|---|---:|---:|---:|",
    ]
    for name, vt, etf, w in r.crashes:
        out.append(f"| {name} | {_pct(vt)} | {_pct(etf)} | {w:.0%} |")
    out += [
        "",
        "## 읽는 법",
        "",
        "- 비중을 낮추면 수익과 낙폭이 같이 줄어든다. 그래서 같은 평균 비중을 늘 들고 있는 고정 혼합과 비교해야 '타이밍' 효과만 보인다",
        "- 변동성은 급락이 시작된 뒤에 커지므로, 갑작스러운 하루 폭락(갭)은 줄이지 못하고 길게 이어지는 하락에서 효과가 난다",
        "",
    ]
    return "\n".join(out)


def save(out_dir: Path, r: Result) -> Path:
    d = out_dir / f"voltarget-{datetime.now(KST).strftime('%Y%m%d-%H%M%S')}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "report.md").write_text(report_markdown(r), encoding="utf-8")
    payload: dict[str, Any] = asdict(r)
    payload["passed"] = r.passed
    (d / "result.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return d
