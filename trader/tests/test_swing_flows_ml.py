"""F-2 수급 팩터 · F-3 결합 · F-4 LightGBM 검증 코드 — 정의·미래 정보 없음·판정 (네트워크·DB 없이, 가짜 일봉)."""

from __future__ import annotations

import csv
import math
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest

from trader.swing import ml
from trader.swing.combo import TopStats, combo_score, rank_z, top_n_run
from trader.swing.costs import LabelParams
from trader.swing.daily import Daily
from trader.swing.factors import Cross, Period, factor_values, periods
from trader.swing.flows import (
    FLOW_FACTORS,
    combo_markdown,
    flow_values,
    read_flows,
    run_flows,
)

P = LabelParams(
    commission_buy=Decimal("0.00015"),
    commission_sell=Decimal("0.00015"),
    sell_tax=Decimal("0.002"),
    slippage_bps=Decimal("10"),
)


def weekdays(start: date, end: date) -> np.ndarray:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(int(d.strftime("%Y%m%d")))
        d += timedelta(days=1)
    return np.array(out, dtype=np.int32)


def stock(symbol: str, days: np.ndarray, close: np.ndarray, volume: float = 1000.0) -> Daily:
    o = np.concatenate([[close[0]], close[:-1]])
    return Daily(
        symbol,
        days,
        o,
        np.maximum(o, close),
        np.minimum(o, close),
        close.astype(np.float64),
        np.full(len(days), volume),
    )


def write_flows(root: Path, symbol: str, days: np.ndarray, for_net: np.ndarray, hold: np.ndarray) -> None:
    (root / "investors").mkdir(parents=True, exist_ok=True)
    (root / "short").mkdir(parents=True, exist_ok=True)
    with (root / "investors" / f"{symbol}.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "date",
                "ind_buy",
                "ind_sell",
                "ind_net",
                "for_buy",
                "for_sell",
                "for_net",
                "inst_buy",
                "inst_sell",
                "inst_net",
                "oth_net",
                "hold_qty",
                "hold_limit",
                "hold_rate",
            ]
        )
        for d, fn, h in zip(days.tolist(), for_net.tolist(), hold.tolist(), strict=True):
            s = str(d)
            w.writerow(
                [
                    f"{s[:4]}-{s[4:6]}-{s[6:]}",
                    "",
                    "",
                    str(-fn),
                    "",
                    "",
                    str(fn),
                    "",
                    "",
                    "3",
                    "",
                    "",
                    "",
                    str(h),
                ]
            )
    with (root / "short" / f"{symbol}.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "volume", "amount", "volume_rate", "amount_rate"])
        for d in days.tolist():
            s = str(d)
            w.writerow([f"{s[:4]}-{s[4:6]}-{s[6:]}", "1", "500", "", ""])


# ---------------------------------------------------------------- F-2 정의


def test_flow_factor_definitions(tmp_path: Path) -> None:
    days = weekdays(date(2019, 1, 1), date(2019, 12, 31))
    close = np.linspace(100, 200, len(days))
    d = stock("A", days, close, volume=1000)
    fn = np.arange(len(days), dtype=np.float64)
    hold = np.linspace(0.1, 0.4, len(days))
    write_flows(tmp_path, "A", days, fn, hold)
    v = flow_values(d, read_flows(tmp_path, "A"))
    i = 150
    tv = (close[i - 19 : i + 1] * 1000).sum()
    assert v["for_flow"][i] == pytest.approx((fn[i - 19 : i + 1] * close[i - 19 : i + 1]).sum() / tv)
    assert v["ind_contra"][i] == pytest.approx(v["for_flow"][i])  # 개인 = −외국인, 부호를 뒤집는다
    assert v["inst_flow"][i] == pytest.approx((3 * close[i - 19 : i + 1]).sum() / tv)
    assert v["hold_chg"][i] == pytest.approx(hold[i] - hold[i - 60])
    assert v["short_ratio"][i] == pytest.approx(-(500 * 20) / tv)
    assert math.isnan(v["for_flow"][18]) and math.isfinite(v["for_flow"][19])
    assert math.isnan(v["hold_chg"][59]) and math.isfinite(v["hold_chg"][60])


def test_flow_values_do_not_use_later_days_and_gaps_are_nan(tmp_path: Path) -> None:
    days = weekdays(date(2019, 1, 1), date(2019, 12, 31))
    rng = np.random.default_rng(3)
    close = 1000 * np.cumprod(1 + rng.normal(0, 0.02, len(days)))
    fn = rng.normal(0, 100, len(days))
    hold = rng.uniform(0.1, 0.5, len(days))
    write_flows(tmp_path / "a", "A", days, fn, hold)
    base = flow_values(stock("A", days, close), read_flows(tmp_path / "a", "A"))
    cut = 200
    fn2, hold2, close2 = fn.copy(), hold.copy(), close.copy()
    fn2[cut + 1 :] *= 5
    hold2[cut + 1 :] = 0.9
    close2[cut + 1 :] *= 2
    write_flows(tmp_path / "b", "A", days, fn2, hold2)
    later = flow_values(stock("A", days, close2), read_flows(tmp_path / "b", "A"))
    for f in FLOW_FACTORS:
        np.testing.assert_array_equal(base[f][: cut + 1], later[f][: cut + 1])
    # 하루 빠지면 그날을 포함한 20일 창은 값이 없다
    gap = read_flows(tmp_path / "a", "A")
    del gap["for"][int(days[100])]
    g = flow_values(stock("A", days, close), gap)
    assert np.isnan(g["for_flow"][100:120]).all() and math.isfinite(g["for_flow"][120])


def test_missing_flow_file_is_all_nan(tmp_path: Path) -> None:
    days = weekdays(date(2019, 1, 1), date(2019, 6, 30))
    v = flow_values(stock("A", days, np.full(len(days), 100.0)), read_flows(tmp_path, "A"))
    assert all(np.isnan(v[f]).all() for f in FLOW_FACTORS)


# ---------------------------------------------------------------- F-3 결합·상위 N


def cross(symbols: list[str], values: dict[str, list[float]], ret: list[float]) -> Cross:
    return Cross(symbols, {k: np.array(v) for k, v in values.items()}, np.array(ret))


def test_rank_z_and_combo_needs_every_factor() -> None:
    z = rank_z(np.array([3.0, np.nan, 1.0, 2.0]))
    assert math.isnan(z[1]) and z[0] > z[3] > z[2]
    assert np.nanmean(z) == pytest.approx(0) and np.nanstd(z) == pytest.approx(1)
    tie = rank_z(np.array([1.0, 1.0, 2.0]))
    assert tie[0] == tie[1] < tie[2]
    cs = cross(["A", "B", "C"], {"x": [1, 2, 3], "y": [3, 2, 1]}, [0, 0, 0])
    np.testing.assert_allclose(combo_score(cs, ["x", "y"]), 0, atol=1e-12)  # 순위가 반대라 모두 0
    cs = cross(["A", "B", "C"], {"x": [1, 2, 3], "y": [3, np.nan, 1]}, [0, 0, 0])
    sc = combo_score(cs, ["x", "y"])
    assert math.isnan(sc[1]) and math.isfinite(sc[0]) and math.isfinite(sc[2])


def test_top_n_picks_highest_scores_and_counts_costs() -> None:
    cs = cross(["A", "B", "C", "D"], {}, [0.10, 0.20, -0.10, 0.05])
    run = top_n_run(
        [cs, cs], [np.array([4.0, 3.0, np.nan, 3.0]), np.array([4.0, 3.0, np.nan, 3.0])], P, (10.0,), n=2
    )
    assert run.members[0] == ["A", "B"]  # B·D 동점 → 코드 순
    assert run.buys[0] == pytest.approx(1.0)
    assert run.buys[1] < 0.1  # 같은 종목이면 비중 차이만큼만 산다
    gross = (0.10 + 0.20) / 2
    assert run.net["10"][0] < gross
    empty = top_n_run([cs], [np.full(4, np.nan)], P, (10.0,))
    assert empty.members[0] == [] and empty.net["10"][0] == 0.0


def test_etf_rule_needs_both_cagr_and_sharpe() -> None:
    def st(c: float, s: float) -> TopStats:
        return TopStats("x", 12, 1, 2, {"20": c}, {"20": s}, -0.1, 0.05, 0.5, -0.2, 0.2, "20")

    assert st(0.06, 0.6).passed
    assert not st(0.06, 0.4).passed and not st(0.04, 0.6).passed


# ---------------------------------------------------------------- 실행 (가짜 데이터)


def universe(tmp_path: Path, n: int = 30) -> tuple[list[Daily], Daily, Path]:
    days = weekdays(date(2017, 1, 2), date(2024, 6, 28))
    flow_days = days[days >= 20190401]
    rng = np.random.default_rng(11)
    series = []
    for k in range(n):
        drift = 0.0004 * (k % 5 - 2)
        close = 1000 * np.cumprod(1 + rng.normal(drift, 0.01 + 0.002 * (k % 7), len(days)))
        sym = f"{k:06d}"
        series.append(stock(sym, days, close, volume=1000 + 50 * k))
        write_flows(
            tmp_path,
            sym,
            flow_days,
            rng.normal(drift * 1e6, 50, len(flow_days)),
            rng.uniform(0.1, 0.5, len(flow_days)),
        )
    etf = stock("069500", days, 1000 * np.cumprod(1 + rng.normal(0.0002, 0.01, len(days))))
    return series, etf, tmp_path


def test_run_flows_end_to_end(tmp_path: Path) -> None:
    series, etf, flow_dir = universe(tmp_path)
    f2, combo = run_flows(series, etf, flow_dir, P, slips=(10.0, 20.0), universe_top=300)
    assert f2.names == FLOW_FACTORS
    assert f2.periods[0].rebalance >= 20190701
    assert combo.names[0] == "low_vol"
    assert [s.name for s in combo.segments][1:] == ["앞 (2023-01 전)", "뒤 (2023-01~)"]
    assert combo.reference[0].first < 20190101  # 참고는 2003~ (가짜 데이터에선 기록 1년 뒤부터)
    text = combo_markdown(combo)
    assert "F-3 단순 결합" in text and "판정" in text


def test_ml_trains_only_on_finished_months() -> None:
    days = weekdays(date(2015, 1, 1), date(2018, 12, 31))
    ps = periods(days, 20150101)
    k = next(i for i, p in enumerate(ps) if p.rebalance >= 20170101)
    train = ml.train_months(ps, k, 20150101)
    assert train and max(train) == k - 2  # 바로 전 달은 보유가 예측일 뒤에 끝난다
    assert all(ps[i].exit <= ps[k].rebalance for i in train)


def test_pct_rank() -> None:
    r = ml.pct_rank(np.array([5.0, np.nan, 1.0, 3.0]))
    assert r[2] == 0.0 and r[3] == 0.5 and r[0] == 1.0 and math.isnan(r[1])


def test_run_model_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(ml.PARAMS, "min_data_in_leaf", 20)
    monkeypatch.setattr(ml, "ROUNDS", 20)
    series, etf, flow_dir = universe(tmp_path)
    stocks = ml.ml_stocks(series, flow_dir)
    from trader.swing.factors import calendar

    ps = periods(calendar(stocks), 20030101)
    spec = ml.ModelSpec("B", "B", ml.PRICE_FEATURES + ml.FLOW_FEATURES, 20190701, 2021)
    r = ml.run_model(
        spec, stocks, ps, factor_values(etf), P, (10.0, 20.0), holdout=20231001, universe_top=300
    )
    assert r.wf_months > 0 and math.isfinite(r.ic_mean)
    assert set(r.ic_by_year) == {"2021", "2022", "2023"}
    assert r.holdout.first >= 20231001 and r.wf_top.last < 20231001
    assert sum(r.importance.values()) == pytest.approx(1.0)
    assert "F-4" in ml.report_markdown([r], P, (10.0, 20.0))


def test_period_type_is_shared() -> None:
    assert Period(1, 2, 3).exit == 3
