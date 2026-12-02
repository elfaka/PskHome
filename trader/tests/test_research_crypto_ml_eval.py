"""분봉 ML 시험 M-3 평가 — 한 번에 한 포지션, 성과 계산, 구간 나누기, 최종 확인 구간 제외."""

from __future__ import annotations

import itertools

import numpy as np
import pytest

from trader.research.crypto_ml import FINAL_START, TRAIN_END
from trader.research.crypto_ml_eval import (
    SEGMENTS,
    VALID_FOLDS,
    Loaded,
    evaluate,
    gross_from_net,
    take_one_at_a_time,
    trade_stats,
)


def test_one_position_at_a_time_skips_candidates_before_the_exit() -> None:
    ts = np.array([10, 12, 15, 20, 21, 30], dtype=np.int64)
    ex = np.array([15, 13, 20, 25, 22, 31], dtype=np.int64)
    mask = np.array([True, True, True, True, True, False])
    # 10→15 잡음, 12 는 보유 중이라 버림, 15 는 청산 시각에 진입 가능, 20 도 가능, 21 은 25 전이라 버림, 30 은 후보 아님
    assert take_one_at_a_time(ts, ex, mask).tolist() == [0, 2, 3]


def test_trade_stats_compounds_and_measures_drawdown() -> None:
    net = np.array([0.10, -0.20, 0.05])
    s = trade_stats(net, np.arange(3, dtype=np.int64), 0.001, days=3)
    assert s["trades"] == 3
    assert s["cum_net"] == pytest.approx(1.1 * 0.8 * 1.05 - 1)
    assert s["mdd"] == pytest.approx(-0.20)
    assert s["profit_factor"] == pytest.approx(0.15 / 0.20)
    assert s["win_rate"] == pytest.approx(2 / 3)
    assert s["trades_per_day"] == pytest.approx(1.0)
    assert s["cost_mean"] > 0


def test_gross_from_net_inverts_costs() -> None:
    entry, exit_ = 100.0, 101.0
    s, fee = 0.001, 0.0005
    net = exit_ * (1 - s) * (1 - fee) / (entry * (1 + s) * (1 + fee)) - 1
    assert gross_from_net(np.array([net]), s)[0] == pytest.approx(0.01)


def test_folds_cover_validation_in_six_month_steps() -> None:
    assert len(VALID_FOLDS) == 10
    assert VALID_FOLDS[0][1] == TRAIN_END and VALID_FOLDS[-1][2] == FINAL_START
    for (_, _, end), (_, start, _) in itertools.pairwise(VALID_FOLDS):
        assert end == start


def loaded(ts: list[int], net: list[float]) -> Loaded:
    n = len(ts)
    t = np.array(ts, dtype=np.int64)
    a = np.array(net)
    return Loaded(
        "KRW-BTC", "D", t, np.zeros((n, 1), np.float32), ["f"], np.ones(n, bool), np.ones(n, bool),
        np.ones(n, bool), a, a - 0.002, (a > 0).astype(np.int8), np.zeros(n, np.int8), t + 5,
    )  # fmt: skip


def test_evaluate_never_counts_the_final_period() -> None:
    d = loaded([TRAIN_END - 100, TRAIN_END + 100, FINAL_START + 100], [0.01, 0.02, 0.50])
    r = evaluate(d, np.arange(3, dtype=np.int64))
    total = r["segments"]["전체 2019-01~2025-11"]["10bp"]
    assert total["trades"] == 2
    assert total["cum_net"] == pytest.approx(1.01 * 1.02 - 1)
    assert r["segments"]["학습 2019-2020"]["10bp"]["trades"] == 1
    assert r["segments"]["2021H1"]["10bp"]["trades"] == 1
    assert all(not k.startswith("2025-12") for k in r["monthly10"])
    assert {n for n, _, _ in SEGMENTS} >= {"학습 2019-2020", "검증 합계 2021-01~2025-11"}
