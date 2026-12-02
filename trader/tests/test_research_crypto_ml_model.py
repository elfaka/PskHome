"""분봉 ML 시험 M-4 — 보정·Purging·시간 순서·최종 구간 차단·문턱 선택·합격 판정 (가짜 모델로, LightGBM 없이)."""

from __future__ import annotations

from typing import Any

import numpy as np
import numpy.typing as npt
import pytest

from trader.research.crypto_ml import DATA_START, FINAL_END, FINAL_START
from trader.research.crypto_ml_eval import VALID_FOLDS, Loaded
from trader.research.crypto_ml_model import (
    EMBARGO,
    OOS,
    Model,
    bootstrap_positive,
    choose_pool,
    choose_threshold,
    final_check,
    fit_isotonic,
    train_rows,
    walk_forward,
)


class Signal:
    """첫 입력값을 그대로 확률로, 둘째를 예측 순수익으로 쓰는 가짜 분류·회귀."""

    def predict_proba(self, x: npt.NDArray[np.float32]) -> npt.NDArray[np.float64]:
        p = np.asarray(x[:, 0], dtype=np.float64)
        return np.column_stack([1 - p, p])

    def predict(self, x: npt.NDArray[np.float32]) -> npt.NDArray[np.float64]:
        return np.asarray(x[:, 1], dtype=np.float64)


def make(step: int = 180, seed: int = 0, edge: bool = True) -> Loaded:
    """2019-01 ~ 최종 확인 끝까지 step 분마다 후보. edge 면 첫 입력값이 높을수록 이익."""
    rng = np.random.default_rng(seed)
    ts = np.arange(DATA_START + step, FINAL_END, step, dtype=np.int64)
    n = len(ts)
    s = rng.random(n)
    win = rng.random(n) < (s if edge else 0.3)
    net = np.where(win, 0.01, -0.006)
    x = np.column_stack([s, np.where(s > 0.5, 0.01, -0.01), rng.random(n)]).astype(np.float32)
    ones = np.ones(n, dtype=bool)
    return Loaded(
        "KRW-BTC", "D", ts, x, ["s", "r", "noise"], ones, ones.copy(), ones.copy(), net, net - 0.002,
        (net > 0).astype(np.int8), np.where(win, 1, -1).astype(np.int8), ts + 30,
    )  # fmt: skip


def fake_fit(seen: list[tuple[int, int]] | None = None) -> Any:
    def fit(x: Any, y: Any, net: Any, params: dict[str, Any]) -> Model:
        if seen is not None:
            seen.append((len(y), 0))
        return Model(Signal(), Signal())

    return fit


def test_isotonic_is_monotone_and_pools_violators() -> None:
    iso = fit_isotonic(np.array([0.1, 0.2, 0.3, 0.4]), np.array([0.0, 1.0, 0.0, 1.0]))
    out = iso(np.array([0.05, 0.1, 0.2, 0.3, 0.4, 0.9]))
    assert out.tolist() == [0.0, 0.0, 0.5, 0.5, 1.0, 1.0]
    rng = np.random.default_rng(1)
    x = rng.random(500)
    iso2 = fit_isotonic(x, (rng.random(500) < x).astype(float))
    grid = iso2(np.linspace(0, 1, 101))
    assert np.all(np.diff(grid) >= 0)


def test_training_rows_end_one_day_before_the_fold_with_exits_purged() -> None:
    d = make()
    a = VALID_FOLDS[3][1]
    tr = train_rows(d, np.ones(len(d), bool), a)
    assert d.exit_ts[tr].max() <= a - EMBARGO
    assert d.ts[tr].min() > DATA_START
    # 청산이 경계를 넘는 행은 빠진다
    d.exit_ts[tr[-1]] = a - EMBARGO + 1
    assert tr[-1] not in set(train_rows(d, np.ones(len(d), bool), a).tolist())


def test_walk_forward_predicts_only_validation_and_never_trains_on_the_future() -> None:
    d = make()
    trained_on: list[int] = []

    def fit(x: Any, y: Any, net: Any, params: dict[str, Any]) -> Model:
        trained_on.append(int(x.shape[0]))
        return Model(Signal(), Signal())

    oos = walk_forward(d, np.ones(len(d), bool), {}, fit)
    assert len(trained_on) == len(VALID_FOLDS)
    assert trained_on == sorted(trained_on)  # 칸마다 학습 데이터가 늘어난다 (그 전 데이터 전체)
    assert d.ts[oos.rows].min() > VALID_FOLDS[0][1] and d.ts[oos.rows].max() <= FINAL_START
    for _, a, _ in VALID_FOLDS:
        assert len(train_rows(d, np.ones(len(d), bool), a)) in trained_on


def test_selection_refuses_final_period_rows() -> None:
    d = make()
    rows = np.flatnonzero(d.ts > FINAL_START)[:10]
    oos = OOS(rows, np.full(10, 0.9), np.full(10, 0.01))
    with pytest.raises(AssertionError, match="최종 확인"):
        choose_threshold(d, oos, fit_isotonic(np.array([0.0, 1.0]), np.array([0.0, 1.0])))


def test_threshold_choice_needs_100_validation_trades_and_finds_the_edge() -> None:
    d = make()
    ch, _ = choose_pool(d, "none", fit=fake_fit())
    assert ch is not None and ch.grid == 0  # 가짜 모델은 격자와 무관 → 같은 합이면 첫 격자
    assert ch.valid_trades >= 100 and ch.valid_expectancy > 0
    # 예측 순수익 > 0 (가짜 회귀: 첫 입력값 > 0.5) 인 행만 잡혀 전체 평균보다 낫다. 그 위로는 모두 이익이라 순수익 합은 가장 낮은 문턱이 최대
    valid = (d.ts > VALID_FOLDS[0][1]) & (d.ts <= FINAL_START)
    assert ch.valid_expectancy > float(d.net10[valid].mean())
    assert ch.threshold == 0.20


def test_final_check_passes_a_real_edge_and_fails_noise() -> None:
    d = make()
    ch, _ = choose_pool(d, "none", fit=fake_fit())
    assert ch is not None
    res = final_check(d, ch, fit=fake_fit())
    assert res["10bp"]["trades"] >= 100 and res["10bp"]["expectancy"] > 0
    for k in ("1_expectancy", "2_beats_rule_only", "3_trades", "4_bootstrap"):
        assert res["criteria"][k], k
    noise = make(edge=False, seed=3)
    ch2, _ = choose_pool(noise, "none", fit=fake_fit())
    if ch2 is not None:
        assert not final_check(noise, ch2, fit=fake_fit())["pass"]


def test_bootstrap_share() -> None:
    assert bootstrap_positive(np.full(50, 0.01)) == 1.0
    assert bootstrap_positive(np.full(50, -0.01)) == 0.0
    assert bootstrap_positive(np.array([])) == 0.0


def test_lightgbm_fits_without_scikit_learn() -> None:
    """운영 의존성에 scikit-learn 이 없다 — lgb.train 으로 학습·예측된다."""
    from trader.research.crypto_ml_model import fit_lgbm

    rng = np.random.default_rng(0)
    x = rng.random((600, 3)).astype(np.float32)
    y = (x[:, 0] > 0.5).astype(np.int8)
    m = fit_lgbm(x, y, np.where(y == 1, 0.01, -0.01), {"num_leaves": 15, "learning_rate": 0.1})
    p, r = m.predict(x)
    assert p.shape == (600,) and np.all((p >= 0) & (p <= 1))
    assert p[y == 1].mean() > p[y == 0].mean() and r[y == 1].mean() > r[y == 0].mean()
