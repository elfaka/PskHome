"""학습·검증 (`trader ml train`) — LightGBM, 날짜 순서로 나눈 검증, 비용 차감 매매 성과로 평가.

검증 (미래 정보가 섞이지 않게):
- 날짜를 시간순으로 놓고 뒤쪽 `test_frac` 을 `folds` 개 구간으로 나눈다
- 구간마다 그 앞 날짜로만 학습한다. 시험 직전 `embargo_days` 일은 뺀다
- 학습 날짜의 뒤쪽 15% 는 조기 종료와 "상위 N%" 기준 확률을 정하는 데만 쓴다 (시험 구간으로 기준을 정하지 않는다)
평가는 적중률이 아니라 거래 성과: 거래 수·승률·평균 순수익·손익비(profit factor)·누적·최대 낙폭.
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

from trader.ml.dataset import Dataset
from trader.ml.features import FEATURES
from trader.ml.labels import LabelParams

PARAMS: dict[str, Any] = {
    "objective": "binary",
    "learning_rate": 0.03,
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
MAX_ROUNDS = 2000
EARLY_STOP = 100
TOP_SHARES = (0.20, 0.10, 0.05, 0.02)
RULE_THRESHOLDS = (20, 24)  # 규칙 가격 점수 (30점 만점) — 점수 전략의 가격 항목 기준과 비교용
MIN_ROWS = 2000

Floats = npt.NDArray[np.float64]
Mask = npt.NDArray[np.bool_]


def auc(y: npt.NDArray[Any], p: npt.NDArray[Any]) -> float | None:
    """순위 기반 AUC (같은 값은 평균 순위)."""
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


def trade_stats(
    ret: npt.NDArray[Any], ts: npt.NDArray[Any], y: npt.NDArray[Any]
) -> dict[str, float | int | None]:
    n = len(ret)
    if n == 0:
        return {
            "n": 0,
            "take_rate": None,
            "win_rate": None,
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
        "take_rate": float(y.mean()),
        "win_rate": float((r > 0).mean()),
        "avg": float(r.mean()),
        "pf": float(gains / losses) if losses > 0 else None,
        "total": float(r.sum()),
        "mdd": float((peak - eq).max()),
    }


@dataclass
class FoldResult:
    test_from: int
    test_to: int
    train_rows: int
    test_rows: int
    best_iter: int
    auc: float | None
    base_rate: float
    thresholds: dict[str, float]
    rows: dict[str, dict[str, float | int | None]] = field(default_factory=dict)


@dataclass
class TrainResult:
    folds: list[FoldResult]
    overall: dict[str, dict[str, float | int | None]]
    overall_auc: float | None
    best_iters: list[int]
    importance: list[tuple[str, float]]


def _fit(X: npt.NDArray[Any], y: npt.NDArray[Any], Xv: npt.NDArray[Any], yv: npt.NDArray[Any]) -> Any:
    dtrain = lgb.Dataset(X, label=y, feature_name=list(FEATURES), free_raw_data=False)
    dvalid = lgb.Dataset(Xv, label=yv, reference=dtrain)
    return lgb.train(
        PARAMS,
        dtrain,
        num_boost_round=MAX_ROUNDS,
        valid_sets=[dvalid],
        callbacks=[lgb.early_stopping(EARLY_STOP, verbose=False)],
    )


def _selections(
    ds: Dataset, idx: npt.NDArray[np.intp], p: Floats, thresholds: dict[str, float]
) -> dict[str, Mask]:
    """시험 행 idx 에서 조건별 매수 행. ML 확률 p 는 idx 와 같은 순서."""
    sampled = ds.sampled[idx] == 1
    ma = ds.ma[idx] == 1
    rule = ds.rule[idx]
    out: dict[str, Mask] = {"전부 (조건 없음)": sampled}
    for t in RULE_THRESHOLDS:
        out[f"규칙 가격 점수 ≥ {t}"] = sampled & (np.nan_to_num(rule, nan=-1) >= t)
    for name, th in thresholds.items():
        out[f"ML {name}"] = sampled & (p >= th)
    out["이동평균 골든크로스"] = ma
    th20 = thresholds.get("상위 20%")
    if th20 is not None:
        out["골든크로스 + ML 상위 20%"] = ma & (p >= th20)
    return out


def walk_forward(
    ds: Dataset,
    *,
    folds: int = 4,
    test_frac: float = 0.4,
    embargo_days: int = 1,
    progress: Callable[[str], None] = lambda _: None,
) -> TrainResult:
    days = np.unique(ds.day)
    if len(ds) < MIN_ROWS or len(days) < 20:
        raise ValueError(f"데이터가 너무 적다: 표본 {len(ds)}개, {len(days)}일 (최소 {MIN_ROWS}개·20일)")
    n_test = max(folds, int(len(days) * test_frac))
    test_days = days[len(days) - n_test :]
    chunks = np.array_split(test_days, folds)
    results: list[FoldResult] = []
    all_idx: list[npt.NDArray[np.intp]] = []
    all_p: list[Floats] = []
    all_th: list[dict[str, float]] = []
    gains = np.zeros(len(FEATURES))

    for chunk in chunks:
        start = chunk[0]
        cut = days[days < start]
        train_days = cut[: max(1, len(cut) - embargo_days)]
        n_valid = max(1, int(len(train_days) * 0.15))
        fit_days, valid_days = train_days[:-n_valid], train_days[-n_valid:]
        tr = np.flatnonzero(np.isin(ds.day, fit_days) & (ds.sampled == 1))
        va = np.flatnonzero(np.isin(ds.day, valid_days) & (ds.sampled == 1))
        te = np.flatnonzero(np.isin(ds.day, chunk))
        booster = _fit(ds.X[tr], ds.y[tr], ds.X[va], ds.y[va])
        pv = booster.predict(ds.X[va], num_iteration=booster.best_iteration)
        thresholds = {f"상위 {int(s * 100)}%": float(np.quantile(pv, 1 - s)) for s in TOP_SHARES}
        p = booster.predict(ds.X[te], num_iteration=booster.best_iteration)
        gains += booster.feature_importance(importance_type="gain", iteration=booster.best_iteration)
        sel = _selections(ds, te, p, thresholds)
        te_s = te[ds.sampled[te] == 1]
        fr = FoldResult(
            test_from=int(chunk[0]),
            test_to=int(chunk[-1]),
            train_rows=len(tr),
            test_rows=len(te_s),
            best_iter=int(booster.best_iteration),
            auc=auc(ds.y[te_s], booster.predict(ds.X[te_s], num_iteration=booster.best_iteration)),
            base_rate=float(ds.y[te_s].mean()) if len(te_s) else 0.0,
            thresholds=thresholds,
            rows={k: trade_stats(ds.ret[te][m], ds.ts[te][m], ds.y[te][m]) for k, m in sel.items()},
        )
        results.append(fr)
        all_idx.append(te)
        all_p.append(p)
        all_th.append(thresholds)
        progress(
            f"구간 {fr.test_from}~{fr.test_to}: 학습 {fr.train_rows} · 시험 {fr.test_rows} · "
            f"AUC {fr.auc if fr.auc is None else round(fr.auc, 3)} · 반복 {fr.best_iter}"
        )

    # 구간을 이어 붙인 전체 시험 성과 (구간마다 자기 기준 확률)
    overall: dict[str, dict[str, float | int | None]] = {}
    masks: dict[str, list[Mask]] = {}
    for idx, p, th in zip(all_idx, all_p, all_th, strict=True):
        for k, m in _selections(ds, idx, p, th).items():
            masks.setdefault(k, []).append(m)
    idx_all = np.concatenate(all_idx)
    for k, ms in masks.items():
        m = np.concatenate(ms)
        overall[k] = trade_stats(ds.ret[idx_all][m], ds.ts[idx_all][m], ds.y[idx_all][m])
    sampled_all = ds.sampled[idx_all] == 1
    overall_auc = auc(ds.y[idx_all][sampled_all], np.concatenate(all_p)[sampled_all])
    imp = sorted(zip(FEATURES, (gains / gains.sum()).tolist(), strict=True), key=lambda t: -t[1])
    return TrainResult(results, overall, overall_auc, [f.best_iter for f in results], imp)


def train_final(ds: Dataset, rounds: int) -> Any:
    """전체 표본으로 최종 모델 (반복 수는 검증 구간들의 중앙값)."""
    rows = np.flatnonzero(ds.sampled == 1)
    dtrain = lgb.Dataset(ds.X[rows], label=ds.y[rows], feature_name=list(FEATURES))
    return lgb.train(PARAMS, dtrain, num_boost_round=max(1, rounds))


def _pct(v: float | int | None, digits: int = 2) -> str:
    return "—" if v is None else f"{v * 100:+.{digits}f}%"


def _num(v: float | int | None, digits: int = 2) -> str:
    return "—" if v is None else f"{v:.{digits}f}"


def report_markdown(
    version: str, ds: Dataset, p: LabelParams, result: TrainResult, meta: dict[str, Any]
) -> str:
    lines = [
        f"# 가격 점수 모델 {version}",
        "",
        f"- 데이터: {meta['data']['from']} ~ {meta['data']['to']} · {len(meta['data']['symbols'])}종목 · 표본 {meta['data']['rows']}개",
        f"- 맞힐 대상: 다음 봉 시가에 사면 손절가(ATR×{p.atr_stop_mult})보다 목표가(ATR×{p.atr_take_mult})에 먼저 닿는가 "
        f"(신규 매수 마감 {p.entry_cutoff:%H:%M}, 장마감 청산 {p.eod_exit:%H:%M})",
        f"- 비용: 매수 수수료 {p.commission_buy} · 매도 수수료 {p.commission_sell} · 거래세 {p.sell_tax} · 슬리피지 {p.slippage_bps}bp",
        f"- 시험 구간 전체 AUC: {_num(result.overall_auc, 3)} (0.5 = 찍기)",
        "",
        "## 시험 구간 성과 (학습에 쓰지 않은 뒤쪽 날짜, 구간을 이어 붙임)",
        "",
        "| 조건 | 거래 수 | 목표가 먼저 | 순수익 > 0 | 거래당 평균 | 손익비(PF) | 누적 | 최대 낙폭 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for k, s in result.overall.items():
        lines.append(
            f"| {k} | {s['n']} | {_pct(s['take_rate'], 1)} | {_pct(s['win_rate'], 1)} | {_pct(s['avg'], 3)} | "
            f"{_num(s['pf'])} | {_pct(s['total'], 1)} | {_pct(s['mdd'], 1)} |"
        )
    lines += [
        "",
        "누적·최대 낙폭은 거래마다 같은 금액을 넣었다고 본 수익률 합이다 (복리·동시 보유 한도는 따지지 않은 근사).",
        "",
        "## 구간별",
        "",
        "| 시험 구간 | 학습 표본 | 시험 표본 | AUC | 목표가 먼저 (전체) | 반복 | ML 상위 10% 평균 | 규칙 ≥ 24 평균 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for f in result.folds:
        lines.append(
            f"| {f.test_from}~{f.test_to} | {f.train_rows} | {f.test_rows} | {_num(f.auc, 3)} | {_pct(f.base_rate, 1)} | "
            f"{f.best_iter} | {_pct(f.rows.get('ML 상위 10%', {}).get('avg'), 3)} | "
            f"{_pct(f.rows.get('규칙 가격 점수 ≥ 24', {}).get('avg'), 3)} |"
        )
    lines += ["", "## 특징 중요도 (gain, 상위 15)", "", "| 특징 | 비중 |", "|---|---:|"]
    for name, share in result.importance[:15]:
        lines.append(f"| {name} | {share * 100:.1f}% |")
    return "\n".join(lines) + "\n"


def save_model(
    out_dir: Path,
    ds: Dataset,
    p: LabelParams,
    result: TrainResult,
    booster: Any,
    *,
    extra: dict[str, Any],
) -> Path:
    text: str = booster.model_to_string()
    digest = hashlib.sha256(text.encode()).hexdigest()
    now = datetime.now(UTC)
    version = f"lgbm-{now:%Y%m%d}-{digest[:8]}"
    d = out_dir / version
    d.mkdir(parents=True, exist_ok=True)
    (d / "model.txt").write_text(text, encoding="utf-8")
    days = np.unique(ds.day)
    meta: dict[str, Any] = {
        "version": version,
        "created_at": now.isoformat(),
        "target": "take_before_stop",
        "features": list(FEATURES),
        "label": p.as_dict(),
        "params": PARAMS,
        "rounds": booster.current_iteration(),
        "lightgbm": lgb.__version__,
        "sha256": digest,
        "data": {
            "from": int(days[0]),
            "to": int(days[-1]),
            "symbols": ds.symbols,
            "rows": int((ds.sampled == 1).sum()),
            "base_rate": float(ds.y[ds.sampled == 1].mean()),
        },
        "validation": {
            "auc": result.overall_auc,
            "overall": result.overall,
            "folds": [f.__dict__ for f in result.folds],
            "importance": result.importance,
        },
        **extra,
    }
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "report.md").write_text(report_markdown(version, ds, p, result, meta), encoding="utf-8")
    return d
