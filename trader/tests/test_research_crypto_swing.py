"""중간 주기 추세 시험 W-0·W-1 — 봉 경계·다음 봉 시가 매매·비용·돌파 규칙·C2 요일·반반 섞기·미래 정보."""

from __future__ import annotations

import numpy as np
import pytest

from trader.research.crypto_ml import DAY, Bars, Minutes, bars
from trader.research.crypto_swing import (
    END,
    FOUR_H,
    START,
    Run,
    buy_hold,
    c2_signal,
    daily_returns,
    donchian,
    ema_trend,
    kst_weekday,
    mix,
    simulate,
)


def bars_of(c: list[float], bar: int = DAY, t0: int = START - 3 * DAY) -> Bars:
    a = np.array(c, dtype=np.float64)
    n = len(a)
    return Bars(
        t0 + np.arange(n, dtype=np.int64) * bar,
        a.copy(),
        a.copy(),
        a.copy(),
        a.copy(),
        np.ones(n),
        np.arange(n, dtype=np.int64),
    )


def test_four_hour_and_daily_bars_start_at_kst_9am() -> None:
    n = 3 * DAY
    m = Minutes(
        START,
        np.arange(n, dtype=float) + 1,
        np.arange(n, dtype=float) + 2,
        np.arange(n, dtype=float),
        np.arange(n, dtype=float) + 1.5,
        np.ones(n),
        np.ones(n, bool),
    )
    b4, d1 = bars(m, FOUR_H), bars(m, DAY)
    assert len(b4.t) == 18 and len(d1.t) == 3
    assert ((b4.t[0] + 9 * 60) // 60) % 24 == 9  # KST 09·13·17·21·01·05시
    assert sorted({int(((t + 9 * 60) // 60) % 24) for t in b4.t.tolist()}) == [1, 5, 9, 13, 17, 21]
    assert d1.o[0] == m.o[0] and d1.c[0] == m.c[DAY - 1]


def test_trades_happen_at_the_next_bar_open_with_costs() -> None:
    # 시작 3일 전부터 일봉. 시작 전날 종가 판단(1) → 시작일 시가에 산다
    b = bars_of([100, 100, 100, 100, 110, 121])
    b.o[3] = 100.0
    sig = np.array([0, 0, 1, 1, 0, 0], dtype=float)
    r = simulate(b, sig, 10.0, start=START, end=START + 3 * DAY)
    cost = 0.0005 + 0.001
    units = 1 / (100 * (1 + cost))
    assert r.value[0] == pytest.approx(units * 100)
    assert r.value[1] == pytest.approx(units * 110)  # 시작+1일 봉: 아직 보유 (판단 sig[3]=1)
    # sig[4]=0 → 시작+2일 시가(121)에 판다
    assert r.value[2] == pytest.approx(units * 121 * (1 - cost))
    assert len(r.trades_net) == 1 and r.trades_gross[0] == pytest.approx(0.21)
    assert r.switches == 2


def test_signal_change_on_the_last_bar_is_not_used_early() -> None:
    """봉 k 의 신호는 봉 k+1 부터 — 같은 봉 종가에 쓰지 않는다."""
    b = bars_of([100, 100, 100, 100, 200])
    sig = np.array([0, 0, 0, 0, 1], dtype=float)
    r = simulate(b, sig, 10.0, start=START, end=START + 2 * DAY)
    assert r.value.tolist() == [1.0, 1.0]


def test_donchian_enters_on_breakout_and_leaves_on_breakdown() -> None:
    c = [10.0] * 25 + [12.0, 12.5, 11.0, 9.0, 9.5]
    b = bars_of(c)
    s = donchian(b, enter=20, leave=3)
    assert np.isnan(s[19]) and s[24] == 0.0
    assert s[25] == 1.0 and s[26] == 1.0 and s[27] == 1.0  # 11 은 직전 3봉 최저(10) 위
    assert s[28] == 0.0  # 9 < 직전 3봉 최저 11


def test_donchian_and_ema_do_not_look_ahead() -> None:
    rng = np.random.default_rng(0)
    c = list(100 * np.exp(np.cumsum(rng.normal(0, 0.02, 300))))
    full_d, full_e = donchian(bars_of(c)), ema_trend(bars_of(c))
    for k in (120, 200, 299):
        part = bars_of(c[: k + 1])
        assert donchian(part)[k] == full_d[k] or (np.isnan(donchian(part)[k]) and np.isnan(full_d[k]))
        assert ema_trend(part)[k] == full_e[k]


def test_c2_decides_on_sunday_and_holds_through_the_week() -> None:
    n = 60
    c = [100.0 + i for i in range(n)]
    b = bars_of(c, t0=START)  # 2019-01-01 (화)
    s = c2_signal(b)
    wd = kst_weekday(b.t)
    assert wd[0] == 1  # 화요일
    first_sun = next(k for k in range(28, n) if wd[k] == 6)
    assert np.all(np.isnan(s[:first_sun])) and s[first_sun] == 1.0
    c2 = [200.0 - i for i in range(n)]
    s2 = c2_signal(bars_of(c2, t0=START))
    assert s2[first_sun] == 0.0 and s2[first_sun + 3] == 0.0


def test_mix_costs_only_when_one_side_holds_coins() -> None:
    days = START + DAY * np.arange(1, 4, dtype=np.int64)
    a = Run(days, np.array([1.1, 1.21, 1.21]), np.array([1.0, 1.0, 1.0]), np.array([]), np.array([]), 0)
    same = mix(a, a, 10.0)
    assert same.value == pytest.approx(a.value)  # 둘 다 코인이면 옮겨도 사고팔 필요 없다
    cash = Run(days, np.ones(3), np.zeros(3), np.array([]), np.array([]), 0)
    m = mix(a, cash, 10.0)
    # 첫날: 0.55 + 0.5 = 1.05, 0.025 를 코인 → 현금으로 옮기며 비용
    assert m.value[0] == pytest.approx(1.05 - 0.025 * 0.0015)
    assert m.value[-1] < (1.1 * 1.1 * 0.5 + 0.5)


def test_buy_hold_covers_the_whole_period_daily() -> None:
    n = 2 * DAY // FOUR_H
    b = bars_of([100.0] * 10, t0=START - DAY)
    r = buy_hold(b, 10.0)
    assert r.day_end[0] == START + DAY
    assert np.all(np.diff(r.day_end) == DAY)
    assert int(r.day_end[-1]) <= END
    assert daily_returns(r)[0] == pytest.approx(1 / (1 + 0.0015) - 1)
    assert n == 12
