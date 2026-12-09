"""학습·검증 (`trader ml train`) — 배수 조합 비교, 앞→뒤로 미는 검증(walk-forward), 마지막 최종 확인 구간.

기간 나누기 (날짜 순서, 미래 정보가 섞이지 않게):
    [ 개발 구간 ........................................ ][ 최종 확인 구간 (마지막 holdout_frac) ]
                       [ wf 1 ][ wf 2 ][ wf 3 ][ wf 4 ]
- walk-forward: 개발 구간 뒤쪽 `wf_frac` 을 `folds` 개로 나누고, 구간마다 그 앞 날짜로만 학습해 시험한다 (시험 직전 1일은 뺀다)
- 학습 날짜의 뒤쪽 15% 는 조기 종료와 "상위 N%" 기준 점수를 정하는 데만 쓴다
- 배수 조합·상위 N% 는 walk-forward 성과로만 고른다. **최종 확인 구간은 고른 설정 하나로 마지막에 한 번만** 본다
- 고르는 기준: 거래가 충분하고(`min_trades`), **슬리피지를 `stress_bps`(20bp)로 올려도 평균 순수익이 0보다 큰** 것 중
  기본 슬리피지에서 거래당 평균 순수익이 가장 높은 것. 없으면 "실전 후보 없음"

모델: LightGBM 다중 분류 (손절 도달 / 목표 도달 / 시간 만료). 점수 = 기대 순수익 (`ScoreRule`):
    Σ P(결과) × 그 결과의 수익 — 목표 +목표 배수×ATR, 손절 −손절 배수×ATR, 시간 만료는 학습 행의 평균 — 에서 비용을 뺀 값.
    (예전 점수 P(목표) − P(손절) 은 둘 다 0 에 가까운 장 막판 매수를 가장 높게 쳐서 버렸다. 2026-11-30 첫 학습)
평가: 거래 수·목표/손절/만료 비율·순수익 > 0 비율·거래당 평균 순수익·손익비(PF)·누적·최대 낙폭 — 슬리피지 두 가지로.
거래가 겹치는 것은 따지지 않은 근사다 (같은 종목에 이미 보유 중이면 엔진은 더 사지 않는다).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
import numpy.typing as npt

from trader.ml.dataset import Combo, Dataset
from trader.ml.features import FEATURES
from trader.ml.labels import CLASS_NAMES, STOP, TAKE, TIMEOUT, LabelParams

PARAMS: dict[str, Any] = {
    "objective": "multiclass",
    "num_class": 3,
    "learning_rate": 0.05,
    "num_leaves": 31,
    "min_data_in_leaf": 200,
    "feature_fraction": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "lambda_l2": 1.0,
    "verbose": -1,
    "seed": 7,
    "deterministic": True,
    "force_row_wise": True,
}
MAX_ROUNDS = 1000
EARLY_STOP = 50
TOP_SHARES = (0.20, 0.10, 0.05)
RULE_THRESHOLD = 24  # 규칙 가격 점수 (30점 만점) 기준선
MIN_ROWS = 2000
ML_POSITIVE = "ML 기대 순수익 > 0"
GROSS = "비용 전"

Idx = npt.NDArray[np.intp]
Mask = npt.NDArray[np.bool_]
Stats = dict[str, float | int | None]


def auc(y: npt.NDArray[Any], p: npt.NDArray[Any]) -> float | None:
    """순위 기반 AUC (같은 값은 평균 순위). y 는 0/1."""
    pos = int((y == 1).sum())
    neg = len(y) - pos
    if pos == 0 or neg == 0:
        return None
    order = np.argsort(p, kind="mergesort")
    ranks = np.empty(len(p), dtype=np.float64)
    sp = p[order]
    i = 0
    while i < len(sp):
        j = i
        while j + 1 < len(sp) and sp[j + 1] == sp[i]:
            j += 1
        ranks[order[i : j + 1]] = (i + j) / 2 + 1
        i = j + 1
    return float((ranks[y == 1].sum() - pos * (pos + 1) / 2) / (pos * neg))


def trade_stats(ret: npt.NDArray[Any], ts: npt.NDArray[Any], cls: npt.NDArray[Any]) -> Stats:
    n = len(ret)
    if n == 0:
        return {
            "n": 0,
            "take": None,
            "stop": None,
            "timeout": None,
            "win": None,
            "avg": None,
            "pf": None,
            "total": 0.0,
            "mdd": 0.0,
        }
    r = ret[np.argsort(ts, kind="mergesort")].astype(np.float64)
    gains, losses = r[r > 0].sum(), -r[r < 0].sum()
    eq = np.cumsum(r)
    peak = np.maximum.accumulate(np.concatenate([[0.0], eq]))[1:]
    return {
        "n": n,
        "take": float((cls == TAKE).mean()),
        "stop": float((cls == STOP).mean()),
        "timeout": float((cls == TIMEOUT).mean()),
        "win": float((r > 0).mean()),
        "avg": float(r.mean()),
        "pf": float(gains / losses) if losses > 0 else None,
        "total": float(r.sum()),
        "mdd": float((peak - eq).max()),
    }


# ── 기간 나누기 ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Split:
    dev_days: npt.NDArray[np.int32]
    holdout_days: npt.NDArray[np.int32]
    chunks: list[npt.NDArray[np.int32]]


def split_days(
    days: npt.NDArray[np.int32], *, holdout_frac: float = 0.15, folds: int = 4, wf_frac: float = 0.5
) -> Split:
    days = np.unique(days)
    n_hold = max(1, int(len(days) * holdout_frac))
    dev, hold = days[:-n_hold], days[-n_hold:]
    n_wf = max(folds, int(len(dev) * wf_frac))
    chunks = [c for c in np.array_split(dev[len(dev) - n_wf :], folds) if len(c)]
    return Split(dev, hold, chunks)


def _train_valid_days(
    days_before: npt.NDArray[np.int32], embargo_days: int = 1
) -> tuple[npt.NDArray[np.int32], npt.NDArray[np.int32]]:
    usable = days_before[: max(1, len(days_before) - embargo_days)]
    n_valid = max(1, int(len(usable) * 0.15))
    return usable[:-n_valid], usable[-n_valid:]


# ── 모델 ─────────────────────────────────────────────────────────────────────


def _fit(ds: Dataset, k: int, fit: Idx, valid: Idx) -> Any:
    dtrain = lgb.Dataset(ds.X[fit], label=ds.cls[fit, k], feature_name=list(FEATURES), free_raw_data=False)
    dvalid = lgb.Dataset(ds.X[valid], label=ds.cls[valid, k], reference=dtrain)
    return lgb.train(
        PARAMS,
        dtrain,
        num_boost_round=MAX_ROUNDS,
        valid_sets=[dvalid],
        callbacks=[lgb.early_stopping(EARLY_STOP, verbose=False)],
    )


@dataclass(frozen=True)
class ScoreRule:
    """기대 순수익 점수의 재료. 운영(ML-3)도 meta.json 의 이 값으로 같은 점수를 낸다."""

    stop_mult: float
    take_mult: float
    atr_feature: str  # 손절·목표 폭을 정한 ATR 의 특징 이름 (종가 대비 비율)
    timeout_gross: float  # 시간 만료로 끝난 학습 행의 비용 전 평균 수익률

    def as_dict(self) -> dict[str, Any]:
        return {
            "formula": "net(P_take*take_mult*atr - P_stop*stop_mult*atr + P_timeout*timeout_gross)",
            "stop_mult": self.stop_mult,
            "take_mult": self.take_mult,
            "atr_feature": self.atr_feature,
            "timeout_gross": self.timeout_gross,
        }


def atr_feature(p: LabelParams) -> str:
    return "atr_pct" if p.atr_minutes == 1 else "atr15_pct"


def score_rule(ds: Dataset, k: int, rows: Idx, p: LabelParams) -> ScoreRule:
    """학습 행에서 시간 만료 평균 수익을 잰다 (시험 행은 보지 않는다)."""
    to = rows[ds.cls[rows, k] == TIMEOUT]
    gross = float((ds.exit[to, k] / ds.ref[to] - 1).mean()) if len(to) else 0.0
    sm, tm = ds.combos[k]
    return ScoreRule(float(sm), float(tm), atr_feature(p), gross)


def net_of_costs(
    gross: npt.NDArray[np.float64], p: LabelParams, slippage_bps: float
) -> npt.NDArray[np.float64]:
    """비용 전 수익률 → 비용 차감 수익률 (`net_return_array` 와 같은 식)."""
    slip = slippage_bps / 10000
    keep = (
        (1 - slip)
        * (1 - float(p.commission_sell) - float(p.sell_tax))
        / ((1 + slip) * (1 + float(p.commission_buy)))
    )
    return (1 + gross) * keep - 1


def predict(booster: Any, X: npt.NDArray[Any], iteration: int | None = None) -> npt.NDArray[np.float64]:
    """[n, 3] 확률 (손절·목표·만료 순)."""
    if len(X) == 0:
        return np.zeros((0, 3))
    return booster.predict(X, num_iteration=iteration)  # type: ignore[no-any-return]


def expected_return(
    prob: npt.NDArray[np.float64], X: npt.NDArray[Any], rule: ScoreRule, p: LabelParams
) -> npt.NDArray[np.float64]:
    """거래당 기대 순수익 (기본 슬리피지). ATR 이 없으면 −1 (사지 않음).

    손절은 갭으로 더 밀릴 수 있고 목표는 호가 단위로 내린다 — 실제보다 조금 낙관적인 근사다. 순위를 매기는 데 쓴다.
    """
    if len(X) == 0:
        return np.zeros(0)
    atr = X[:, FEATURES.index(rule.atr_feature)].astype(np.float64)
    gross = (
        prob[:, TAKE] * rule.take_mult * atr
        - prob[:, STOP] * rule.stop_mult * atr
        + prob[:, TIMEOUT] * rule.timeout_gross
    )
    out = net_of_costs(gross, p, float(p.slippage_bps))
    return np.where(np.isfinite(out), out, -1.0)


def model_score(
    booster: Any, X: npt.NDArray[Any], rule: ScoreRule, p: LabelParams, iteration: int | None = None
) -> npt.NDArray[np.float64]:
    """기대 순수익 점수."""
    return expected_return(predict(booster, X, iteration), X, rule, p)


def _rows(ds: Dataset, k: int, days: npt.NDArray[np.int32], *, sampled_only: bool) -> Idx:
    m = np.isin(ds.day, days) & (ds.cls[:, k] >= 0)
    if sampled_only:
        m &= ds.sampled == 1
    return np.flatnonzero(m)


@dataclass
class Window:
    """한 번의 학습·시험: 시험 행, 점수, 기준 점수."""

    test: Idx
    score: npt.NDArray[np.float64]  # 기대 순수익
    p_take: npt.NDArray[np.float64]
    thresholds: dict[str, float]
    best_iter: int
    auc: float | None  # P(목표) 로 목표 도달을 맞히는 AUC
    rule: ScoreRule


def _window(
    ds: Dataset,
    k: int,
    before: npt.NDArray[np.int32],
    test_days: npt.NDArray[np.int32],
    p: LabelParams,
) -> tuple[Window, Any]:
    fit_days, valid_days = _train_valid_days(before)
    fit, valid = _rows(ds, k, fit_days, sampled_only=True), _rows(ds, k, valid_days, sampled_only=True)
    if len(fit) == 0 or len(valid) == 0:
        raise ValueError("학습·검증할 표본이 없다")
    booster = _fit(ds, k, fit, valid)
    it = int(booster.best_iteration) or None
    rule = score_rule(ds, k, fit, p)
    sv = model_score(booster, ds.X[valid], rule, p, it)
    thresholds = {f"상위 {int(s * 100)}%": float(np.quantile(sv, 1 - s)) for s in TOP_SHARES}
    test = _rows(ds, k, test_days, sampled_only=False)
    prob = predict(booster, ds.X[test], it)
    score = expected_return(prob, ds.X[test], rule, p)
    ts_sampled = ds.sampled[test] == 1
    a = auc((ds.cls[test, k][ts_sampled] == TAKE).astype(np.int8), prob[ts_sampled, TAKE])
    return Window(test, score, prob[:, TAKE], thresholds, int(booster.best_iteration), a, rule), booster


def _conditions(ds: Dataset, w: Window) -> dict[str, Mask]:
    t = w.test
    sampled = ds.sampled[t] == 1
    ma = ds.ma[t] == 1
    out: dict[str, Mask] = {
        "전부 (조건 없음)": sampled,
        f"규칙 가격 점수 ≥ {RULE_THRESHOLD}": sampled & (np.nan_to_num(ds.rule[t], nan=-1) >= RULE_THRESHOLD),
        "이동평균 골든크로스 (지금 주문 전략)": ma,
    }
    for name, th in w.thresholds.items():
        out[f"ML {name}"] = sampled & (w.score >= th)
    out[ML_POSITIVE] = sampled & (w.score > 0)
    th20 = w.thresholds.get("상위 20%")
    if th20 is not None:
        out["골든크로스 + ML 상위 20%"] = ma & (w.score >= th20)
    return out


def evaluate(
    ds: Dataset, k: int, windows: list[Window], p: LabelParams, slips: tuple[float, ...]
) -> dict[str, dict[str, Stats]]:
    """창들을 이어 붙인 조건별 성과 — {조건: {"10bp": stats, "20bp": stats, "비용 전": stats}}."""
    masks: dict[str, list[Mask]] = {}
    for w in windows:
        for name, m in _conditions(ds, w).items():
            masks.setdefault(name, []).append(m)
    rows = np.concatenate([w.test for w in windows]) if windows else np.zeros(0, dtype=np.intp)
    gross = ds.exit[:, k] / ds.ref - 1
    out: dict[str, dict[str, Stats]] = {}
    for name, ms in masks.items():
        m = np.concatenate(ms)
        sel = rows[m]
        out[name] = {
            f"{s:g}bp": trade_stats(ds.returns(k, p, s)[sel], ds.ts[sel], ds.cls[sel, k]) for s in slips
        }
        out[name][GROSS] = trade_stats(gross[sel], ds.ts[sel], ds.cls[sel, k])
    return out


# ── 배수 조합 비교 + 최종 확인 ───────────────────────────────────────────────


@dataclass
class ComboResult:
    combo: Combo
    label_share: dict[str, float]  # 개발 구간 표본의 목표/손절/만료 비율
    folds: list[dict[str, Any]]
    wf: dict[str, dict[str, Stats]]
    auc: float | None


@dataclass
class GridResult:
    p: LabelParams
    slips: tuple[float, float]
    split: Split
    combos: list[ComboResult]
    chosen: tuple[Combo, str] | None  # (배수 조합, "ML 상위 N%")
    reason: str
    holdout_combo: Combo | None = None
    holdout_pick: str | None = None
    holdout: dict[str, dict[str, Stats]] = field(default_factory=dict)
    holdout_auc: float | None = None
    importance: list[tuple[str, float]] = field(default_factory=list)
    booster: Any = None
    rounds: int = 0
    score_rule: ScoreRule | None = None


def _pick(
    combos: list[ComboResult], slips: tuple[float, float], min_trades: int
) -> tuple[tuple[Combo, str] | None, str, tuple[Combo, str]]:
    base, stress = (f"{s:g}bp" for s in slips)
    best: tuple[float, Combo, str] | None = None
    fallback: tuple[float, Combo, str] | None = None
    for c in combos:
        for name, s in c.wf.items():
            if not name.startswith("ML "):
                continue
            n, avg, avg_s = s[base]["n"], s[base]["avg"], s[stress]["avg"]
            if not n or avg is None:
                continue
            if fallback is None or avg > fallback[0]:
                fallback = (avg, c.combo, name)
            if n >= min_trades and avg_s is not None and avg_s > 0 and (best is None or avg > best[0]):
                best = (avg, c.combo, name)
    if fallback is None:
        raise ValueError("평가할 ML 조건이 없다")
    if best is None:
        return (
            None,
            f"슬리피지 {slips[1]:g}bp 에서도 평균 순수익이 남고 거래가 {min_trades}건 이상인 설정이 없다",
            (fallback[1], fallback[2]),
        )
    return (
        (best[1], best[2]),
        f"슬리피지 {slips[1]:g}bp 에서도 남는 설정 중 {slips[0]:g}bp 평균 순수익이 가장 높다",
        (best[1], best[2]),
    )


def run_grid(
    ds: Dataset,
    p: LabelParams,
    *,
    slips: tuple[float, float] = (10.0, 20.0),
    holdout_frac: float = 0.15,
    folds: int = 4,
    wf_frac: float = 0.5,
    min_trades: int = 200,
    progress: Callable[[str], None] = lambda _: None,
) -> GridResult:
    days = np.unique(ds.day)
    if len(ds) < MIN_ROWS or len(days) < 30:
        raise ValueError(f"데이터가 너무 적다: 표본 {len(ds)}개, {len(days)}일 (최소 {MIN_ROWS}개·30일)")
    split = split_days(ds.day, holdout_frac=holdout_frac, folds=folds, wf_frac=wf_frac)
    progress(
        f"개발 {split.dev_days[0]}~{split.dev_days[-1]} ({len(split.dev_days)}일) · "
        f"최종 확인 {split.holdout_days[0]}~{split.holdout_days[-1]} ({len(split.holdout_days)}일)"
    )
    results: list[ComboResult] = []
    for k, combo in enumerate(ds.combos):
        dev_rows = _rows(ds, k, split.dev_days, sampled_only=True)
        share = {CLASS_NAMES[c]: float((ds.cls[dev_rows, k] == c).mean()) for c in (TAKE, STOP, TIMEOUT)}
        windows: list[Window] = []
        fold_info: list[dict[str, Any]] = []
        for chunk in split.chunks:
            w, _ = _window(ds, k, split.dev_days[split.dev_days < chunk[0]], chunk, p)
            windows.append(w)
            fold_info.append(
                {"from": int(chunk[0]), "to": int(chunk[-1]), "best_iter": w.best_iter, "auc": w.auc}
            )
        wf = evaluate(ds, k, windows, p, slips)
        sampled = np.concatenate([w.test[ds.sampled[w.test] == 1] for w in windows])
        p_take = np.concatenate([w.p_take[ds.sampled[w.test] == 1] for w in windows])
        a = auc((ds.cls[sampled, k] == TAKE).astype(np.int8), p_take)
        results.append(ComboResult(combo, share, fold_info, wf, a))
        progress(f"손절 {combo[0]} · 목표 {combo[1]} ATR: walk-forward AUC {a if a is None else round(a, 3)}")

    chosen, reason, show = _pick(results, slips, min_trades)
    k = ds.combo_index(show[0])
    w, booster = _window(ds, k, split.dev_days, split.holdout_days, p)
    holdout = evaluate(ds, k, [w], p, slips)
    gains = np.array(
        booster.feature_importance(importance_type="gain", iteration=booster.best_iteration), dtype=np.float64
    )
    imp = sorted(zip(FEATURES, (gains / max(gains.sum(), 1e-12)).tolist(), strict=True), key=lambda t: -t[1])
    return GridResult(
        p=p,
        slips=slips,
        split=split,
        combos=results,
        chosen=chosen,
        reason=reason,
        holdout_combo=show[0],
        holdout_pick=show[1],
        holdout=holdout,
        holdout_auc=w.auc,
        importance=imp,
        booster=booster,
        rounds=int(booster.best_iteration),
        score_rule=w.rule,
    )


# ── 보고서·저장 ──────────────────────────────────────────────────────────────


def _pct(v: float | int | None, digits: int = 2) -> str:
    return "—" if v is None else f"{v * 100:+.{digits}f}%"


def _share(v: float | int | None) -> str:
    return "—" if v is None else f"{v * 100:.0f}%"


def _num(v: float | int | None, digits: int = 2) -> str:
    return "—" if v is None else f"{v:.{digits}f}"


def _combo(c: Combo) -> str:
    return f"손절 {c[0]} · 목표 {c[1]}"


def report_markdown(version: str, ds: Dataset, g: GridResult, meta: dict[str, Any]) -> str:
    p = g.p
    base, stress = (f"{s:g}bp" for s in g.slips)
    sp = g.split
    lines = [
        f"# 가격 점수 모델 {version}",
        "",
        f"- 데이터: {meta['data']['from']} ~ {meta['data']['to']} · {len(ds.symbols)}종목 · 표본 {meta['data']['rows']}개",
        f"- 라벨: 다음 봉 시가에 매수 → 목표 도달 / 손절 도달 / 시간 만료({p.eod_exit:%H:%M} 장마감 청산). "
        f"한 봉에서 둘 다 닿으면 손절. ATR = {p.atr_minutes}분봉 14개",
        f"- 매수 시간: {p.entry_start:%H:%M} ~ {p.entry_cutoff:%H:%M} (장 초반 제외)",
        f"- 비용: 매수 수수료 {p.commission_buy} · 매도 수수료 {p.commission_sell} · 거래세 {p.sell_tax} · "
        f"슬리피지 {base} (민감도 {stress})",
        "- 점수: 기대 순수익 = P(목표)×목표 폭 − P(손절)×손절 폭 + P(만료)×만료 평균, 비용 차감 (ATR 비율로 폭을 잡는 근사). "
        f"'ML 상위 N%' 는 학습 끝부분 점수 기준, '{ML_POSITIVE}' 는 절대 기준",
        f"- 기간: 개발 {sp.dev_days[0]}~{sp.dev_days[-1]} ({len(sp.dev_days)}일) · walk-forward {len(sp.chunks)}구간 "
        f"{sp.chunks[0][0]}~{sp.chunks[-1][-1]} · **최종 확인 {sp.holdout_days[0]}~{sp.holdout_days[-1]} ({len(sp.holdout_days)}일, 마지막에 한 번만)**",
        "",
        "## 결론",
        "",
    ]
    if g.chosen is None:
        lines.append(
            f"**실전 후보 없음** — {g.reason}. 아래 최종 확인은 참고로 {base} 평균이 가장 높았던 설정이다."
        )
    else:
        lines.append(f"**고른 설정: {_combo(g.chosen[0])} ATR, {g.chosen[1]}** — {g.reason}.")
    lines += [
        "",
        "## 배수 조합 비교 (walk-forward 시험 구간, 거래당 평균 순수익)",
        "",
        f"| 손절·목표 ATR | 목표/손절/만료 | AUC | 전부 {GROSS} | 전부 {base} | 규칙 ≥ {RULE_THRESHOLD} {base} | 골든크로스 {base} | "
        f"ML 상위 10% 거래 수 | ML 상위 10% {base} | ML 상위 10% {stress} | ML 상위 5% {base} | ML 상위 5% {stress} | "
        f"ML > 0 거래 수 | ML > 0 {base} | ML > 0 {stress} |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for c in g.combos:
        w = c.wf
        sh = c.label_share
        lines.append(
            f"| {_combo(c.combo)} | {_share(sh['목표 도달'])}/{_share(sh['손절 도달'])}/{_share(sh['시간 만료'])} | {_num(c.auc, 3)} | "
            f"{_pct(w['전부 (조건 없음)'][GROSS]['avg'], 3)} | "
            f"{_pct(w['전부 (조건 없음)'][base]['avg'], 3)} | {_pct(w[f'규칙 가격 점수 ≥ {RULE_THRESHOLD}'][base]['avg'], 3)} | "
            f"{_pct(w['이동평균 골든크로스 (지금 주문 전략)'][base]['avg'], 3)} | {w['ML 상위 10%'][base]['n']} | "
            f"{_pct(w['ML 상위 10%'][base]['avg'], 3)} | {_pct(w['ML 상위 10%'][stress]['avg'], 3)} | "
            f"{_pct(w['ML 상위 5%'][base]['avg'], 3)} | {_pct(w['ML 상위 5%'][stress]['avg'], 3)} | "
            f"{w[ML_POSITIVE][base]['n']} | {_pct(w[ML_POSITIVE][base]['avg'], 3)} | {_pct(w[ML_POSITIVE][stress]['avg'], 3)} |"
        )
    lines += ["", "AUC 는 P(목표) 로 목표 도달을 맞히는 정도다 (0.5 = 못 맞힘)."]
    hc = g.holdout_combo
    lines += [
        "",
        f"## 최종 확인 구간 — {_combo(hc) if hc else '—'} ATR (학습·선택에 쓰지 않은 마지막 기간)",
        "",
        f"AUC (목표 도달 맞히기) {_num(g.holdout_auc, 3)}",
        "",
        f"| 조건 | 거래 수 | 목표/손절/만료 | 순수익 > 0 | 평균 {GROSS} | 평균 {base} | 평균 {stress} | 손익비 {base} | 누적 {base} | 최대 낙폭 {base} |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, s in g.holdout.items():
        b, st, gr = s[base], s[stress], s[GROSS]
        mark = " ← 고른 조건" if name == g.holdout_pick else ""
        mdd = b["mdd"]
        lines.append(
            f"| {name}{mark} | {b['n']} | {_share(b['take'])}/{_share(b['stop'])}/{_share(b['timeout'])} | {_share(b['win'])} | "
            f"{_pct(gr['avg'], 3)} | {_pct(b['avg'], 3)} | {_pct(st['avg'], 3)} | {_num(b['pf'])} | {_pct(b['total'], 1)} | "
            f"{_pct(None if mdd is None else -mdd, 1)} |"
        )
    lines += [
        "",
        "누적·최대 낙폭은 거래마다 같은 금액을 넣었다고 본 수익률 합이다 (복리·동시 보유 한도·겹치는 보유는 따지지 않은 근사).",
        "",
        "## 특징 중요도 (최종 확인 모델, gain 상위 15)",
        "",
        "| 특징 | 비중 |",
        "|---|---:|",
    ]
    for feat, weight in g.importance[:15]:
        lines.append(f"| {feat} | {weight * 100:.1f}% |")
    return "\n".join(lines) + "\n"


def save_model(out_dir: Path, ds: Dataset, g: GridResult, *, extra: dict[str, Any]) -> Path:
    """최종 확인에 쓴 모델(개발 구간으로 학습) 그대로 저장한다 — 확인한 것과 저장한 것이 같다."""
    text: str = g.booster.model_to_string(num_iteration=g.booster.best_iteration)
    data = text.replace("\r\n", "\n").encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    now = datetime.now(UTC)
    version = f"lgbm-{now:%Y%m%d}-{digest[:8]}"
    d = out_dir / version
    d.mkdir(parents=True, exist_ok=True)
    # 바이트로 쓴다 — write_text 는 Windows 에서 CRLF 로 바꿔 LightGBM 이 다시 읽지 못했다 (2026-11-30)
    (d / "model.txt").write_bytes(data)
    days = np.unique(ds.day)
    assert g.holdout_combo is not None and g.score_rule is not None
    meta: dict[str, Any] = {
        "version": version,
        "created_at": now.isoformat(),
        "target": "take_stop_timeout",
        "score": "expected_net_return",
        "score_rule": g.score_rule.as_dict(),
        "classes": list(CLASS_NAMES),
        "features": list(FEATURES),
        "label": g.p.as_dict(),
        "combo": {"atr_stop_mult": str(g.holdout_combo[0]), "atr_take_mult": str(g.holdout_combo[1])},
        "candidate": g.chosen is not None,
        "pick": g.holdout_pick,
        "reason": g.reason,
        "params": PARAMS,
        "rounds": g.rounds,
        "lightgbm": lgb.__version__,
        "sha256": digest,
        "data": {
            "from": int(days[0]),
            "to": int(days[-1]),
            "symbols": ds.symbols,
            "rows": int((ds.sampled == 1).sum()),
            "dev": [int(g.split.dev_days[0]), int(g.split.dev_days[-1])],
            "holdout": [int(g.split.holdout_days[0]), int(g.split.holdout_days[-1])],
        },
        "walk_forward": [
            {
                "combo": [str(c.combo[0]), str(c.combo[1])],
                "label_share": c.label_share,
                "auc": c.auc,
                "folds": c.folds,
                "results": c.wf,
            }
            for c in g.combos
        ],
        "holdout": {"auc": g.holdout_auc, "results": g.holdout},
        "importance": g.importance,
        **extra,
    }
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "report.md").write_text(report_markdown(version, ds, g, meta), encoding="utf-8")
    return d
