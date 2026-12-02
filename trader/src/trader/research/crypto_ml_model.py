"""코인 분봉 ML 시험 M-4 (`trader research crypto-ml-validate`) — docs/crypto-ml-plan.md 5-2·6장 (실행 전에 고정).

1. 풀(마켓 × 정답 × {R1, R2, 규칙 없음})마다 격자 4개로 시간 순서 검증 예측 (Purging·Embargo 1일)
2. 검증 예측으로 isotonic 보정 → 문턱 p 와 격자를 검증 순수익 합으로 고른다 (검증 거래 ≥ 100)
3. 마켓 × 정답마다 5개 조합 중 검증 거래당 순수익 1등 하나 → **최종 확인 구간에서 한 번만** 평가 → 합격 기준 6개

선택 단계 함수는 최종 확인 구간 행을 받으면 오류를 낸다 (`_assert_not_final`).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from trader.clock import KST
from trader.research.crypto_ml import DATA_START, FINAL_END, FINAL_START, SLIPS
from trader.research.crypto_ml_eval import (
    KIND_NAMES,
    MARKETS,
    VALID_FOLDS,
    Loaded,
    _mdd,
    load,
    take_one_at_a_time,
    trade_stats,
)

F = npt.NDArray[np.float64]
B = npt.NDArray[np.bool_]
I64 = npt.NDArray[np.int64]

EMBARGO = 1440  # 1일 (분)
GRID: tuple[dict[str, Any], ...] = tuple(
    {"num_leaves": nl, "learning_rate": lr} for nl in (15, 63) for lr in (0.03, 0.1)
)
BASE_PARAMS: dict[str, Any] = {
    "n_estimators": 300,
    "min_child_samples": 200,
    "subsample": 0.8,
    "subsample_freq": 1,
    "colsample_bytree": 0.8,
    "random_state": 0,
    "verbose": -1,
}
THRESHOLDS = tuple(round(0.20 + 0.01 * i, 2) for i in range(61))
MIN_VALID_TRADES = 100
MIN_FINAL_TRADES = {"S": 300, "D": 100}
BOOT_N = 2000
BOOT_MIN = 0.90
CALIB_TOL = 0.10
MDD_LIMIT = -0.20
VALID_START, VALID_END = VALID_FOLDS[0][1], VALID_FOLDS[-1][2]
POOLS = ("R1", "R2", "none")


# ---------------------------------------------------------------- 보정 (isotonic, PAV)


@dataclass
class Isotonic:
    """단조 증가 계단 함수. x 이하 경계의 값을 쓴다 (첫 경계보다 작으면 첫 값)."""

    xs: F
    ys: F

    def __call__(self, x: F) -> F:
        if len(self.xs) == 0:
            return np.full(len(x), np.nan)
        i = np.searchsorted(self.xs, x, side="right") - 1
        return self.ys[np.clip(i, 0, len(self.ys) - 1)]


def fit_isotonic(x: F, y: F) -> Isotonic:
    if len(x) == 0:
        return Isotonic(np.array([]), np.array([]))
    order = np.argsort(x, kind="mergesort")
    xs, ys = x[order], y[order].astype(np.float64)
    # 블록: [시작 x, 합, 개수]
    starts: list[float] = []
    sums: list[float] = []
    counts: list[float] = []
    for xi, yi in zip(xs.tolist(), ys.tolist(), strict=True):
        starts.append(xi)
        sums.append(yi)
        counts.append(1.0)
        while len(sums) > 1 and sums[-2] / counts[-2] >= sums[-1] / counts[-1]:
            s, c = sums.pop(), counts.pop()
            starts.pop()
            sums[-1] += s
            counts[-1] += c
    return Isotonic(np.array(starts), np.array(sums) / np.array(counts))


# ---------------------------------------------------------------- 학습·예측


def _assert_not_final(ts: I64) -> None:
    if len(ts) and int(ts.max()) > FINAL_START:
        raise AssertionError("선택 단계에 최종 확인 구간 행이 들어왔다")


def pool_mask(d: Loaded, pool: str) -> B:
    if pool == "R1":
        return d.r1 & d.btc_ok
    if pool == "R2":
        return d.r2 & d.btc_ok
    return np.ones(len(d), dtype=bool)


Fitter = Callable[[npt.NDArray[np.float32], npt.NDArray[np.int8], F, dict[str, Any]], "Model"]


@dataclass
class Model:
    clf: Any
    reg: Any

    def predict(self, x: npt.NDArray[np.float32]) -> tuple[F, F]:
        return (
            np.asarray(self.clf.predict_proba(x)[:, 1], dtype=np.float64),
            np.asarray(self.reg.predict(x), dtype=np.float64),
        )


class _Booster:
    """lgb.train 결과를 Model 이 쓰는 모양(predict_proba·predict)으로 (scikit-learn 없이)."""

    def __init__(self, booster: Any) -> None:
        self.b = booster

    def predict_proba(self, x: npt.NDArray[np.float32]) -> F:
        p = np.asarray(self.b.predict(x), dtype=np.float64)
        return np.column_stack([1 - p, p])

    def predict(self, x: npt.NDArray[np.float32]) -> F:
        return np.asarray(self.b.predict(x), dtype=np.float64)


def _native(params: dict[str, Any], objective: str) -> dict[str, Any]:
    """BASE_PARAMS(sklearn 이름) → lgb.train 이름. 값은 같다."""
    p = {**BASE_PARAMS, **params}
    return {
        "objective": objective,
        "learning_rate": p["learning_rate"],
        "num_leaves": p["num_leaves"],
        "min_data_in_leaf": p["min_child_samples"],
        "bagging_fraction": p["subsample"],
        "bagging_freq": p["subsample_freq"],
        "feature_fraction": p["colsample_bytree"],
        "seed": p["random_state"],
        "verbose": p["verbose"],
    }


def fit_lgbm(x: npt.NDArray[np.float32], y: npt.NDArray[np.int8], net: F, params: dict[str, Any]) -> Model:
    import lightgbm as lgb

    rounds = int(BASE_PARAMS["n_estimators"])
    clf = lgb.train(
        _native(params, "binary"), lgb.Dataset(x, label=y.astype(np.float64)), num_boost_round=rounds
    )
    reg = lgb.train(_native(params, "regression"), lgb.Dataset(x, label=net), num_boost_round=rounds)
    return Model(_Booster(clf), _Booster(reg))


def train_rows(d: Loaded, mask: B, before: int) -> I64:
    """before(epoch 분) 1일 전까지 청산이 끝난 풀 행 (2019-01~)."""
    return np.flatnonzero(mask & (d.ts > DATA_START) & (d.exit_ts <= before - EMBARGO))


@dataclass
class OOS:
    """검증 구간 예측 (학습에 쓰지 않은 행). rows 는 d 의 위치."""

    rows: I64
    prob: F
    reg: F


def walk_forward(d: Loaded, mask: B, params: dict[str, Any], fit: Fitter = fit_lgbm) -> OOS:
    rows_all, prob_all, reg_all = [], [], []
    for _, a, b in VALID_FOLDS:
        tr = train_rows(d, mask, a)
        te = np.flatnonzero(mask & (d.ts > a) & (d.ts <= b))
        if len(te) == 0:
            continue
        if len(tr) < 2 or len(np.unique(d.y[tr])) < 2:
            continue  # 학습할 수 없다 — 이 칸은 예측 없음 (거래 안 함)
        m = fit(d.x[tr], d.y[tr], d.net10[tr], params)
        p, r = m.predict(d.x[te])
        rows_all.append(te)
        prob_all.append(p)
        reg_all.append(r)
    if not rows_all:
        return OOS(np.array([], np.int64), np.array([]), np.array([]))
    return OOS(np.concatenate(rows_all), np.concatenate(prob_all), np.concatenate(reg_all))


def pick(d: Loaded, rows: I64, cal: F, reg: F, p: float) -> I64:
    """보정 확률 ≥ p 이고 예측 순수익 > 0 인 행을 한 번에 한 포지션으로."""
    m = np.zeros(len(d), dtype=bool)
    m[rows[(cal >= p) & (reg > 0)]] = True
    return take_one_at_a_time(d.ts, d.exit_ts, m)


@dataclass
class Choice:
    pool: str
    grid: int | None  # None = 규칙만
    threshold: float | None
    calib: Isotonic | None
    valid_trades: int
    valid_expectancy: float
    valid_sum: float
    brier_valid: float | None = None


def choose_threshold(d: Loaded, oos: OOS, calib: Isotonic) -> tuple[float, int, float, float] | None:
    """(p, 거래 수, 순수익 합, 거래당) — 검증 거래 ≥ 100 중 순수익 합 최대."""
    _assert_not_final(d.ts[oos.rows])
    cal = calib(oos.prob)
    best: tuple[float, int, float, float] | None = None
    for p in THRESHOLDS:
        t = pick(d, oos.rows, cal, oos.reg, p)
        if len(t) < MIN_VALID_TRADES:
            continue
        s = float(d.net10[t].sum())
        if best is None or s > best[2]:
            best = (p, len(t), s, s / len(t))
    return best


def choose_pool(
    d: Loaded, pool: str, fit: Fitter = fit_lgbm, progress: Callable[[str], None] = lambda _: None
) -> tuple[Choice | None, dict[int, OOS]]:
    mask = pool_mask(d, pool)
    best: Choice | None = None
    oos_by: dict[int, OOS] = {}
    for gi, g in enumerate(GRID):
        oos = walk_forward(d, mask, g, fit)
        oos_by[gi] = oos
        _assert_not_final(d.ts[oos.rows])
        if len(oos.rows) == 0:
            continue
        calib = fit_isotonic(oos.prob, d.y[oos.rows].astype(np.float64))
        r = choose_threshold(d, oos, calib)
        progress(f"{d.market} {d.kind} {pool} 격자{gi} → {r}")
        if r is None:
            continue
        p, n, s, e = r
        if best is None or s > best.valid_sum:
            brier = float(np.mean((calib(oos.prob) - d.y[oos.rows]) ** 2))
            best = Choice(pool, gi, p, calib, n, e, s, brier)
    return best, oos_by


def rule_only_valid(d: Loaded, pool: str) -> Choice | None:
    m = pool_mask(d, pool) & (d.ts > VALID_START) & (d.ts <= VALID_END)
    t = take_one_at_a_time(d.ts, d.exit_ts, m)
    if len(t) == 0:
        return None
    s = float(d.net10[t].sum())
    return Choice(pool, None, None, None, len(t), s / len(t), s)


# ---------------------------------------------------------------- 최종 확인 (한 번)


def bootstrap_positive(net: F, n: int = BOOT_N, seed: int = 0) -> float:
    if len(net) == 0:
        return 0.0
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(net), size=(n, len(net)))
    return float((net[idx].mean(axis=1) > 0).mean())


def final_rows(d: Loaded, mask: B) -> I64:
    return np.flatnonzero(mask & (d.ts > FINAL_START) & (d.ts <= FINAL_END))


def final_check(d: Loaded, c: Choice, fit: Fitter = fit_lgbm) -> dict[str, Any]:
    """1등 조합 하나를 최종 확인 구간에서 평가하고 합격 기준을 판정한다."""
    mask = pool_mask(d, c.pool)
    fr = final_rows(d, mask)
    days = (FINAL_END - FINAL_START) / 1440
    calib_info: dict[str, Any] = {}
    if c.grid is None:
        m = np.zeros(len(d), dtype=bool)
        m[fr] = True
        picked = take_one_at_a_time(d.ts, d.exit_ts, m)
    else:
        assert c.calib is not None and c.threshold is not None
        tr = train_rows(d, mask, FINAL_START)
        model = fit(d.x[tr], d.y[tr], d.net10[tr], GRID[c.grid])
        prob, reg = model.predict(d.x[fr])
        cal = c.calib(prob)
        picked = pick(d, fr, cal, reg, c.threshold)
        top = cal >= np.quantile(cal, 0.8) if len(cal) else np.zeros(0, bool)
        calib_info = {
            "top20_pred": float(cal[top].mean()) if top.any() else None,
            "top20_actual": float(d.y[fr][top].mean()) if top.any() else None,
            "brier_final": float(np.mean((cal - d.y[fr]) ** 2)) if len(cal) else None,
            "candidates": len(fr),
        }
    s10 = trade_stats(d.net10[picked], d.ts[picked], SLIPS[0], days)
    s20 = trade_stats(d.net20[picked], d.ts[picked], SLIPS[1], days)
    # 비교: 같은 규칙만 (규칙 없음이면 0)
    if c.pool == "none":
        ref_cum = 0.0
    else:
        m = np.zeros(len(d), dtype=bool)
        m[fr] = True
        ref = take_one_at_a_time(d.ts, d.exit_ts, m)
        ref_cum = float(np.prod(1 + d.net10[ref]) - 1)
    n = s10["trades"]
    net = d.net10[picked]
    boot = bootstrap_positive(net)
    crit = {
        "1_expectancy": n > 0 and s10["expectancy"] > 0 and s20["expectancy"] >= 0,
        "2_beats_rule_only": n > 0 and s10["cum_net"] > ref_cum,
        "3_trades": n >= MIN_FINAL_TRADES[d.kind],
        "4_bootstrap": boot >= BOOT_MIN,
        "5_calibration": (
            c.grid is None
            or (
                calib_info.get("top20_pred") is not None
                and abs(calib_info["top20_pred"] - calib_info["top20_actual"]) <= CALIB_TOL
            )
        ),
        "6_mdd": _mdd(net) >= MDD_LIMIT,
    }
    return {
        "10bp": s10,
        "20bp": s20,
        "rule_only_cum_net": ref_cum,
        "bootstrap_positive": boot,
        "calibration": calib_info,
        "criteria": crit,
        "pass": all(crit.values()),
    }


# ---------------------------------------------------------------- 실행


def run_validate(dataset_dir: Path, out_root: Path, progress: Callable[[str], None] = print) -> Path:
    out_dir = out_root / f"crypto-ml-validate-{datetime.now(KST).strftime('%Y%m%d-%H%M%S')}"
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    for mk in MARKETS:
        for kind in KIND_NAMES:
            d = load(dataset_dir / f"{mk}-{kind}.npz", mk, kind)
            combos: list[tuple[str, Choice]] = []
            for pool in ("R1", "R2"):
                ro = rule_only_valid(d, pool)
                if ro is not None:
                    combos.append((f"{pool} 규칙만", ro))
            for pool in POOLS:
                ch, _ = choose_pool(d, pool, progress=progress)
                if ch is not None:
                    combos.append((f"{'규칙 없음' if pool == 'none' else pool}+ML", ch))
            table = [
                {
                    "combo": name,
                    "grid": c.grid,
                    "threshold": c.threshold,
                    "valid_trades": c.valid_trades,
                    "valid_expectancy": c.valid_expectancy,
                    "valid_sum": c.valid_sum,
                    "brier_valid": c.brier_valid,
                }
                for name, c in combos
            ]
            entry: dict[str, Any] = {"market": mk, "kind": kind, "valid": table}
            if combos:
                name, best = max(combos, key=lambda nc: nc[1].valid_expectancy)
                progress(f"{mk} {kind} 1등 {name} → 최종 확인 (한 번)")
                entry["chosen"] = name
                entry["final"] = final_check(d, best)
            results.append(entry)
            (out_dir / "result.json").write_text(
                json.dumps(results, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
            )
    (out_dir / "report.md").write_text(report_markdown(results), encoding="utf-8")
    return out_dir


def _p(v: float | None, d: int = 3) -> str:
    return "—" if v is None else f"{v * 100:+.{d}f}%"


CRIT_NAMES = {
    "1_expectancy": "1 거래당 순수익",
    "2_beats_rule_only": "2 규칙만보다 나음",
    "3_trades": "3 거래 수",
    "4_bootstrap": "4 부트스트랩",
    "5_calibration": "5 보정",
    "6_mdd": "6 최대 낙폭",
}


def report_markdown(results: list[dict[str, Any]]) -> str:
    out = [
        "# 코인 분봉 ML 시험 M-4 — 검증·최종 확인·합격 판정",
        "",
        "절차는 계획서 5-2 (실행 전에 고정). 최종 확인 2025-12-01 ~ 2026-11-30, 마켓 × 정답마다 1등 조합 하나만 한 번 평가.",
        "",
        "## 판정",
        "",
        "| 마켓 | 정답 | 1등 조합 | 거래 | 거래당 10bp | 20bp | 누적 10bp | 규칙만 누적 | 부트스트랩 | 최대 낙폭 | 판정 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        f = r.get("final")
        if f is None:
            out.append(f"| {r['market']} | {r['kind']} | — | | | | | | | | 탈락 (조합 없음) |")
            continue
        a, b = f["10bp"], f["20bp"]
        failed = [CRIT_NAMES[k] for k, v in f["criteria"].items() if not v]
        verdict = "**합격**" if f["pass"] else "탈락 (" + ", ".join(failed) + ")"
        if a["trades"] == 0:
            out.append(f"| {r['market']} | {r['kind']} | {r['chosen']} | 0 | | | | | | | {verdict} |")
            continue
        out.append(
            f"| {r['market']} | {r['kind']} | {r['chosen']} | {a['trades']:,} | {_p(a['expectancy'])} | {_p(b['expectancy'])} | "
            f"{_p(a['cum_net'], 1)} | {_p(f['rule_only_cum_net'], 1)} | {f['bootstrap_positive'] * 100:.1f}% | {_p(a['mdd'], 1)} | {verdict} |"
        )
    out += ["", "## 검증 구간 (2021-01 ~ 2025-11) 조합 비교", ""]
    for r in results:
        out += [
            f"### {r['market']} · {r['kind']}",
            "",
            "| 조합 | 격자 | 문턱 | 검증 거래 | 거래당 10bp | 순수익 합 | Brier |",
            "|---|---|---|---|---|---|---|",
        ]
        for c in r["valid"]:
            g = "—" if c["grid"] is None else str(GRID[c["grid"]])
            br = "—" if c["brier_valid"] is None else f"{c['brier_valid']:.4f}"
            th = "—" if c["threshold"] is None else f"{c['threshold']:.2f}"
            out.append(
                f"| {c['combo']} | {g} | {th} | {c['valid_trades']:,} | {_p(c['valid_expectancy'])} | {_p(c['valid_sum'], 1)} | {br} |"
            )
        f = r.get("final")
        if f and f["calibration"]:
            ci = f["calibration"]
            out.append("")
            out.append(
                f"최종 구간 보정: 후보 {ci['candidates']:,} · 상위 20% 예측 {_p(ci['top20_pred'], 1)} vs 실제 {_p(ci['top20_actual'], 1)}"
                f" · Brier {ci['brier_final'] if ci['brier_final'] is None else round(ci['brier_final'], 4)}"
            )
        out.append("")
    return "\n".join(out)
