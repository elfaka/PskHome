"""분봉 ML 시험 M-2 데이터셋 — 미래 정보 누수·배리어 판정·비용 계산·빈 분 처리·5분봉 묶기."""

from __future__ import annotations

import numpy as np
import pytest

from trader.research.crypto_ml import (
    FEATURES,
    KINDS,
    Minutes,
    barrier,
    bars,
    build,
    fill_minutes,
    periods,
    summarize,
)

T0 = 29_000_000 - (29_000_000 % 1440)  # UTC 자정 (5분 경계)


def walk(n: int, seed: int = 1, vol: float = 0.004, t0: int = T0) -> Minutes:
    """변동이 큰 무작위 1분봉 (비용 필터를 넘는 봉이 충분히 나오게)."""
    rng = np.random.default_rng(seed)
    r = rng.normal(0, vol, n)
    c = 1000.0 * np.exp(np.cumsum(r))
    o = np.r_[1000.0, c[:-1]]
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, vol / 2, n)))
    low = np.minimum(o, c) * (1 - np.abs(rng.normal(0, vol / 2, n)))
    v = rng.uniform(1, 3, n) * (1 + 3 * (rng.random(n) < 0.05))
    return Minutes(t0, o, h, low, c, v, np.ones(n, dtype=bool))


def cut(m: Minutes, end: int) -> Minutes:
    return Minutes(m.t0, m.o[:end], m.h[:end], m.low[:end], m.c[:end], m.v[:end], m.real[:end])


@pytest.mark.parametrize("kind", ["S", "D"])
def test_features_do_not_use_the_future(kind: str) -> None:
    """판단 봉이 끝난 뒤의 봉을 잘라내도 입력값·규칙·BTC 필터가 같다."""
    eth, btc = walk(3000, seed=1), walk(3000, seed=2, vol=0.003)
    k = KINDS[kind]
    full = build(eth, btc, "KRW-ETH", k, start=T0)
    assert len(full) > 20
    for j in (len(full) // 3, len(full) // 2):
        ts = int(full.ts[j])
        end = ts - T0 + 1 + k.hold  # 판단 시각까지 + 정답 계산에 필요한 뒤 봉만 남긴다
        part = build(cut(eth, end), cut(btc, end), "KRW-ETH", k, start=T0)
        i = int(np.flatnonzero(part.ts == ts)[0])
        for name in FEATURES:
            np.testing.assert_allclose(
                part.x[name][i], full.x[name][j], rtol=1e-12, equal_nan=True, err_msg=name
            )
        assert (part.r1[i], part.r2[i], part.btc_ok[i]) == (full.r1[j], full.r2[j], full.btc_ok[j])
        assert part.net10[i] == full.net10[j]


def test_label_uses_only_bars_after_the_decision() -> None:
    """진입 전 봉을 바꿔도 정답이 같고, 진입 뒤 봉을 바꾸면 달라진다."""
    m = flat(20)
    entry, tp, sl = np.array([10]), np.array([102.0]), np.array([99.0])
    a = barrier(m, entry, tp, sl, 5)
    m.h[:10] *= 2
    m.low[:10] /= 2
    m.c[:10] *= 3
    assert barrier(m, entry, tp, sl, 5).net[0.001][0] == a.net[0.001][0]
    m.h[12] = 103.0
    c = barrier(m, entry, tp, sl, 5)
    assert a.outcome[0] == 0 and c.outcome[0] == 1


def flat(n: int, px: float = 100.0) -> Minutes:
    a = np.full(n, px)
    return Minutes(T0, a.copy(), a.copy(), a.copy(), a.copy(), np.ones(n), np.ones(n, dtype=bool))


def net(entry_px: float, exit_px: float, slip: float) -> float:
    return exit_px * (1 - slip) * (1 - 0.0005) / (entry_px * (1 + slip) * (1 + 0.0005)) - 1


def test_target_hit_exits_at_target_minus_costs() -> None:
    m = flat(10)
    m.h[3] = 103.0
    lab = barrier(m, np.array([1]), np.array([102.0]), np.array([99.0]), 5)
    assert lab.outcome[0] == 1 and lab.exit_idx[0] == 3
    assert lab.net[0.001][0] == pytest.approx(net(100, 102, 0.001))
    assert lab.net[0.002][0] == pytest.approx(net(100, 102, 0.002))


def test_both_barriers_in_one_bar_counts_as_stop() -> None:
    m = flat(10)
    m.h[2], m.low[2] = 103.0, 98.0
    lab = barrier(m, np.array([1]), np.array([102.0]), np.array([99.0]), 5)
    assert lab.outcome[0] == -1
    assert lab.net[0.001][0] == pytest.approx(net(100, 99, 0.001))


def test_gap_through_the_stop_exits_at_the_open() -> None:
    m = flat(10)
    m.o[3] = m.h[3] = m.low[3] = m.c[3] = 97.0
    lab = barrier(m, np.array([1]), np.array([102.0]), np.array([99.0]), 5)
    assert lab.outcome[0] == -1 and lab.exit_idx[0] == 3
    assert lab.net[0.001][0] == pytest.approx(net(100, 97, 0.001))


def test_gap_over_the_target_exits_at_the_open() -> None:
    m = flat(10)
    m.o[2] = m.h[2] = m.low[2] = m.c[2] = 104.0
    lab = barrier(m, np.array([1]), np.array([102.0]), np.array([99.0]), 5)
    assert lab.outcome[0] == 1
    assert lab.net[0.001][0] == pytest.approx(net(100, 104, 0.001))


def test_time_out_exits_at_the_last_close() -> None:
    m = flat(10)
    m.c[5] = 100.5
    lab = barrier(m, np.array([1]), np.array([102.0]), np.array([99.0]), 5)
    assert lab.outcome[0] == 0 and lab.exit_idx[0] == 5
    assert lab.net[0.001][0] == pytest.approx(net(100, 100.5, 0.001))
    assert 0 < lab.net[0.001][0] < 0.005 - 0.0029  # +0.5% 에서 왕복 비용 약 0.3% 를 뺀다


def test_fill_minutes_carries_the_last_close_with_zero_volume() -> None:
    t = np.array([T0, T0 + 1, T0 + 4], dtype=np.int64)
    m = fill_minutes(
        t,
        np.array([1.0, 2.0, 5.0]),
        np.array([1.5, 2.5, 5.5]),
        np.array([0.5, 1.5, 4.5]),
        np.array([1.2, 2.2, 5.2]),
        np.array([10.0, 20.0, 50.0]),
    )
    assert len(m) == 5
    assert m.real.tolist() == [True, True, False, False, True]
    assert m.c.tolist() == [1.2, 2.2, 2.2, 2.2, 5.2]
    assert m.o[2] == m.h[2] == m.low[2] == 2.2 and m.v[2] == 0.0
    assert m.o[4] == 5.0 and m.v[4] == 50.0


def test_five_minute_bars_align_to_utc_boundaries_and_drop_the_open_bar() -> None:
    m = walk(23, t0=T0 + 2)  # 첫 봉이 5분 경계 2분 뒤 → 3분 버리고 시작, 끝의 미완성 봉도 버린다
    b = bars(m, 5)
    assert b.t.tolist() == [T0 + 5, T0 + 10, T0 + 15, T0 + 20]
    assert b.last.tolist() == [7, 12, 17, 22]
    assert b.o[0] == m.o[3] and b.c[0] == m.c[7]
    assert (
        b.h[0] == m.h[3:8].max() and b.low[0] == m.low[3:8].min() and b.v[0] == pytest.approx(m.v[3:8].sum())
    )


def test_candidates_need_real_bars_and_little_filled_history() -> None:
    eth, btc = walk(3000, seed=1), walk(3000, seed=2, vol=0.003)
    base = build(eth, btc, "KRW-ETH", KINDS["S"], start=T0)
    j = len(base) // 2
    d = int(base.ts[j]) - T0 - 1  # 판단 1분봉 위치
    eth.real[d + 1] = False  # 진입 봉이 빈 분
    eth.real[d - 40 : d - 25] = False  # 최근 60분 중 15분 (25%) 이 빈 분
    after = build(eth, btc, "KRW-ETH", KINDS["S"], start=T0)
    assert int(base.ts[j]) not in set(after.ts.tolist())
    assert len(after) < len(base)


def test_cost_filter_drops_quiet_bars() -> None:
    quiet = walk(2000, seed=4, vol=0.0002)
    ds = build(quiet, quiet, "KRW-BTC", KINDS["S"], start=T0)
    assert len(ds) == 0  # ATR 이 작아 목표 거리가 왕복 비용 ×2 (0.6%) 에 못 미친다


def test_summary_never_reports_outcomes_of_the_final_period() -> None:
    eth, btc = walk(3000, seed=1), walk(3000, seed=2, vol=0.003)
    ds = build(eth, btc, "KRW-ETH", KINDS["S"], start=T0)
    p = periods(ds.ts)
    s = summarize(ds)
    assert s["rows_by_period"]["train"] == int(p["train"].sum())
    assert set(s["groups"]["all"]) == {
        "rows_2019_2025_11",
        "rows_final",
        "pos_rate",
        "mean_net10",
        "mean_net20",
        "tp_rate",
        "sl_rate",
    }
