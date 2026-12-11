"""F-4 LightGBM 월별 종목 순위 (`trader swing ml`) — 설계·기준은 결과 전에 고정 (2026-12-11 사용자 승인 "계획대로 진행").

맞힐 대상: 다음 달(다음 거래일 시가 → 다음 리밸런싱 다음 날 시가) 수익률의 그달 거래대금 상위 300 안 순위 (0~1).
시장 전체 등락은 빼고 순위만 본다. 특징도 그달 안 순위(0~1, 값 없음은 그대로)로 바꿔 넣는다.

| 모델 | 특징 | 기간 |
|---|---|---|
| A 가격 | 모멘텀 12-1 · 단기 반전 · 저변동성 60일 · 52주 신고가 근접 · 규모(60일 평균 거래대금 log) · 5일 수익률 · 최근 21일 최대 일간 수익률 | 2003-01~ 리밸런싱 |
| B 가격+수급 | A + 외국인·기관 순매수 강도 · 개인 역방향 · 외국인 보유율 변화 (F-2 정의) | 2019-07~ |

검증
- 앞→뒤: 해마다(1월) 다시 학습해 그해를 예측한다. 학습 = 보유가 끝난(exit ≤ 예측 첫 리밸런싱일) 달만 — 미래 정보 없음.
  A 는 2008 년부터, B 는 2021 년부터 예측. 2025-06 리밸런싱까지.
- **최종 확인 2025-07~ 리밸런싱은 한 번만 본다**: 그 전 달까지(보유가 끝난 달) 모두로 학습한 모델 하나로 예측.
- 하이퍼파라미터는 아래 고정값 (최종 확인 구간으로 고르지 않는다).

기준 (모델마다, 모두): 앞→뒤 월별 순위 상관(IC, 예측 vs 실제 수익) 평균 > 0 이고 NW(6) t ≥ 2 ·
최종 확인에서 상위 20종목 20bp 가 코스피200 ETF 보다 CAGR·샤프 모두 높다 (`combo.py`).
평가용이라 float 배열이다.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from trader.clock import KST
from trader.swing.combo import TopStats, stats_table, top_n_run, top_stats
from trader.swing.costs import LabelParams
from trader.swing.daily import Daily, clean
from trader.swing.factors import (
    UNIVERSE_TOP,
    Cross,
    F,
    Period,
    StockFactors,
    _spearman,
    calendar,
    cross_section,
    factor_values,
    nw_t,
    period_return,
    periods,
)
from trader.swing.flows import START as FLOW_START
from trader.swing.flows import flow_values, read_flows

PRICE_FEATURES: tuple[str, ...] = ("momentum", "reversal", "low_vol", "high52", "size", "ret5", "max21")
FLOW_FEATURES: tuple[str, ...] = ("for_flow", "inst_flow", "ind_contra", "hold_chg")
HOLDOUT = 20250701
PARAMS: dict[str, Any] = {
    "objective": "regression",
    "learning_rate": 0.03,
    "num_leaves": 15,
    "min_data_in_leaf": 300,
    "feature_fraction": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "lambda_l2": 1.0,
    "seed": 7,
    "deterministic": True,
    "force_row_wise": True,
    "num_threads": 4,
    "verbose": -1,
}
ROUNDS = 300
IC_T_MIN = 2.0


@dataclass(frozen=True)
class ModelSpec:
    key: str
    name: str
    features: tuple[str, ...]
    start: int  # 첫 리밸런싱 이후 날짜
    first_test: int  # 앞→뒤 첫 예측 연도 (YYYY)


MODELS = (
    ModelSpec("A", "A 가격", PRICE_FEATURES, 20030101, 2008),
    ModelSpec("B", "B 가격+수급", PRICE_FEATURES + FLOW_FEATURES, FLOW_START, 2021),
)


def extra_price(d: Daily) -> dict[str, F]:
    """규모·5일 수익률·최근 21일 최대 일간 수익률 (i 번째 값은 i 번째 날 종가까지)."""
    n = len(d)
    c = d.close
    tv = np.full(n, np.nan)
    if n >= 60:
        tv[59:] = sliding_window_view(c * d.volume, 60).mean(axis=1)
    size = np.log(np.where(tv > 0, tv, np.nan))
    ret5 = np.full(n, np.nan)
    if n > 5:
        ret5[5:] = c[5:] / c[:-5] - 1
    max21 = np.full(n, np.nan)
    if n > 21:
        r = c[1:] / c[:-1] - 1
        max21[21:] = sliding_window_view(r, 21).max(axis=1)
    return {"size": size, "ret5": ret5, "max21": max21}


def ml_stocks(series: Sequence[Daily], flow_dir: Path) -> list[StockFactors]:
    out = []
    for raw in series:
        d = clean(raw)
        if len(d) == 0:
            continue
        sf = factor_values(d)
        values = dict(sf.values)
        values.update(extra_price(d))
        values.update(flow_values(d, read_flows(flow_dir, d.symbol)))
        out.append(StockFactors(sf.symbol, sf.date, sf.open, sf.close, sf.tv, values))
    return out


def pct_rank(v: F) -> F:
    """그달 안 순위 0~1 (nan 은 nan, 같은 값은 먼저 나온 쪽이 낮다)."""
    out = np.full(len(v), np.nan)
    ok = np.flatnonzero(np.isfinite(v))
    if len(ok) == 1:
        out[ok] = 0.5
    elif len(ok) > 1:
        order = ok[np.argsort(v[ok], kind="stable")]
        out[order] = np.arange(len(order)) / (len(order) - 1)
    return out


def matrix(cs: Cross, features: Sequence[str]) -> F:
    return (
        np.column_stack([pct_rank(cs.values[f]) for f in features]) if len(cs.symbols) else np.empty((0, 0))
    )


def _fit(crosses: Sequence[Cross], idx: Sequence[int], features: Sequence[str]) -> lgb.Booster:
    xs = [matrix(crosses[k], features) for k in idx if len(crosses[k].symbols)]
    ys = [pct_rank(crosses[k].ret) for k in idx if len(crosses[k].symbols)]
    x, y = np.vstack(xs), np.concatenate(ys)
    ds = lgb.Dataset(x, label=y, feature_name=list(features), free_raw_data=True)
    return lgb.train(PARAMS, ds, num_boost_round=ROUNDS)


def train_months(ps: Sequence[Period], first_test: int, start: int) -> list[int]:
    """first_test 리밸런싱을 예측할 때 쓸 수 있는 달 — start 이후이고 보유가 그 전에 끝난 달."""
    day = ps[first_test].rebalance
    return [k for k, p in enumerate(ps) if p.rebalance >= start and p.exit <= day]


@dataclass(frozen=True)
class ModelResult:
    spec: ModelSpec
    wf_months: int
    ic_mean: float
    ic_t: float
    ic_by_year: dict[str, float]
    wf_top: TopStats
    holdout: TopStats
    importance: dict[str, float]

    @property
    def checks(self) -> dict[str, bool]:
        return {
            "ic": bool(self.ic_mean > 0 and self.ic_t >= IC_T_MIN),
            "holdout": self.holdout.passed,
        }

    @property
    def passed(self) -> bool:
        return all(self.checks.values())


def run_model(
    spec: ModelSpec,
    stocks: Sequence[StockFactors],
    ps_all: Sequence[Period],
    etf: StockFactors,
    p: LabelParams,
    slips: tuple[float, ...],
    *,
    holdout: int = HOLDOUT,
    universe_top: int = UNIVERSE_TOP,
    progress: Callable[[str], None] | None = None,
) -> ModelResult:
    say = progress or (lambda _m: None)
    ps = [x for x in ps_all if x.rebalance >= spec.start]
    crosses = [cross_section(stocks, per, universe_top, spec.features) for per in ps]
    rebal = np.array([x.rebalance for x in ps])
    preds: list[F] = [np.full(len(cs.symbols), np.nan) for cs in crosses]
    years = sorted({int(r) // 10000 for r in rebal if spec.first_test * 10000 <= r < holdout})
    for y in years:
        block = [k for k, r in enumerate(rebal) if y * 10000 <= r < min((y + 1) * 10000, holdout)]
        train = train_months(ps, block[0], spec.start)
        model = _fit(crosses, train, spec.features)
        for k in block:
            if len(crosses[k].symbols):
                preds[k] = np.asarray(model.predict(matrix(crosses[k], spec.features)), dtype=np.float64)
        say(f"  {spec.key} {y}: 학습 {len(train)}개월 → 예측 {len(block)}개월")
    hold = [k for k, r in enumerate(rebal) if r >= holdout]
    if not hold:
        raise ValueError("최종 확인 구간에 리밸런싱이 없다")
    final_train = train_months(ps, hold[0], spec.start)
    final = _fit(crosses, final_train, spec.features)
    for k in hold:
        if len(crosses[k].symbols):
            preds[k] = np.asarray(final.predict(matrix(crosses[k], spec.features)), dtype=np.float64)
    say(f"  {spec.key} 최종 확인: 학습 {len(final_train)}개월 → 예측 {len(hold)}개월")

    wf = np.array([k for k, r in enumerate(rebal) if spec.first_test * 10000 <= r < holdout], dtype=np.int64)
    ics = np.array([_spearman(preds[k], crosses[k].ret) for k in wf])
    by_year: dict[str, list[float]] = {}
    for k, ic in zip(wf.tolist(), ics.tolist(), strict=True):
        by_year.setdefault(str(int(rebal[k]) // 10000), []).append(ic)
    etf_rets = [period_return(etf, per.entry, per.exit) for per in ps]
    etf_rets = [r if math.isfinite(r) else 0.0 for r in etf_rets]
    wf_crosses = [crosses[k] for k in wf]
    wf_run = top_n_run(wf_crosses, [preds[k] for k in wf], p, slips)
    wf_ps = [ps[k] for k in wf]
    h_idx = np.array(hold, dtype=np.int64)
    h_run = top_n_run([crosses[k] for k in hold], [preds[k] for k in hold], p, slips)
    h_ps = [ps[k] for k in hold]
    gain = final.feature_importance(importance_type="gain")
    total = float(np.sum(gain)) or 1.0
    return ModelResult(
        spec=spec,
        wf_months=len(wf),
        ic_mean=float(np.nanmean(ics)),
        ic_t=nw_t(ics),
        ic_by_year={y: float(np.nanmean(v)) for y, v in by_year.items()},
        wf_top=top_stats(
            "앞→뒤", np.arange(len(wf), dtype=np.int64), wf_ps, wf_run, [etf_rets[k] for k in wf]
        ),
        holdout=top_stats(
            "최종 확인", np.arange(len(hold), dtype=np.int64), h_ps, h_run, [etf_rets[k] for k in h_idx]
        ),
        importance={f: float(g) / total for f, g in zip(spec.features, gain, strict=True)},
    )


def run_ml(
    series: Sequence[Daily],
    etf: Daily,
    flow_dir: Path,
    p: LabelParams,
    *,
    slips: tuple[float, float],
    universe_top: int = UNIVERSE_TOP,
    end_before: int | None = None,
    progress: Callable[[str], None] | None = None,
) -> list[ModelResult]:
    say = progress or (lambda _m: None)
    stocks = ml_stocks(series, flow_dir)
    say(f"종목 {len(stocks)}개 특징 계산 완료")
    ps_all = periods(calendar(stocks, end_before), 20030101)
    etf_f = factor_values(clean(etf))
    return [
        run_model(spec, stocks, ps_all, etf_f, p, slips, universe_top=universe_top, progress=progress)
        for spec in MODELS
    ]


FEATURE_NAMES = {
    "momentum": "모멘텀 12-1",
    "reversal": "단기 반전",
    "low_vol": "저변동성 60일",
    "high52": "52주 신고가 근접",
    "size": "규모 (거래대금)",
    "ret5": "5일 수익률",
    "max21": "21일 최대 일간 수익률",
    "for_flow": "외국인 순매수 강도",
    "inst_flow": "기관 순매수 강도",
    "ind_contra": "개인 역방향",
    "hold_chg": "외국인 보유율 변화",
}


def report_markdown(results: Sequence[ModelResult], p: LabelParams, slips: tuple[float, float]) -> str:
    out = [
        "# F-4 LightGBM 월별 종목 순위",
        "",
        "- 맞힐 대상: 다음 달 수익률의 그달 거래대금 상위 300 안 순위. 특징도 그달 안 순위로 넣는다",
        f"- 앞→뒤: 해마다 다시 학습(보유가 끝난 달만), 최종 확인 {HOLDOUT // 10000}-{HOLDOUT // 100 % 100:02d}~ 은 한 번만",
        f"- 비용: 수수료 매수 {p.commission_buy} · 매도 {p.commission_sell}, 거래세 {p.sell_tax}, 슬리피지 {slips[0]:g}/{slips[1]:g}bp",
        f"- 기준(결과 전에 고정): 앞→뒤 IC 평균 > 0 · NW t ≥ {IC_T_MIN:g} · 최종 확인 상위 20종목 {slips[1]:g}bp CAGR·샤프 > ETF",
        f"- 하이퍼파라미터 고정: {ROUNDS}라운드, 학습률 {PARAMS['learning_rate']}, 잎 {PARAMS['num_leaves']}, 잎 최소 {PARAMS['min_data_in_leaf']}행",
        "- 한계: 상장폐지 종목이 없다 (생존 편향)",
        "",
        "## 판정",
        "",
        "| 모델 | 앞→뒤 개월 | IC 평균 | IC t | 최종 확인 ETF 기준 | 판정 |",
        "|---|---:|---:|---:|---|---|",
    ]
    for r in results:
        c = r.checks
        out.append(
            f"| {r.spec.name} | {r.wf_months} | {r.ic_mean:+.4f} | {r.ic_t:.2f} {'✓' if c['ic'] else '✗'} "
            f"| {'✓' if c['holdout'] else '✗'} | **{'실전 후보 (그림자 기록 결정 필요)' if r.passed else '실전 후보 아님'}** |"
        )
    for r in results:
        out += [
            "",
            f"## {r.spec.name}",
            "",
            "특징: " + " · ".join(FEATURE_NAMES[f] for f in r.spec.features),
            "",
        ]
        out += ["연도별 IC: " + " · ".join(f"{y} {v:+.3f}" for y, v in r.ic_by_year.items()), ""]
        out += stats_table([r.wf_top, r.holdout])
        imp = sorted(r.importance.items(), key=lambda kv: -kv[1])
        out += [
            "",
            "최종 모델 특징 중요도(gain): "
            + " · ".join(f"{FEATURE_NAMES[f]} {v * 100:.0f}%" for f, v in imp),
        ]
    out.append("")
    return "\n".join(out)


def save(out_dir: Path, results: Sequence[ModelResult], p: LabelParams, slips: tuple[float, float]) -> Path:
    d = out_dir / f"ml-{datetime.now(KST).strftime('%Y%m%d-%H%M%S')}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "report.md").write_text(report_markdown(results, p, slips), encoding="utf-8")
    summary = {
        "params": p.as_dict(),
        "slips": list(slips),
        "lgb": PARAMS,
        "rounds": ROUNDS,
        "holdout": HOLDOUT,
        "models": [{**asdict(r), "checks": r.checks, "passed": r.passed} for r in results],
    }
    (d / "result.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    return d
