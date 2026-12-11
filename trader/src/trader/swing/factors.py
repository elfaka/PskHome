"""F-1 가격 팩터 검증 (`trader swing factors`) — 월별 5분위, 논문 정의 그대로 (2026-12-01 사용자 승인, 결과 전에 고정).

방식 (Fama-French 식 분위 포트폴리오)
- 매월 마지막 거래일(D) 종가까지의 값으로 순위를 매긴다. 대상: D 에 거래했고, 252거래일 이상 기록이 있고,
  D 까지 60거래일 평균 거래대금(종가×거래량) 상위 300 (`backtest.liquidity_top` 과 같은 정의)
- 다음 거래일(E) 시가에 사고, 다음 리밸런싱의 E 시가에 판다. 분위 안은 동일 비중.
  E 에 거래하지 않는 종목은 사지 않는다. 팔 날 거래하지 않으면(정지·기록 끝) 그 전 마지막 종가로 정리한다
- 비용: 바뀐 비중만큼 — 산 비중 × (매수 수수료 + 슬리피지), 판 비중 × (매도 수수료 + 거래세 + 슬리피지)

팩터 (높을수록 좋다고 보는 방향으로 부호를 맞춘다)
| 이름 | 정의 | 논문 |
|---|---|---|
| momentum | 252거래일 전 → 21거래일 전 수익률 (최근 한 달 제외) | Jegadeesh & Titman (1993) |
| reversal | −(최근 21거래일 수익률) | Jegadeesh (1990) |
| low_vol | −(최근 60거래일 일간 수익률 표준편차) | Ang·Hodrick·Xing·Zhang (2006), Frazzini & Pedersen (2014) |
| high52 | 종가 ÷ 최근 252거래일 최고가 | George & Hwang (2004) |

합격 기준 (결과 전에 고정, 셋 다)
1. 상위−하위 분위 월 수익 차이(비용 전) 전 기간 Newey-West(6) t ≥ 3 (Harvey·Liu·Zhu 2016)
2. 상위 분위만 산 경우 스트레스 슬리피지(20bp) 비용 차감 후 연평균(CAGR)이 300종목 동일 비중(같은 비용)보다 높다
3. 2번이 두 기간(2003-01~2014-06 리밸런싱, 2014-07~) 모두 성립

한계: 상장폐지 종목이 데이터에 없다 (생존 편향 — 단기 반전처럼 많이 빠진 종목을 사는 쪽이 실제보다 좋게 나온다).
평가용이라 float 배열이다 (주문 금액 계산이 아니다).
"""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
from numpy.lib.stride_tricks import sliding_window_view

from trader.clock import KST
from trader.swing.costs import LabelParams
from trader.swing.daily import Daily, clean

F = npt.NDArray[np.float64]
I32 = npt.NDArray[np.int32]

FACTORS: tuple[str, ...] = ("momentum", "reversal", "low_vol", "high52")
FACTOR_NAMES = {
    "momentum": "모멘텀 12-1",
    "reversal": "단기 반전 (1개월)",
    "low_vol": "저변동성 (60일)",
    "high52": "52주 신고가 근접도",
}
HISTORY = 252  # 순위에 들려면 이만큼(+1) 기록이 있어야 한다
LIQUIDITY_DAYS = 60
UNIVERSE_TOP = 300
QUANTILES = 5
NW_LAGS = 6
T_MIN = 3.0
SPLIT = 20140701  # 리밸런싱일 기준 두 기간
MIN_STOCKS_PER_DAY = 100  # 이보다 적게 거래한 날은 달력에서 뺀다 (일부 종목만 받은 날)


# ---------------------------------------------------------------- 팩터 값 (종목별, 그날 종가까지)


@dataclass(frozen=True)
class StockFactors:
    symbol: str
    date: I32
    open: F
    close: F
    tv: F  # 60거래일 평균 거래대금
    values: dict[str, F]


def _nan(n: int) -> F:
    return np.full(n, np.nan)


def factor_values(d: Daily) -> StockFactors:
    """종목 하나의 날마다 팩터 값. i 번째 값은 i 번째 날 종가까지만 쓴다 (기록 부족이면 nan)."""
    n = len(d)
    c, h = d.close, d.high
    tv = _nan(n)
    if n >= LIQUIDITY_DAYS:
        tv[LIQUIDITY_DAYS - 1 :] = sliding_window_view(c * d.volume, LIQUIDITY_DAYS).mean(axis=1)
    mom, rev, lowvol, hi52 = _nan(n), _nan(n), _nan(n), _nan(n)
    if n > HISTORY:
        mom[HISTORY:] = c[HISTORY - 21 : n - 21] / c[: n - HISTORY] - 1
    if n > 21:
        rev[21:] = -(c[21:] / c[:-21] - 1)
    if n > 60:
        rets = c[1:] / c[:-1] - 1
        lowvol[60:] = -sliding_window_view(rets, 60).std(axis=1, ddof=1)
    if n >= HISTORY:
        hi52[HISTORY - 1 :] = c[HISTORY - 1 :] / sliding_window_view(h, HISTORY).max(axis=1)
    return StockFactors(
        d.symbol,
        d.date,
        d.open,
        d.close,
        tv,
        {"momentum": mom, "reversal": rev, "low_vol": lowvol, "high52": hi52},
    )


# ---------------------------------------------------------------- 달력·리밸런싱


def calendar(stocks: Sequence[StockFactors], end_before: int | None = None) -> I32:
    """거래일 = MIN_STOCKS_PER_DAY 종목 이상 거래한 날 (end_before 이후는 뺀다)."""
    days, counts = np.unique(np.concatenate([s.date for s in stocks]), return_counts=True)
    keep = counts >= min(MIN_STOCKS_PER_DAY, max(1, len(stocks) // 2))
    if end_before is not None:
        keep &= days < end_before
    return days[keep].astype(np.int32)


@dataclass(frozen=True)
class Period:
    rebalance: int  # D — 순위를 매기는 날 (월 마지막 거래일)
    entry: int  # E — 다음 거래일 시가에 산다
    exit: int  # 다음 리밸런싱의 E — 시가에 판다


def periods(cal: I32, start: int) -> list[Period]:
    """월 마지막 거래일 D(≥ start) 마다 (D, 다음 날, 다음 달의 다음 날). 끝이 없는 마지막 달은 뺀다."""
    month = cal // 100
    last = np.flatnonzero(month[:-1] != month[1:])  # 마지막 날의 위치 (다음 날이 있어야 한다)
    pairs = [(int(cal[i]), int(cal[i + 1])) for i in last if cal[i] >= start]
    return [Period(d, e, pairs[k + 1][1]) for k, (d, e) in enumerate(pairs[:-1])]


def _at(s: StockFactors, day: int) -> int:
    """day 의 행 번호 (그날 거래하지 않았으면 -1)."""
    i = int(np.searchsorted(s.date, day))
    return i if i < len(s.date) and s.date[i] == day else -1


def period_return(s: StockFactors, entry: int, exit_day: int) -> float:
    """E 시가에 사서 X 시가에 판 수익. E 에 거래하지 않으면 nan. X 에 거래하지 않으면 그 전 마지막 종가."""
    i = _at(s, entry)
    if i < 0 or not s.open[i] > 0:
        return math.nan
    x = _at(s, exit_day)
    if x >= 0:
        px = s.open[x]
    else:
        last = int(np.searchsorted(s.date, exit_day)) - 1  # exit_day 전 마지막 행 (≥ i)
        px = s.close[last]
    return float(px / s.open[i] - 1)


@dataclass(frozen=True)
class Cross:
    """한 리밸런싱의 대상 종목 (거래대금 상위 N, E 에 살 수 있는 종목) — 팩터 값과 보유 수익."""

    symbols: list[str]
    values: dict[str, F]
    ret: F


def cross_section(
    stocks: Sequence[StockFactors], p: Period, top: int = UNIVERSE_TOP, names: Sequence[str] = FACTORS
) -> Cross:
    rows: list[tuple[float, str, int, int]] = []
    for k, s in enumerate(stocks):
        i = _at(s, p.rebalance)
        if i < HISTORY or not np.isfinite(s.tv[i]):
            continue
        rows.append((float(s.tv[i]), s.symbol, k, i))
    rows.sort(key=lambda r: (-r[0], r[1]))
    chosen = rows[:top]
    syms: list[str] = []
    rets: list[float] = []
    vals: dict[str, list[float]] = {f: [] for f in names}
    for _, sym, k, i in chosen:
        r = period_return(stocks[k], p.entry, p.exit)
        if not math.isfinite(r):
            continue  # E 에 거래하지 않았다 — 사지 못한다
        syms.append(sym)
        rets.append(r)
        for f in names:
            vals[f].append(float(stocks[k].values[f][i]))
    return Cross(
        syms, {f: np.array(v, dtype=np.float64) for f, v in vals.items()}, np.array(rets, dtype=np.float64)
    )


def quantile_of(values: F, q: int = QUANTILES) -> npt.NDArray[np.int64]:
    """값 순위로 0..q-1 (q-1 = 가장 높은 값). nan 은 -1. 같은 값은 먼저 나온 쪽이 낮은 순위."""
    out = np.full(len(values), -1, dtype=np.int64)
    ok = np.flatnonzero(np.isfinite(values))
    if len(ok) < q:
        return out
    order = ok[np.argsort(values[ok], kind="stable")]
    out[order] = np.arange(len(order)) * q // len(order)
    return out


def _spearman(a: F, b: F) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < 10:
        return math.nan
    ra = np.argsort(np.argsort(a[ok])).astype(np.float64)
    rb = np.argsort(np.argsort(b[ok])).astype(np.float64)
    return float(np.corrcoef(ra, rb)[0, 1])


# ---------------------------------------------------------------- 비용 (바뀐 비중만큼)


@dataclass
class Book:
    """동일 비중 포트폴리오 하나의 비중 기록 — 기간 끝의 비중(가격 변동 반영)에서 다음 목표로 가는 회전율을 잰다."""

    weights: dict[str, float] = field(default_factory=dict)

    def step(self, members: Sequence[str], rets: F) -> tuple[float, float, float]:
        """(비용 전 수익, 산 비중, 판 비중). 종목이 없으면 현금(0)."""
        target = {s: 1.0 / len(members) for s in members} if len(members) else {}
        keys = set(target) | set(self.weights)
        buys = sum(max(target.get(s, 0.0) - self.weights.get(s, 0.0), 0.0) for s in keys)
        sells = sum(max(self.weights.get(s, 0.0) - target.get(s, 0.0), 0.0) for s in keys)
        if not len(members):
            self.weights = {}
            return 0.0, buys, sells
        gross = float(np.mean(rets))
        self.weights = {
            s: (1.0 / len(members)) * (1 + r) / (1 + gross) for s, r in zip(members, rets, strict=True)
        }
        return gross, buys, sells


def net_return(gross: float, buys: float, sells: float, p: LabelParams, slip_bps: float) -> float:
    slip = slip_bps / 10_000
    cost = buys * (float(p.commission_buy) + slip) + sells * (
        float(p.commission_sell) + float(p.sell_tax) + slip
    )
    return (1 - cost) * (1 + gross) - 1


# ---------------------------------------------------------------- 통계


def nw_t(x: F, lags: int = NW_LAGS) -> float:
    """평균의 Newey-West t 값 (Bartlett 가중)."""
    x = x[np.isfinite(x)]
    n = len(x)
    if n < 3:
        return math.nan
    e = x - x.mean()
    s = float(e @ e) / n
    for lag in range(1, min(lags, n - 1) + 1):
        s += 2 * (1 - lag / (lags + 1)) * float(e[lag:] @ e[:-lag]) / n
    if s <= 0:
        return math.nan
    return float(x.mean() / math.sqrt(s / n))


def _years(entry: int, exit_day: int) -> float:
    a, b = (date(v // 10000, v // 100 % 100, v % 100) for v in (entry, exit_day))
    return max((b - a).days / 365.25, 1e-9)


def cagr(rets: F, years: float) -> float:
    if len(rets) == 0:
        return math.nan
    return float(np.prod(1 + rets) ** (1 / years) - 1)


def sharpe(rets: F) -> float:
    """월 수익의 연환산 샤프 (무위험 이자 0, 평균 / 표준편차 × √12)."""
    x = rets[np.isfinite(rets)]
    if len(x) < 3 or float(x.std(ddof=1)) == 0:
        return math.nan
    return float(x.mean() / x.std(ddof=1) * math.sqrt(12))


def mdd(rets: F) -> float:
    if len(rets) == 0:
        return math.nan
    eq = np.cumprod(1 + rets)
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    return float((eq / peak - 1).min())


# ---------------------------------------------------------------- 실행


@dataclass
class FactorRun:
    """팩터 하나 — 리밸런싱마다 값."""

    gross: list[list[float]] = field(default_factory=list)  # [기간][분위] 비용 전
    top_net: dict[str, list[float]] = field(default_factory=dict)  # 슬리피지 bp → 상위 분위 비용 차감
    top_buys: list[float] = field(default_factory=list)
    ic: list[float] = field(default_factory=list)
    counts: list[list[int]] = field(default_factory=list)


@dataclass(frozen=True)
class SegmentStats:
    name: str
    months: int
    spread_mean: float  # 상위−하위 월평균 (비용 전)
    spread_t: float
    ic_mean: float
    ic_t: float
    quantile_mean: list[float]  # 분위별 월평균 (비용 전, 낮은 → 높은)
    top_cagr: dict[str, float]  # 슬리피지 → CAGR
    universe_cagr: dict[str, float]
    etf_cagr: float
    top_mdd: float  # 스트레스 슬리피지
    universe_mdd: float
    etf_mdd: float
    top_turnover: float  # 상위 분위 월평균 매수 회전율 (첫 달 제외)

    @property
    def excess(self) -> float:
        """스트레스 슬리피지에서 상위 분위 CAGR − 동일 비중 CAGR."""
        k = max(self.top_cagr, key=float)
        return self.top_cagr[k] - self.universe_cagr[k]


@dataclass(frozen=True)
class FactorResult:
    factor: str
    full: SegmentStats
    dev: SegmentStats
    recent: SegmentStats

    @property
    def checks(self) -> dict[str, bool]:
        return {
            "t": bool(self.full.spread_t >= T_MIN),
            "excess_full": bool(self.full.excess > 0),
            "excess_both": bool(self.dev.excess > 0 and self.recent.excess > 0),
        }

    @property
    def passed(self) -> bool:
        return all(self.checks.values())


@dataclass(frozen=True)
class Result:
    names: tuple[str, ...]
    periods: list[Period]
    factors: list[FactorResult]
    slips: tuple[float, float]
    params: dict[str, str]
    universe_top: int
    stocks: int
    universe_sizes: list[int]
    runs: dict[str, FactorRun]
    universe_net: dict[str, list[float]]
    etf: list[float]
    started: str


def _segment(
    name: str,
    sel: npt.NDArray[np.bool_],
    ps: list[Period],
    run: FactorRun,
    universe_net: dict[str, list[float]],
    etf: F,
    slips: tuple[float, float],
) -> SegmentStats:
    idx = np.flatnonzero(sel)
    if len(idx) == 0:
        raise ValueError(f"{name}: 기간에 리밸런싱이 없다")
    years = _years(ps[idx[0]].entry, ps[idx[-1]].exit)
    g = np.array(run.gross, dtype=np.float64)[idx]
    spread = g[:, -1] - g[:, 0]
    ic = np.array(run.ic, dtype=np.float64)[idx]
    keys = [f"{s:g}" for s in slips]
    top = {k: np.array(run.top_net[k])[idx] for k in keys}
    uni = {k: np.array(universe_net[k])[idx] for k in keys}
    buys = np.array(run.top_buys)[idx]
    if idx[0] == 0:
        buys = buys[1:]  # 첫 달은 전부 산다
    stress = keys[-1]
    return SegmentStats(
        name=name,
        months=len(idx),
        spread_mean=float(np.nanmean(spread)),
        spread_t=nw_t(spread),
        ic_mean=float(np.nanmean(ic)),
        ic_t=nw_t(ic),
        quantile_mean=[float(v) for v in np.nanmean(g, axis=0)],
        top_cagr={k: cagr(top[k], years) for k in keys},
        universe_cagr={k: cagr(uni[k], years) for k in keys},
        etf_cagr=cagr(etf[idx], years),
        top_mdd=mdd(top[stress]),
        universe_mdd=mdd(uni[stress]),
        etf_mdd=mdd(etf[idx]),
        top_turnover=float(np.mean(buys)) if len(buys) else math.nan,
    )


def run_factors(
    series: Sequence[Daily],
    etf: Daily,
    p: LabelParams,
    *,
    slips: tuple[float, float],
    start: int = 20030101,
    split: int = SPLIT,
    universe_top: int = UNIVERSE_TOP,
    end_before: int | None = None,
    progress: Callable[[str], None] | None = None,
    names: tuple[str, ...] = FACTORS,
    stocks: Sequence[StockFactors] | None = None,
) -> Result:
    """names 팩터마다 월별 5분위. stocks 를 주면 그 팩터 값을 쓴다 (없으면 series 로 가격 팩터를 계산한다)."""
    say = progress or (lambda _m: None)
    started = datetime.now(KST).isoformat(timespec="seconds")
    if stocks is None:
        stocks = [factor_values(clean(d)) for d in series if len(d) > 0]
    stocks = [s for s in stocks if len(s.date) > 0]
    if not stocks:
        raise ValueError("일봉이 없다")
    say(f"종목 {len(stocks)}개 팩터 값 계산 완료")
    cal = calendar(stocks, end_before)
    ps = periods(cal, start)
    if len(ps) < 24:
        raise ValueError(f"리밸런싱이 {len(ps)}번뿐이다 (24번 이상 필요)")
    etf_f = factor_values(clean(etf))
    keys = [f"{s:g}" for s in slips]
    runs = {f: FactorRun(top_net={k: [] for k in keys}) for f in names}
    books = {f: [Book() for _ in range(QUANTILES)] for f in names}
    uni_book = Book()
    universe_net: dict[str, list[float]] = {k: [] for k in keys}
    etf_rets: list[float] = []
    sizes: list[int] = []
    for n, per in enumerate(ps):
        cs = cross_section(stocks, per, universe_top, names)
        sizes.append(len(cs.symbols))
        g, b, s = uni_book.step(cs.symbols, cs.ret)
        for k, slip in zip(keys, slips, strict=True):
            universe_net[k].append(net_return(g, b, s, p, slip))
        r_etf = period_return(etf_f, per.entry, per.exit)
        etf_rets.append(r_etf if math.isfinite(r_etf) else 0.0)
        for f in names:
            q = quantile_of(cs.values[f])
            row, cnt = [], []
            for j in range(QUANTILES):
                m = q == j
                members = [cs.symbols[i] for i in np.flatnonzero(m)]
                gj, bj, sj = books[f][j].step(members, cs.ret[m])
                row.append(gj)
                cnt.append(len(members))
                if j == QUANTILES - 1:
                    runs[f].top_buys.append(bj)
                    for k, slip in zip(keys, slips, strict=True):
                        runs[f].top_net[k].append(net_return(gj, bj, sj, p, slip))
            runs[f].gross.append(row)
            runs[f].counts.append(cnt)
            runs[f].ic.append(_spearman(cs.values[f], cs.ret))
        if (n + 1) % 24 == 0:
            say(f"  {n + 1}/{len(ps)} 리밸런싱 ({per.rebalance})")
    rebal = np.array([x.rebalance for x in ps])
    etf_arr = np.array(etf_rets)
    cut = f"{split // 10000}-{split // 100 % 100:02d}"
    segs = {
        "full": ("전 기간", np.ones(len(ps), dtype=bool)),
        "dev": (f"앞 기간 ({cut} 전)", rebal < split),
        "recent": (f"뒤 기간 ({cut}~)", rebal >= split),
    }
    results = []
    for f in names:
        st = {
            key: _segment(name, sel, ps, runs[f], universe_net, etf_arr, slips)
            for key, (name, sel) in segs.items()
        }
        results.append(FactorResult(f, st["full"], st["dev"], st["recent"]))
    return Result(
        names=names,
        periods=ps,
        factors=results,
        slips=slips,
        params=p.as_dict(),
        universe_top=universe_top,
        stocks=len(stocks),
        universe_sizes=sizes,
        runs=runs,
        universe_net=universe_net,
        etf=etf_rets,
        started=started,
    )


# ---------------------------------------------------------------- 보고서


def _pct(v: float, digits: int = 2) -> str:
    return "—" if not math.isfinite(v) else f"{v * 100:+.{digits}f}%"


def _ymd(v: int) -> str:
    s = str(v)
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


def report_markdown(
    r: Result,
    *,
    title: str = "F-1 가격 팩터 검증 (월별 5분위)",
    labels: dict[str, str] | None = None,
    reference: Sequence[str] = (),
) -> str:
    """reference 팩터는 표에 남기되 판정하지 않는다 ("참고")."""
    labels = labels or FACTOR_NAMES
    lo, hi = (f"{s:g}" for s in r.slips)
    first, last = r.periods[0], r.periods[-1]
    out = [
        f"# {title}",
        "",
        f"- 기간: 리밸런싱 {_ymd(first.rebalance)} ~ {_ymd(last.rebalance)} ({len(r.periods)}번), 보유 마지막 {_ymd(last.exit)}",
        f"- 대상: 그날 거래·252거래일 이상 기록·60일 평균 거래대금 상위 {r.universe_top} (평균 {np.mean(r.universe_sizes):.0f}종목, 전체 {r.stocks}종목)",
        "- 매매: 월 마지막 거래일 종가로 순위 → 다음 거래일 시가 매수 → 다음 리밸런싱 다음 날 시가 매도, 분위 안 동일 비중",
        f"- 비용: 수수료 매수 {r.params['commission_buy']} · 매도 {r.params['commission_sell']}, 거래세 {r.params['sell_tax']}, "
        f"슬리피지 {lo}bp / {hi}bp (바뀐 비중만큼)",
        f"- 합격 기준(결과 전에 고정): ① 상위−하위 월 차이 Newey-West({NW_LAGS}) t ≥ {T_MIN:g} "
        f"② 상위 분위 {hi}bp 차감 CAGR > {r.universe_top}종목 동일 비중 ③ ②가 두 기간 모두",
        "- 한계: 상장폐지 종목이 없다 (생존 편향). 낙폭은 월 단위라 실제보다 작게 나온다",
        "",
        "## 판정",
        "",
        "| 팩터 | ① t | ② 초과 CAGR (전 기간) | ③ 앞 / 뒤 기간 | 판정 |",
        "|---|---:|---:|---:|---|",
    ]
    for fr in r.factors:
        c = fr.checks
        out.append(
            f"| {labels[fr.factor]} | {fr.full.spread_t:.2f} {'✓' if c['t'] else '✗'} "
            f"| {_pct(fr.full.excess)} {'✓' if c['excess_full'] else '✗'} "
            f"| {_pct(fr.dev.excess)} / {_pct(fr.recent.excess)} {'✓' if c['excess_both'] else '✗'} "
            f"| **{'참고 (판정 안 함)' if fr.factor in reference else '통과' if fr.passed else '실패'}** |"
        )
    for fr in r.factors:
        out += ["", f"## {labels[fr.factor]}", ""]
        out += [
            "| 구간 | 개월 | 하위→상위 분위 월평균 (비용 전) | 상위−하위 | t | IC | IC t | 상위 회전율 |",
            "|---|---:|---|---:|---:|---:|---:|---:|",
        ]
        for s in (fr.full, fr.dev, fr.recent):
            qs = " · ".join(_pct(v) for v in s.quantile_mean)
            out.append(
                f"| {s.name} | {s.months} | {qs} | {_pct(s.spread_mean)} | {s.spread_t:.2f} "
                f"| {s.ic_mean:+.3f} | {s.ic_t:.2f} | {s.top_turnover * 100:.0f}% |"
            )
        out += [
            "",
            f"| 구간 | 상위 분위 CAGR {lo}bp | {hi}bp | 동일 비중 {lo}bp | {hi}bp | 코스피200 ETF | 상위 낙폭 | 동일 비중 낙폭 | ETF 낙폭 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for s in (fr.full, fr.dev, fr.recent):
            out.append(
                f"| {s.name} | {_pct(s.top_cagr[lo], 1)} | {_pct(s.top_cagr[hi], 1)} "
                f"| {_pct(s.universe_cagr[lo], 1)} | {_pct(s.universe_cagr[hi], 1)} | {_pct(s.etf_cagr, 1)} "
                f"| {_pct(s.top_mdd, 1)} | {_pct(s.universe_mdd, 1)} | {_pct(s.etf_mdd, 1)} |"
            )
    out += [
        "",
        "## 읽는 법",
        "",
        "- 분위 월평균이 하위→상위로 고르게 오르면 팩터가 순위대로 작동한다는 뜻이다",
        "- IC 는 팩터 순위와 다음 달 수익 순위의 상관 (월평균). 0.02~0.05 면 보통 쓸 만하다고 본다",
        "- 상위 회전율은 매달 새로 사는 비중. 높을수록 비용이 크다 (거래세 0.20% 는 판 비중에만)",
        "",
    ]
    return "\n".join(out)


def save(
    out_dir: Path,
    r: Result,
    *,
    prefix: str = "factors",
    title: str = "F-1 가격 팩터 검증 (월별 5분위)",
    labels: dict[str, str] | None = None,
    reference: Sequence[str] = (),
) -> Path:
    d = out_dir / f"{prefix}-{datetime.now(KST).strftime('%Y%m%d-%H%M%S')}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "report.md").write_text(
        report_markdown(r, title=title, labels=labels, reference=reference), encoding="utf-8"
    )
    summary: dict[str, Any] = {
        "started": r.started,
        "params": r.params,
        "slips": list(r.slips),
        "universe_top": r.universe_top,
        "stocks": r.stocks,
        "criteria": {"nw_lags": NW_LAGS, "t_min": T_MIN},
        "reference": list(reference),
        "factors": [
            {
                "factor": fr.factor,
                "passed": fr.passed and fr.factor not in reference,
                "checks": fr.checks,
                "full": asdict(fr.full),
                "dev": asdict(fr.dev),
                "recent": asdict(fr.recent),
            }
            for fr in r.factors
        ],
    }
    (d / "result.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    keys = [f"{s:g}" for s in r.slips]
    with (d / "monthly.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        head = ["rebalance", "entry", "exit", "universe", *[f"universe_net_{k}" for k in keys], "etf"]
        for fac in r.names:
            head += [f"{fac}_q{j + 1}" for j in range(QUANTILES)]
            head += [f"{fac}_top_net_{k}" for k in keys] + [f"{fac}_ic"]
        w.writerow(head)
        for i, per in enumerate(r.periods):
            row: list[Any] = [per.rebalance, per.entry, per.exit, r.universe_sizes[i]]
            row += [f"{r.universe_net[k][i]:.6f}" for k in keys] + [f"{r.etf[i]:.6f}"]
            for fac in r.names:
                run = r.runs[fac]
                row += [f"{v:.6f}" for v in run.gross[i]]
                row += [f"{run.top_net[k][i]:.6f}" for k in keys] + [f"{run.ic[i]:.4f}"]
            w.writerow(row)
    return d
