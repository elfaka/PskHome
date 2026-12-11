"""F-2 수급 팩터 검증 (`trader swing flows`) — 정의·기준은 결과 전에 고정 (2026-12-11 사용자 승인 "계획대로 진행").

투자자 동향·공매도 일별 기록(`trader collect --kind flows` → data/flows)으로 월말 순위를 매기고 F-1 과 같은 방식
(`swing.factors.run_factors` — 월별 5분위, 다음 거래일 시가 매수, 거래대금 상위 300, 바뀐 비중만큼 비용)으로 본다.

팩터 (높을수록 좋다고 보는 방향, 판단일 D 종가까지 — 수급 기록은 D 장 마감 뒤 값이고 매수는 D+1 시가)
| 이름 | 정의 | 근거 |
|---|---|---|
| for_flow | 최근 20거래일 Σ(외국인 순매수 수량 × 종가) ÷ Σ(종가 × 거래량) | 외국인 매수 뒤 초과 수익 (Choe·Kho·Stulz 1999, Richards 2005) |
| inst_flow | 같은 정의, 기관 | 같은 계열 |
| ind_contra | −(같은 정의, 개인) | 개인 순매수 뒤 부진 (Barber·Odean) |
| hold_chg | 외국인 보유율 − 60거래일 전 보유율 | 보유 변화의 지속성 |
| short_ratio | −(최근 20거래일 Σ 공매도 금액 ÷ Σ(종가 × 거래량)) | **참고만** — 금지 기간(2020-03~2021-05, 2023-11~2025-03)이 길어 판정하지 않는다 |
창 안에 하루라도 기록이 없으면 그날 값은 없다(nan).

합격 기준 (F-1 과 같음, 셋 다): ① 상위−하위 분위 월 수익 차 NW(6) t ≥ 3 ② 상위 분위 20bp CAGR > 동일 비중
③ ②가 두 기간 모두 — 2019-07~2022-12, 2023-01~ 리밸런싱.
첫 리밸런싱은 2019-07 이후다: 기록이 2019-04-01 부터라 60거래일 창(hold_chg)이 채워지는 첫 달 말.

F-3 단순 결합 (`combo.py`): 저변동성(F-1 통과) + 위에서 통과한 팩터(참고 제외)의 순위 z 값 동일 비중 평균.
평가용이라 float 배열이다 (주문 금액 계산이 아니다).
"""

from __future__ import annotations

import csv
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import numpy.typing as npt
from numpy.lib.stride_tricks import sliding_window_view

from trader.swing.backtest import liquidity_top
from trader.swing.combo import TopRun, TopStats, combo_score, stats_table, top_n_run, top_stats
from trader.swing.costs import LabelParams
from trader.swing.daily import Daily, clean, read_daily
from trader.swing.factors import SPLIT as F1_SPLIT
from trader.swing.factors import (
    UNIVERSE_TOP,
    F,
    Period,
    Result,
    StockFactors,
    calendar,
    cross_section,
    factor_values,
    period_return,
    periods,
    run_factors,
)

FLOW_FACTORS: tuple[str, ...] = ("for_flow", "inst_flow", "ind_contra", "hold_chg", "short_ratio")
REFERENCE: tuple[str, ...] = ("short_ratio",)
FLOW_NAMES = {
    "for_flow": "외국인 순매수 강도 (20일)",
    "inst_flow": "기관 순매수 강도 (20일)",
    "ind_contra": "개인 역방향 (20일)",
    "hold_chg": "외국인 보유율 변화 (60일)",
    "short_ratio": "공매도 비중 (20일, 참고)",
}
WINDOW = 20
HOLD_WINDOW = 60
START = 20190701  # 첫 리밸런싱 이후 날짜 (위 설명)
SPLIT = 20230101

# 수급 CSV 열 → 쓰는 값
_INVESTOR_KEYS = {"for_net": "for", "inst_net": "inst", "ind_net": "ind", "hold_rate": "hold"}


def ever_top(daily_dir: Path, top: int, since: int) -> list[str]:
    """since(YYYYMMDD) 이후 월말 판단일에 60거래일 평균 거래대금 상위 top 에 한 번이라도 든 종목 (수급 수집 대상)."""
    series = []
    for p in sorted(daily_dir.glob("*.csv")):
        d = clean(read_daily(p, p.stem))
        if len(d) > 0:
            series.append(d)
    out = []
    for d, m in zip(series, liquidity_top(series, top), strict=True):
        months = d.date // 100
        month_end = np.concatenate([months[1:] != months[:-1], [True]])
        if np.any(m & month_end & (d.date >= since)):
            out.append(d.symbol)
    return sorted(out)


def _num(v: str) -> float:
    try:
        x = float(v)
    except ValueError:
        return math.nan
    return x if math.isfinite(x) else math.nan


def read_flows(flow_dir: Path, symbol: str) -> dict[str, dict[int, float]]:
    """{"for"·"inst"·"ind"·"hold"·"short": {yyyymmdd: 값}}. 파일이 없으면 빈 dict."""
    out: dict[str, dict[int, float]] = {k: {} for k in ("for", "inst", "ind", "hold", "short")}
    inv = flow_dir / "investors" / f"{symbol}.csv"
    if inv.exists():
        with inv.open(encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                day = int(row["date"].replace("-", ""))
                for col, key in _INVESTOR_KEYS.items():
                    out[key][day] = _num(row[col])
    sh = flow_dir / "short" / f"{symbol}.csv"
    if sh.exists():
        with sh.open(encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                out["short"][int(row["date"].replace("-", ""))] = _num(row["amount"])
    return out


def _align(days: np.ndarray, values: dict[int, float]) -> F:
    return np.array([values.get(int(x), math.nan) for x in days], dtype=np.float64)


def _rolling_sum(x: F, n: int) -> F:
    """i 번째 = x[i−n+1 … i] 합 (하나라도 nan 이면 nan)."""
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1 :] = sliding_window_view(x, n).sum(axis=1)
    return out


def flow_values(d: Daily, flows: dict[str, dict[int, float]]) -> dict[str, F]:
    """종목 하나의 날마다 수급 팩터 값 (i 번째 값은 i 번째 날 장 마감 뒤까지의 기록만)."""
    n = len(d)
    tv = _rolling_sum(d.close * d.volume, WINDOW)
    tv = np.where(tv > 0, tv, np.nan)

    def strength(key: str) -> F:
        return _rolling_sum(_align(d.date, flows.get(key, {})) * d.close, WINDOW) / tv

    hold = _align(d.date, flows.get("hold", {}))
    chg = np.full(n, np.nan)
    if n > HOLD_WINDOW:
        chg[HOLD_WINDOW:] = hold[HOLD_WINDOW:] - hold[:-HOLD_WINDOW]
    short = _rolling_sum(_align(d.date, flows.get("short", {})), WINDOW) / tv
    return {
        "for_flow": strength("for"),
        "inst_flow": strength("inst"),
        "ind_contra": -strength("ind"),
        "hold_chg": chg,
        "short_ratio": -short,
    }


def with_flows(series: Sequence[Daily], flow_dir: Path) -> list[StockFactors]:
    """가격 팩터(F-1) + 수급 팩터를 한 StockFactors 에. 수급 기록이 없는 종목은 수급 값이 모두 nan."""
    out = []
    for raw in series:
        d = clean(raw)
        if len(d) == 0:
            continue
        sf = factor_values(d)
        values = dict(sf.values)
        values.update(flow_values(d, read_flows(flow_dir, d.symbol)))
        out.append(StockFactors(sf.symbol, sf.date, sf.open, sf.close, sf.tv, values))
    return out


# ---------------------------------------------------------------- F-2 + F-3 실행


@dataclass(frozen=True)
class ComboResult:
    names: tuple[str, ...]  # 결합에 쓴 팩터 (저변동성 + F-2 통과)
    segments: list[TopStats]  # 전 기간 · 앞 · 뒤 (판정은 앞·뒤)
    reference: list[TopStats]  # 저변동성 상위 20 — 2003~ (이미 본 팩터, 판단 근거 아님)
    run: TopRun
    periods: list[Period]

    @property
    def passed(self) -> bool:
        return len(self.segments) == 3 and all(s.passed for s in self.segments[1:])


def _segments(ps: Sequence[Period], split: int) -> list[tuple[str, npt.NDArray[np.int64]]]:
    rebal = np.array([x.rebalance for x in ps])
    cut = f"{split // 10000}-{split // 100 % 100:02d}"
    return [
        ("전 기간", np.arange(len(ps), dtype=np.int64)),
        (f"앞 ({cut} 전)", np.flatnonzero(rebal < split).astype(np.int64)),
        (f"뒤 ({cut}~)", np.flatnonzero(rebal >= split).astype(np.int64)),
    ]


def top_portfolio(
    stocks: Sequence[StockFactors],
    ps: Sequence[Period],
    etf: StockFactors,
    names: tuple[str, ...],
    p: LabelParams,
    slips: tuple[float, ...],
    split: int,
    universe_top: int = UNIVERSE_TOP,
) -> tuple[TopRun, list[TopStats]]:
    crosses = [cross_section(stocks, per, universe_top, names) for per in ps]
    run = top_n_run(crosses, [combo_score(cs, names) for cs in crosses], p, slips)
    etf_rets = [period_return(etf, per.entry, per.exit) for per in ps]
    etf_rets = [r if math.isfinite(r) else 0.0 for r in etf_rets]
    return run, [top_stats(name, idx, ps, run, etf_rets) for name, idx in _segments(ps, split) if len(idx)]


def run_flows(
    series: Sequence[Daily],
    etf: Daily,
    flow_dir: Path,
    p: LabelParams,
    *,
    slips: tuple[float, float],
    universe_top: int = UNIVERSE_TOP,
    end_before: int | None = None,
    progress: Callable[[str], None] | None = None,
) -> tuple[Result, ComboResult]:
    say = progress or (lambda _m: None)
    stocks = with_flows(series, flow_dir)
    have = sum(1 for s in stocks if np.isfinite(s.values["for_flow"]).any())
    say(f"종목 {len(stocks)}개 중 수급 기록 {have}개")
    f2 = run_factors(
        series,
        etf,
        p,
        slips=slips,
        start=START,
        split=SPLIT,
        universe_top=universe_top,
        end_before=end_before,
        progress=progress,
        names=FLOW_FACTORS,
        stocks=stocks,
    )
    passed = tuple(fr.factor for fr in f2.factors if fr.passed and fr.factor not in REFERENCE)
    names = ("low_vol", *passed)
    say(f"F-3 결합: {', '.join(names)}")
    etf_f = factor_values(clean(etf))
    run, segs = top_portfolio(stocks, f2.periods, etf_f, names, p, slips, SPLIT, universe_top)
    ref_ps = periods(calendar(stocks, end_before), 20030101)
    _, ref = top_portfolio(stocks, ref_ps, etf_f, ("low_vol",), p, slips, F1_SPLIT, universe_top)
    return f2, ComboResult(names, segs, ref, run, list(f2.periods))


def combo_markdown(c: ComboResult) -> str:
    label = " + ".join(FLOW_NAMES.get(n, "저변동성 (60일)") for n in c.names)
    out = [
        "",
        "# F-3 단순 결합 — 상위 20종목 월 1회",
        "",
        f"- 결합: {label} (순위 z 값 동일 비중 평균, 가중치를 맞추지 않는다)",
        "- 실전 후보 기준(결과 전에 고정): 앞·뒤 두 기간 모두 20bp 비용 뒤 CAGR > 코스피200 ETF 이고 샤프 > ETF",
        "",
        *stats_table(c.segments),
        "",
        f"**판정: {'실전 후보 (그림자 기록 결정 필요)' if c.passed else '실전 후보 아님'}**",
        "",
        "참고 — 저변동성만, 2003~ (F-1 에서 이미 본 팩터라 판단 근거 아님):",
        "",
        *stats_table(c.reference),
        "",
    ]
    return "\n".join(out)
