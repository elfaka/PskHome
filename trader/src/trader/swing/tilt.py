"""3a 대형주 안 저변동성 기울이기 (`trader swing tilt`) — 시총 가중에서 출발해 저변동성 쪽으로 조금 (2026-12-01 사용자 승인, 결과 전에 고정).

가설: F-1 의 저변동성 효과가 대형주 시총 가중 안에서도 있으면, ETF(핵심)에 무언가를 더할 수 있다.

규칙 (하나만)
- 매월 마지막 거래일(D): 코스피 보통주 중 D 에 거래했고 252거래일 이상 기록이 있는 종목, 근사 시총 상위 200
  - 근사 시총 = 지금 발행주식수(토스, `trader swing shares`) × 그날 수정 종가 — 증자·자사주 소각은 반영되지 않는다
- 기준 = 시총 가중. 기울임 = 시총 비중 × (1 + 0.5 × s), s = 60일 저변동성 순위를 −1(가장 불안정) ~ +1(가장 안정)로 펼친 값, 합 100%
- 다음 거래일 시가 매수 → 다음 리밸런싱 다음 날 시가 매도 (그날 거래하지 않으면 그 전 마지막 종가). 그날 못 사는 종목은 빼고 다시 100%
- 비용: 바뀐 비중만큼 (매수 수수료 + 슬리피지, 매도 수수료 + 거래세 + 슬리피지)

합격 기준 (둘 다)
1. 기울임 − 기준 연평균(CAGR) 차이가 20bp 비용 뒤 전 기간·앞 기간(2014-07 전)·뒤 기간 모두 > 0
2. 전 기간 정보비율(월 초과 수익 평균 ÷ 표준편차 × √12) ≥ 0.3

함께 보는 것: 근사 기준 포트폴리오의 069500 대비 추적오차(근사가 얼마나 맞는지), ETF 70% + 기울임 30% 혼합의 샤프·최대 낙폭.
한계: 상장폐지 대형주(예: 한진해운)가 없다. 업종 정보가 없어 업종 쏠림은 보지 못한다.
"""

from __future__ import annotations

import asyncio
import csv
import json
import math
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from trader.clock import KST
from trader.marketdata.stocksim_client import StockSimClient
from trader.ml.collect import common_stocks
from trader.ml.labels import LabelParams
from trader.swing.daily import Daily, clean
from trader.swing.factors import (
    HISTORY,
    Period,
    StockFactors,
    _at,
    cagr,
    calendar,
    factor_values,
    mdd,
    period_return,
    periods,
)

F = npt.NDArray[np.float64]

TOP = 200
TILT = 0.5
MARKET = "KOSPI"
SPLIT = 20140701
IR_MIN = 0.3
MIX_ETF = 0.7
SHARES_FILE = "shares.csv"


# ---------------------------------------------------------------- 발행주식수 (수집)


async def collect_shares(client: StockSimClient, out: Path, *, batch: int = 200, pause_s: float = 1.0) -> int:
    """상장 보통주 발행주식수 → CSV (symbol,market,shares,fetched_at). 200개씩, 사이에 쉰다."""
    listed = await client.universe()
    symbols = common_stocks(listed)
    rows: list[tuple[str, str, str]] = []
    for k in range(0, len(symbols), batch):
        got = await client.shares(symbols[k : k + batch])
        for s in got:
            try:
                n = Decimal(str(s.get("sharesOutstanding")))
            except InvalidOperation:
                continue
            if n > 0 and isinstance(s.get("symbol"), str):
                rows.append((str(s["symbol"]), str(s.get("market", "")), format(n, "f")))
        if k + batch < len(symbols):
            await asyncio.sleep(pause_s)
    out.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(KST).isoformat(timespec="seconds")
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["symbol", "market", "shares", "fetched_at"])
        for r in sorted(rows):
            w.writerow([*r, stamp])
    return len(rows)


def read_shares(path: Path) -> dict[str, tuple[str, float]]:
    with path.open(encoding="utf-8", newline="") as f:
        return {r["symbol"]: (r["market"], float(r["shares"])) for r in csv.DictReader(f)}


# ---------------------------------------------------------------- 비중


def tilt_scores(low_vol: F) -> F:
    """저변동성 값(높을수록 안정)의 순위를 −1 ~ +1 로. nan 은 0 (기울이지 않음)."""
    out = np.zeros(len(low_vol))
    ok = np.flatnonzero(np.isfinite(low_vol))
    if len(ok) >= 2:
        order = ok[np.argsort(low_vol[ok], kind="stable")]
        out[order] = np.arange(len(order)) / (len(order) - 1) * 2 - 1
    return out


def tilted(cap: F, s: F, k: float = TILT) -> F:
    w = cap / cap.sum() * (1 + k * s)
    out: F = w / w.sum()
    return out


@dataclass
class WeightBook:
    """목표 비중으로 맞추는 포트폴리오 — 기간 끝 비중(가격 반영)에서 다음 목표로 가는 회전율."""

    weights: dict[str, float] = field(default_factory=dict)

    def step(self, symbols: Sequence[str], target: F, rets: F) -> tuple[float, float, float]:
        tgt = dict(zip(symbols, target.tolist(), strict=True))
        keys = set(tgt) | set(self.weights)
        buys = sum(max(tgt.get(x, 0.0) - self.weights.get(x, 0.0), 0.0) for x in keys)
        sells = sum(max(self.weights.get(x, 0.0) - tgt.get(x, 0.0), 0.0) for x in keys)
        gross = float(np.dot(target, rets))
        self.weights = {x: w * (1 + r) / (1 + gross) for x, w, r in zip(symbols, target, rets, strict=True)}
        return gross, buys, sells


def net(gross: float, buys: float, sells: float, p: LabelParams, slip_bps: float) -> float:
    slip = slip_bps / 10000
    cost = buys * (float(p.commission_buy) + slip) + sells * (
        float(p.commission_sell) + float(p.sell_tax) + slip
    )
    return (1 - cost) * (1 + gross) - 1


# ---------------------------------------------------------------- 실행


@dataclass(frozen=True)
class Cross:
    symbols: list[str]
    cap: F
    low_vol: F
    ret: F


def cross_section(
    stocks: Sequence[StockFactors], shares: dict[str, tuple[str, float]], per: Period, top: int = TOP
) -> Cross:
    rows: list[tuple[float, str, int, int]] = []
    for k, s in enumerate(stocks):
        info = shares.get(s.symbol)
        if info is None or info[0] != MARKET:
            continue
        i = _at(s, per.rebalance)
        if i < HISTORY:
            continue
        rows.append((float(s.close[i]) * info[1], s.symbol, k, i))
    rows.sort(key=lambda r: (-r[0], r[1]))
    syms, caps, lv, rets = [], [], [], []
    for cap, sym, k, i in rows[:top]:
        r = period_return(stocks[k], per.entry, per.exit)
        if not math.isfinite(r):
            continue  # 산 날 거래하지 않았다
        syms.append(sym)
        caps.append(cap)
        lv.append(float(stocks[k].values["low_vol"][i]))
        rets.append(r)
    return Cross(syms, np.array(caps), np.array(lv), np.array(rets))


@dataclass(frozen=True)
class Seg:
    name: str
    months: int
    base_cagr: float
    tilt_cagr: dict[str, float]
    etf_cagr: float
    excess: float  # 스트레스 슬리피지 기울임 CAGR − 기준 CAGR
    ir: float
    te: float  # 기울임 vs 기준 추적오차 (연)
    base_te_etf: float  # 근사 기준 vs ETF 추적오차 (연)
    tilt_mdd: float
    base_mdd: float
    etf_mdd: float
    mix_sharpe: float
    etf_sharpe: float
    mix_mdd: float
    turnover: float  # 기울임 월평균 매수 회전율


@dataclass(frozen=True)
class Result:
    periods: list[Period]
    segs: dict[str, Seg]
    checks: dict[str, bool]
    sizes: list[int]
    params: dict[str, str]
    slips: tuple[float, float]
    stocks: int
    with_shares: int
    started: str

    @property
    def passed(self) -> bool:
        return all(self.checks.values())


def _years(per: Sequence[Period]) -> float:
    from datetime import date

    a, b = per[0].entry, per[-1].exit
    da = date(a // 10000, a // 100 % 100, a % 100)
    db = date(b // 10000, b // 100 % 100, b % 100)
    return max((db - da).days / 365.25, 1e-9)


def _sharpe(r: F) -> float:
    sd = float(r.std(ddof=1)) if len(r) > 1 else math.nan
    return float(r.mean() / sd * math.sqrt(12)) if sd and sd > 0 else math.nan


def run_tilt(
    series: Sequence[Daily],
    shares: dict[str, tuple[str, float]],
    etf: Daily,
    p: LabelParams,
    *,
    slips: tuple[float, float],
    start: int = 20030101,
    split: int = SPLIT,
    top: int = TOP,
    end_before: int | None = None,
    progress: Callable[[str], None] | None = None,
) -> Result:
    say = progress or (lambda _m: None)
    stocks = [factor_values(c) for c in (clean(d) for d in series) if len(c) > 0]
    with_shares = sum(1 for s in stocks if s.symbol in shares)
    if with_shares == 0:
        raise ValueError("발행주식수가 있는 종목이 없다 (trader swing shares 먼저)")
    cal = calendar(stocks, end_before)
    ps = periods(cal, start)
    if len(ps) < 24:
        raise ValueError(f"리밸런싱이 {len(ps)}번뿐이다")
    etf_f = factor_values(clean(etf))
    keys = [f"{s:g}" for s in slips]
    base_b, tilt_b = WeightBook(), WeightBook()
    base_r: dict[str, list[float]] = {k: [] for k in keys}
    tilt_r: dict[str, list[float]] = {k: [] for k in keys}
    etf_r: list[float] = []
    buys_t: list[float] = []
    sizes: list[int] = []
    for n, per in enumerate(ps):
        cs = cross_section(stocks, shares, per, top)
        sizes.append(len(cs.symbols))
        if not cs.symbols:
            raise ValueError(f"{per.rebalance}: 대상 종목이 없다")
        wb = cs.cap / cs.cap.sum()
        wt = tilted(cs.cap, tilt_scores(cs.low_vol))
        gb, bb, sb = base_b.step(cs.symbols, wb, cs.ret)
        gt, bt, st = tilt_b.step(cs.symbols, wt, cs.ret)
        buys_t.append(bt)
        for k, slip in zip(keys, slips, strict=True):
            base_r[k].append(net(gb, bb, sb, p, slip))
            tilt_r[k].append(net(gt, bt, st, p, slip))
        e = period_return(etf_f, per.entry, per.exit)
        etf_r.append(e if math.isfinite(e) else 0.0)
        if (n + 1) % 48 == 0:
            say(f"  {n + 1}/{len(ps)} 리밸런싱 ({per.rebalance}, {len(cs.symbols)}종목)")
    hi = keys[-1]
    rebal = np.array([x.rebalance for x in ps])
    cut = f"{split // 10000}-{split // 100 % 100:02d}"
    segs_def = {
        "full": ("전 기간", np.ones(len(ps), dtype=bool)),
        "p1": (f"앞 기간 ({cut} 전)", rebal < split),
        "p2": (f"뒤 기간 ({cut}~)", rebal >= split),
    }
    E = np.array(etf_r)
    segs: dict[str, Seg] = {}
    for key, (name, m) in segs_def.items():
        idx = np.flatnonzero(m)
        sub = [ps[i] for i in idx]
        yrs = _years(sub)
        b = np.array(base_r[hi])[idx]
        t = {k: np.array(tilt_r[k])[idx] for k in keys}
        act = t[hi] - b
        mix = MIX_ETF * E[idx] + (1 - MIX_ETF) * t[hi]
        bt_ = np.array(buys_t)[idx]
        if idx[0] == 0:
            bt_ = bt_[1:]
        segs[key] = Seg(
            name=name,
            months=len(idx),
            base_cagr=cagr(b, yrs),
            tilt_cagr={k: cagr(v, yrs) for k, v in t.items()},
            etf_cagr=cagr(E[idx], yrs),
            excess=cagr(t[hi], yrs) - cagr(b, yrs),
            ir=_sharpe(act),
            te=float(act.std(ddof=1) * math.sqrt(12)),
            base_te_etf=float((b - E[idx]).std(ddof=1) * math.sqrt(12)),
            tilt_mdd=mdd(t[hi]),
            base_mdd=mdd(b),
            etf_mdd=mdd(E[idx]),
            mix_sharpe=_sharpe(mix),
            etf_sharpe=_sharpe(E[idx]),
            mix_mdd=mdd(mix),
            turnover=float(bt_.mean()) if len(bt_) else math.nan,
        )
    checks = {
        "excess_full": bool(segs["full"].excess > 0),
        "excess_p1": bool(segs["p1"].excess > 0),
        "excess_p2": bool(segs["p2"].excess > 0),
        "ir": bool(segs["full"].ir >= IR_MIN),
    }
    return Result(
        periods=ps,
        segs=segs,
        checks=checks,
        sizes=sizes,
        params=p.as_dict(),
        slips=slips,
        stocks=len(stocks),
        with_shares=with_shares,
        started=datetime.now(KST).isoformat(timespec="seconds"),
    )


# ---------------------------------------------------------------- 보고서


def _pct(v: float, digits: int = 1) -> str:
    return "—" if not math.isfinite(v) else f"{v * 100:+.{digits}f}%"


def _ymd(v: int) -> str:
    s = str(v)
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


def report_markdown(r: Result) -> str:
    lo, hi = (f"{s:g}" for s in r.slips)
    mark = {True: "✓", False: "✗"}
    c = r.checks
    first, last = r.periods[0], r.periods[-1]
    out = [
        "# 3a 대형주 저변동성 기울이기 검증",
        "",
        f"- 기간: 리밸런싱 {_ymd(first.rebalance)} ~ {_ymd(last.rebalance)} ({len(r.periods)}번), 평균 {np.mean(r.sizes):.0f}종목 (발행주식수 있는 종목 {r.with_shares}/{r.stocks})",
        f"- 대상: 코스피 보통주 근사 시총(지금 발행주식수 × 수정 종가) 상위 {TOP}. 기울임 = 시총 비중 × (1 + {TILT:g} × 저변동성 순위 −1~+1)",
        f"- 비용: 수수료 매수 {r.params['commission_buy']} · 매도 {r.params['commission_sell']}, 거래세 {r.params['sell_tax']}, 슬리피지 {lo}bp / {hi}bp",
        f"- 합격(결과 전에 고정): ① 기울임 − 기준 CAGR({hi}bp) > 0 전 기간·두 기간 ② 전 기간 정보비율 ≥ {IR_MIN:g}",
        "- 한계: 상장폐지 대형주 없음, 업종 쏠림 미확인, 시총은 근사",
        "",
        "## 판정",
        "",
        f"- ① 초과 CAGR > 0: 전 기간 {mark[c['excess_full']]} · 앞 {mark[c['excess_p1']]} · 뒤 {mark[c['excess_p2']]}",
        f"- ② 정보비율 ≥ {IR_MIN:g}: {mark[c['ir']]}",
        f"- **{'통과' if r.passed else '실패'}**",
        "",
        f"| 구간 | 개월 | 기준(시총) CAGR | 기울임 {lo}bp | 기울임 {hi}bp | 초과 | 정보비율 | 추적오차 | ETF CAGR | 기준 vs ETF 추적오차 | 기울임 회전율 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in r.segs.values():
        out.append(
            f"| {s.name} | {s.months} | {_pct(s.base_cagr)} | {_pct(s.tilt_cagr[lo])} | {_pct(s.tilt_cagr[hi])} "
            f"| **{_pct(s.excess, 2)}** | {s.ir:.2f} | {s.te * 100:.1f}% | {_pct(s.etf_cagr)} | {s.base_te_etf * 100:.1f}% | {s.turnover * 100:.0f}% |"
        )
    out += [
        "",
        f"## 낙폭과 ETF {MIX_ETF:.0%} + 기울임 {1 - MIX_ETF:.0%} 혼합 (월 단위)",
        "",
        "| 구간 | 기울임 낙폭 | 기준 낙폭 | ETF 낙폭 | 혼합 샤프 | ETF 샤프 | 혼합 낙폭 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for s in r.segs.values():
        out.append(
            f"| {s.name} | {_pct(s.tilt_mdd)} | {_pct(s.base_mdd)} | {_pct(s.etf_mdd)} | {s.mix_sharpe:.2f} | {s.etf_sharpe:.2f} | {_pct(s.mix_mdd)} |"
        )
    out += [
        "",
        "## 읽는 법",
        "",
        "- 기준 vs ETF 추적오차가 작을수록 근사 시총 포트폴리오가 코스피200 을 잘 흉내 낸 것이다 (크면 근사가 거칠다)",
        "- 정보비율 = 기준 대비 월 초과 수익의 평균 ÷ 표준편차 × √12. 0.3 이상이면 기울이기가 꾸준하다고 본다",
        "",
    ]
    return "\n".join(out)


def save(out_dir: Path, r: Result) -> Path:
    d = out_dir / f"tilt-{datetime.now(KST).strftime('%Y%m%d-%H%M%S')}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "report.md").write_text(report_markdown(r), encoding="utf-8")
    payload: dict[str, Any] = {
        "started": r.started,
        "params": r.params,
        "slips": list(r.slips),
        "checks": r.checks,
        "passed": r.passed,
        "segs": {k: asdict(v) for k, v in r.segs.items()},
    }
    (d / "result.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return d
