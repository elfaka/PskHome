"""스윙 백테스트 (`trader swing backtest`) — 일봉 정리·청산 규칙·미래 정보·기간 나누기·고르기. 네트워크·DB 없이."""

from __future__ import annotations

import csv
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest

from trader.swing.backtest import (
    ALL,
    Index,
    Trades,
    _non_overlapping,
    build_trades,
    conditions,
    load_series,
    pick,
    run,
    save,
    split_periods,
)
from trader.swing.costs import STOP, TAKE, TIMEOUT, LabelParams
from trader.swing.daily import Daily, clean, indicators, read_daily
from trader.swing.exits import ExitRule, outcomes

P = LabelParams(
    commission_buy=Decimal("0.00015"),
    commission_sell=Decimal("0.00015"),
    sell_tax=Decimal("0.0020"),
    slippage_bps=Decimal("10"),
)


def daily(
    rows: list[tuple[float, float, float, float]], *, start: int = 20200101, volume: float = 100
) -> Daily:
    """(시가, 고가, 저가, 종가) 줄 → 일봉 (날짜는 하루씩)."""
    a = np.array(rows, dtype=np.float64)
    d0 = date(start // 10000, start // 100 % 100, start % 100)
    dates = np.array(
        [int((d0 + timedelta(days=i)).strftime("%Y%m%d")) for i in range(len(rows))], dtype=np.int32
    )
    return Daily("T", dates, a[:, 0], a[:, 1], a[:, 2], a[:, 3], np.full(len(rows), volume))


# ── 청산 규칙 ────────────────────────────────────────────────────────────────


def test_exit_rules_stop_take_gap_and_timeout() -> None:
    atr = np.full(10, 100.0)
    # 판단일 0 → 1일 시가 10000 매수, 손절 2·목표 4 ATR → 손절 9800, 목표 10400
    d = daily(
        [
            (10000, 10000, 10000, 10000),
            (10000, 10100, 9900, 10050),  # 매수일: 아무것도 안 닿음
            (10050, 10450, 9750, 10000),  # 같은 날 둘 다 → 손절 9800
            (10000, 10000, 10000, 10000),
        ]
    )
    oc = outcomes(d, atr[:4], ExitRule(3, 2.0, 4.0))
    assert oc.entry[0] == 10000 and oc.cls[0] == STOP and oc.exit[0] == 9800 and oc.exit_idx[0] == 2

    # 다음 날 시가가 목표 위로 열리면 그 시가에 판다 (목표가보다 높게)
    d = daily([(10000,) * 4, (10000, 10100, 9900, 10000), (10600, 10700, 10500, 10650), (10000,) * 4])
    oc = outcomes(d, atr[:4], ExitRule(3, 2.0, 4.0))
    assert oc.cls[0] == TAKE and oc.exit[0] == 10600

    # 시가가 손절 아래로 열리면 그 시가 (손절가보다 낮게)
    d = daily([(10000,) * 4, (10000, 10100, 9900, 10000), (9500, 9600, 9400, 9550), (10000,) * 4])
    oc = outcomes(d, atr[:4], ExitRule(3, 2.0, 4.0))
    assert oc.cls[0] == STOP and oc.exit[0] == 9500

    # 아무것도 안 닿으면 마지막 보유일 종가, 보유일만 쓰는 규칙은 손절·목표를 보지 않는다
    d = daily(
        [(10000,) * 4, (10000, 10100, 9900, 10010), (10010, 10100, 9000, 10020), (10020, 10100, 9950, 10030)]
    )
    assert outcomes(d, atr[:4], ExitRule(3, 2.0, 4.0)).cls[0] == STOP  # 9000 에 닿음
    oc = outcomes(d, atr[:4], ExitRule(3))
    assert oc.cls[0] == TIMEOUT and oc.exit[0] == 10030 and oc.exit_idx[0] == 3
    # 보유일만큼 미래가 없는 판단일은 살 수 없다
    assert (oc.cls[1:] == -1).all()


def test_levels_round_like_the_risk_manager() -> None:
    d = daily([(10000,) * 4, (10001, 20000, 1, 10000), (10000,) * 4])
    oc = outcomes(d, np.array([33.3, 33.3, 33.3]), ExitRule(1, 1.5, 3.0))
    # 매수일 고가·저가가 모두 닿으므로 손절 — 손절가는 10001 − 49.95 = 9951.05 → 올림 9952
    assert oc.cls[0] == STOP and oc.exit[0] == 9952


# ── 일봉 정리·지표 ───────────────────────────────────────────────────────────


def test_clean_clips_price_limits_and_drops_halted_days() -> None:
    d = daily([(1000,) * 4, (1000, 1010, 500, 990), (990,) * 4, (1000, 1010, 980, 1000)], start=20260101)
    d = Daily(d.symbol, d.date, d.open, d.high, d.low, d.close, np.array([10, 10, 0, 10], dtype=np.float64))
    c = clean(d)
    assert c.clipped == 1 and c.low[1] == 700  # 하한가(−30%) 아래 저가는 잘라 쓴다
    assert c.halted == 1 and len(c) == 3 and 20260103 not in c.date.tolist()
    old = clean(daily([(1000,) * 4, (1000, 1300, 800, 1000)], start=20140101))
    assert old.high[1] == 1150 and old.low[1] == 850  # 2015-06-15 전에는 ±15%


def test_indicators_and_conditions_use_only_the_past() -> None:
    rng = np.random.default_rng(1)
    c = 10000 * np.cumprod(1 + rng.normal(0, 0.02, 200))
    rows = [(x * 0.999, x * 1.01, x * 0.99, x) for x in c]
    a, b = (
        daily(rows),
        daily(rows[:150] + [(x * 2, x * 3, x, x * 2) for x in c[150:]]),
    )  # 150일부터 미래가 다르다
    ia, ib = indicators(a), indicators(b)
    up = np.ones(200, dtype=bool)
    ca, cb = conditions(ia, a.close, up), conditions(ib, b.close, up)
    for f in ("atr", "sma20", "sma60", "ret5", "ret20", "high20", "vol_ratio", "rsi"):
        np.testing.assert_array_equal(getattr(ia, f)[:150], getattr(ib, f)[:150])
    for name in ca:
        np.testing.assert_array_equal(ca[name][:150], cb[name][:150])
    assert np.isnan(ia.atr[13]) and np.isfinite(ia.atr[14])


def test_no_rebuy_while_holding() -> None:
    exit_idx = np.array([3, 4, 5, 6, 9, 9, 9, 9, 9, 12], dtype=np.int64)
    # 0 에 사면 3 에 청산 → 3 부터 다시 판단 가능
    assert _non_overlapping(np.array([0, 1, 2, 3, 4, 5, 6, 9]), exit_idx) == [0, 3, 6, 9]


# ── 기간·고르기·보고서 ───────────────────────────────────────────────────────


def market(n: int, start: int = 20140101) -> Index:
    d0 = date(start // 10000, start // 100 % 100, start % 100)
    dates = np.array([int((d0 + timedelta(days=i)).strftime("%Y%m%d")) for i in range(n)], dtype=np.int32)
    close = np.full(n, 2000.0)
    return Index(dates, close.copy(), close, np.ones(n, dtype=bool))


def test_periods_keep_seen_days_out_and_holdout_after_dev() -> None:
    idx = market(4000)
    per = split_periods(idx.date, start=20140701, exclude_from=20230101, holdout_frac=0.15)
    assert 20140701 < per.holdout_start < per.exclude_from == 20230101
    with pytest.raises(ValueError):
        split_periods(idx.date, start=20220901, exclude_from=20230101, holdout_frac=0.15)


def fake_trades(n_per: int = 300) -> Trades:
    """설정 3개: 0 = 기준선(조건 없음), 1 = 10bp 에서만 코스피를 이김, 2 = 20bp 에서도 이김."""
    rule = ExitRule(5)
    settings = [(ALL, rule), ("A", rule), ("B", rule)]
    gross = {0: -0.0043, 1: 0.0010, 2: 0.0040}  # 비용 차감 뒤 순수익 (왕복 비용 ≈ 10bp 0.43% · 20bp 0.63%)
    setting = np.repeat(np.arange(3), n_per).astype(np.int32)
    entry = np.full(len(setting), 10000.0)
    exit_ = entry * (1 + 0.0043 + np.array([gross[int(k)] for k in setting]))
    dates = np.tile(np.array([20150105 + (i % 20) for i in range(n_per)], dtype=np.int32), 3)
    return Trades(
        settings=settings,
        setting=setting,
        sym=np.zeros(len(setting), dtype=np.int16),
        signal_date=dates - 1,
        entry_date=dates,
        exit_date=dates + 5,
        entry=entry,
        exit=exit_,
        cls=np.full(len(setting), TIMEOUT, dtype=np.int8),
        days=np.full(len(setting), 5, dtype=np.int16),
        index_ret=np.zeros(len(setting)),
        symbols=["T"],
    )


def test_pick_requires_beating_the_index_at_stress_slippage() -> None:
    t = fake_trades()
    all_rows = np.ones(len(t), dtype=bool)
    chosen, fallback = pick(t, all_rows, P, (10, 20), min_trades=100)
    assert chosen == 2 and fallback == 2
    no_b = t.setting != 2
    chosen, fallback = pick(t, no_b, P, (10, 20), min_trades=100)
    assert chosen is None and fallback == 1  # A 는 20bp 에서 코스피에 진다 → 후보 아님 (참고로만)
    assert pick(t, all_rows, P, (10, 20), min_trades=1000) == (None, None)  # 거래가 모자라면 고르지 않는다


def write_csv(path: Path, d: Daily) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time", "open", "high", "low", "close", "volume"])
        for i in range(len(d)):
            y, m, dd = d.date[i] // 10000, d.date[i] // 100 % 100, d.date[i] % 100
            w.writerow(
                [
                    f"{y:04d}-{m:02d}-{dd:02d}T00:00:00.000+09:00",
                    d.open[i],
                    d.high[i],
                    d.low[i],
                    d.close[i],
                    d.volume[i],
                ]
            )


def test_run_end_to_end_on_files(tmp_path: Path) -> None:
    rng = np.random.default_rng(3)
    n = 1500
    for sym in ("AAA", "BBB"):
        c = 10000 * np.cumprod(1 + rng.normal(0.0003, 0.02, n))
        o = np.concatenate([[c[0]], c[:-1]]) * (1 + rng.normal(0, 0.003, n))
        d = Daily(
            sym, market(n).date, o, np.maximum(o, c) * 1.01, np.minimum(o, c) * 0.99, c, np.full(n, 1000.0)
        )
        write_csv(tmp_path / "stocks" / f"{sym}.csv", d)
    k = 2000 * np.cumprod(1 + rng.normal(0.0002, 0.01, n))
    write_csv(
        tmp_path / "index" / "KOSPI.csv",
        Daily("KOSPI", market(n).date, k, k * 1.005, k * 0.995, k, np.full(n, 1.0)),
    )
    series, index = load_series(tmp_path, [])
    assert [s.symbol for s in series] == ["AAA", "BBB"]
    assert read_daily(tmp_path / "stocks" / "AAA.csv").date[0] == 20140101

    r = run(series, index, P, start=20140301, exclude_from=20171201, min_trades=20)
    per, t = r.periods, r.trades
    dev, hold, seen = per.dev(t), per.holdout(t), per.seen(t)
    assert dev.any() and hold.any() and seen.any()
    # 개발 구간 거래는 최종 확인 구간 전에 끝나고, 최종 확인은 이미 본 기간 전에 끝난다
    assert t.exit_date[dev].max() < per.holdout_start <= t.entry_date[hold].min()
    assert t.exit_date[hold].max() < per.exclude_from <= t.entry_date[seen].min()
    assert len(t.settings) == 4 * 4 * 10
    # walk-forward 는 해마다 그 전 해까지 청산된 거래로만 고른다
    assert [w.year for w in r.wf] == list(range(2016, per.holdout_start // 10000 + 1))

    d = save(tmp_path / "out", r)
    report = (d / "report.md").read_text(encoding="utf-8")
    assert "## 결론" in report and "walk-forward" in report and "코스피 대비" in report
    assert (d / "result.json").exists()


def test_build_trades_skips_days_without_index() -> None:
    d = daily([(10000.0 + i, 10100.0 + i, 9900.0 + i, 10000.0 + i) for i in range(40)])
    idx = market(10, start=20200101)  # 지수는 처음 10일만
    t = build_trades([d], idx, start=20200101, rules=[ExitRule(3)])
    a = t.setting == t.settings.index((ALL, ExitRule(3)))
    assert np.isfinite(t.index_ret[a][:2]).all() and np.isnan(t.index_ret[a][-1])


def test_liquidity_top_uses_trading_value_known_on_that_day() -> None:
    from trader.swing.backtest import liquidity_top

    n = 100

    def stock(name: str, vols: np.ndarray) -> Daily:
        d = daily([(1000.0,) * 4] * n)
        return Daily(name, d.date, d.open, d.high, d.low, d.close, vols.astype(np.float64))

    a = stock("A", np.full(n, 100))
    b = stock("B", np.concatenate([np.full(70, 10), np.full(30, 10_000)]))  # 70일째부터 거래가 많아진다
    top = liquidity_top([a, b], 1)
    assert not top[0][:59].any() and not top[1][:59].any()  # 60일 평균이 생기기 전에는 아무도 대상이 아니다
    assert top[0][59:70].all() and not top[1][59:70].any()
    assert top[1][-1] and not top[0][-1]
    # 날마다 정확히 1종목
    assert ((top[0].astype(int) + top[1].astype(int))[59:] == 1).all()
    # 미래 거래량이 달라져도 그 전 날의 대상은 같다
    b2 = stock("B", np.full(n, 10))
    top2 = liquidity_top([a, b2], 1)
    np.testing.assert_array_equal(top[0][:70], top2[0][:70])
    assert all(m.all() for m in liquidity_top([a, b], 0))
