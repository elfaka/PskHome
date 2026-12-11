"""상위 N종목 월 1회 포트폴리오 — F-3 단순 결합·F-4 LightGBM 의 실전 후보 판정 (결과 전에 고정, 2026-12-11).

실전 후보 기준: 상위 20종목 동일 비중, 월말 순위 → 다음 거래일 시가 매수, 20bp 비용(바뀐 비중만큼)으로
판정 구간마다 **연평균(CAGR) > 코스피200 ETF(069500) 이고 샤프 > ETF**. ETF 는 같은 기간 시가→시가 단순 보유(비용 없음).
평가용이라 float 배열이다.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
import numpy.typing as npt

from trader.swing.costs import LabelParams
from trader.swing.factors import Book, Cross, F, Period, cagr, mdd, net_return, sharpe

TOP_N = 20


def rank_z(v: F) -> F:
    """값 순위를 평균 0·표준편차 1 로 (nan 은 nan). 같은 값은 평균 순위."""
    out = np.full(len(v), np.nan)
    ok = np.flatnonzero(np.isfinite(v))
    if len(ok) < 2:
        return out
    x = v[ok]
    order = np.argsort(x, kind="stable")
    ranks = np.empty(len(x))
    ranks[order] = np.arange(len(x), dtype=np.float64)
    for val in np.unique(x):  # 같은 값은 평균 순위
        m = x == val
        if m.sum() > 1:
            ranks[m] = ranks[m].mean()
    sd = ranks.std()
    out[ok] = (ranks - ranks.mean()) / sd if sd > 0 else 0.0
    return out


def combo_score(cs: Cross, names: Sequence[str]) -> F:
    """names 팩터 순위 z 값의 동일 비중 평균. 하나라도 값이 없으면 nan (사지 않는다)."""
    z = np.vstack([rank_z(cs.values[f]) for f in names])
    return np.where(np.all(np.isfinite(z), axis=0), z.mean(axis=0), np.nan)


@dataclass
class TopRun:
    """리밸런싱마다 상위 N 포트폴리오 결과."""

    net: dict[str, list[float]] = field(default_factory=dict)  # 슬리피지 bp → 비용 뒤 월 수익
    buys: list[float] = field(default_factory=list)
    members: list[list[str]] = field(default_factory=list)


def top_n_run(
    crosses: Sequence[Cross], scores: Sequence[F], p: LabelParams, slips: tuple[float, ...], n: int = TOP_N
) -> TopRun:
    keys = [f"{s:g}" for s in slips]
    run = TopRun(net={k: [] for k in keys})
    book = Book()
    for cs, sc in zip(crosses, scores, strict=True):
        ok = np.flatnonzero(np.isfinite(sc))
        order = sorted(ok.tolist(), key=lambda i: (-float(sc[i]), cs.symbols[i]))[:n]
        members = [cs.symbols[i] for i in order]
        g, b, s = book.step(members, cs.ret[order] if order else np.array([]))
        run.buys.append(b)
        run.members.append(members)
        for k, slip in zip(keys, slips, strict=True):
            run.net[k].append(net_return(g, b, s, p, slip))
    return run


@dataclass(frozen=True)
class TopStats:
    name: str
    months: int
    first: int
    last: int
    cagr: dict[str, float]
    sharpe: dict[str, float]
    mdd: float  # 스트레스 슬리피지
    etf_cagr: float
    etf_sharpe: float
    etf_mdd: float
    turnover: float  # 월평균 매수 회전율 (첫 달 제외)
    stress: str

    @property
    def passed(self) -> bool:
        return bool(self.cagr[self.stress] > self.etf_cagr and self.sharpe[self.stress] > self.etf_sharpe)


def _years(a: int, b: int) -> float:
    from datetime import date

    da, db = (date(v // 10000, v // 100 % 100, v % 100) for v in (a, b))
    return max((db - da).days / 365.25, 1e-9)


def top_stats(
    name: str, idx: npt.NDArray[np.int64], ps: Sequence[Period], run: TopRun, etf: Sequence[float]
) -> TopStats:
    if len(idx) == 0:
        raise ValueError(f"{name}: 기간에 리밸런싱이 없다")
    keys = list(run.net)
    stress = keys[-1]
    years = _years(ps[idx[0]].entry, ps[idx[-1]].exit)
    e = np.array(etf, dtype=np.float64)[idx]
    nets = {k: np.array(run.net[k], dtype=np.float64)[idx] for k in keys}
    buys = np.array(run.buys)[idx]
    if idx[0] == 0:
        buys = buys[1:]
    return TopStats(
        name=name,
        months=len(idx),
        first=ps[idx[0]].rebalance,
        last=ps[idx[-1]].rebalance,
        cagr={k: cagr(v, years) for k, v in nets.items()},
        sharpe={k: sharpe(v) for k, v in nets.items()},
        mdd=mdd(nets[stress]),
        etf_cagr=cagr(e, years),
        etf_sharpe=sharpe(e),
        etf_mdd=mdd(e),
        turnover=float(np.mean(buys)) if len(buys) else math.nan,
        stress=stress,
    )


def _pct(v: float, digits: int = 1) -> str:
    return "—" if not math.isfinite(v) else f"{v * 100:+.{digits}f}%"


def _ymd(v: int) -> str:
    s = str(v)
    return f"{s[:4]}-{s[4:6]}"


def stats_table(rows: Sequence[TopStats]) -> list[str]:
    if not rows:
        return []
    lo, hi = next(iter(rows[0].cagr)), rows[0].stress
    out = [
        f"| 구간 | 개월 | CAGR {lo}bp | CAGR {hi}bp | ETF CAGR | 샤프 {hi}bp | ETF 샤프 | 낙폭 | ETF 낙폭 | 회전율 | ETF 기준 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for s in rows:
        out.append(
            f"| {s.name} ({_ymd(s.first)}~{_ymd(s.last)}) | {s.months} | {_pct(s.cagr[lo])} | {_pct(s.cagr[hi])} "
            f"| {_pct(s.etf_cagr)} | {s.sharpe[hi]:.2f} | {s.etf_sharpe:.2f} | {_pct(s.mdd)} | {_pct(s.etf_mdd)} "
            f"| {s.turnover * 100:.0f}% | {'✓' if s.passed else '✗'} |"
        )
    return out
