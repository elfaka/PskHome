"""ML-2 — 라벨 규칙, 특징(미래 정보 없음), 학습 데이터, 배수 비교·walk-forward·최종 확인 (네트워크·DB 없이)."""

from __future__ import annotations

import csv
import hashlib
import json
import random
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest

from trader.clock import KST
from trader.domain import Bar
from trader.indicators import IndicatorBook
from trader.ml.collect import COLUMNS, file_for
from trader.ml.dataset import Dataset, build_dataset, read_bars
from trader.ml.features import FEATURES, AtrTrack, FeatureBuilder, IndexTrack
from trader.ml.labels import STOP, TAKE, TIMEOUT, DayArrays, LabelParams, can_enter, label, levels, scan

P = LabelParams(
    commission_buy=Decimal("0.00015"),
    commission_sell=Decimal("0.00015"),
    sell_tax=Decimal("0.002"),
    slippage_bps=Decimal("10"),
)
DAY = datetime(2026, 11, 27, 9, 0, tzinfo=KST)
COMBOS = [(Decimal(s), Decimal(t)) for s in ("1.0", "1.5", "2.0") for t in ("2", "3", "4")]


def bar(minute: int, o: int, h: int, lo: int, c: int, *, day: datetime = DAY, vol: int = 100) -> Bar:
    p = [Decimal(x) for x in (o, h, lo, c)]
    return Bar("005930", 60, day + timedelta(minutes=minute), *p, Decimal(vol))


def with_(p: LabelParams, **kw: object) -> LabelParams:
    return LabelParams(**{**{k: getattr(p, k) for k in p.__dataclass_fields__}, **kw})  # type: ignore[arg-type]


# ── 라벨 ─────────────────────────────────────────────────────────────────────


def test_label_take_first_with_costs() -> None:
    day = [bar(0, 100, 100, 100, 100), bar(1, 1000, 1001, 999, 1000), bar(2, 1000, 1031, 1000, 1030)]
    # ATR 10: 손절 1000-15=985, 목표 1000+30=1030
    out = label(day, 1, Decimal(10), P)
    assert out is not None and out.exit == "take" and out.cls == TAKE and out.win
    assert (out.stop, out.take, out.raw_exit) == (Decimal(985), Decimal(1030), Decimal(1030))
    s = Decimal("0.001")
    entry = Decimal(1000) * (1 + s) * Decimal("1.00015")
    got = Decimal(1030) * (1 - s) * (1 - Decimal("0.00215"))
    assert out.net_ret == pytest.approx(float(got / entry - 1))


def test_label_both_in_one_bar_counts_as_stop() -> None:
    day = [bar(0, 1000, 1000, 1000, 1000), bar(1, 1000, 1040, 980, 1000)]
    out = label(day, 1, Decimal(10), P)
    assert out is not None and out.exit == "stop" and out.cls == STOP and out.net_ret < 0


def test_label_gap_beyond_stop_sells_at_open() -> None:
    day = [bar(0, 1000, 1000, 1000, 1000), bar(1, 1000, 1002, 998, 1000), bar(2, 970, 975, 960, 970)]
    out = label(day, 1, Decimal(10), P)
    assert out is not None and out.exit == "stop" and out.raw_exit == Decimal(970)


def test_label_timeout_at_eod_and_entry_window() -> None:
    late = DAY.replace(hour=15, minute=13)
    day = [bar(0, 1000, 1000, 1000, 1000, day=late), bar(1, 1000, 1001, 999, 1000, day=late)]
    day.append(bar(2, 1003, 1004, 1002, 1003, day=late))  # 15:15 봉 → 그 시가에 판다
    out = label(day, 1, Decimal(10), P)
    assert out is not None and out.exit == "timeout" and out.cls == TIMEOUT and out.raw_exit == Decimal(1003)
    assert label(day, 2, Decimal(10), P) is None  # 15:15 에 사는 판단은 없다
    assert label(day, 1, Decimal(0), P) is None
    # 장 초반 09:00~09:10 제외, 15:00 신규 매수 마감
    assert not can_enter(DAY.replace(minute=5), P)
    assert can_enter(DAY.replace(minute=10), P)
    assert can_enter(DAY.replace(hour=14, minute=59), P) and not can_enter(DAY.replace(hour=15), P)


def test_fast_scan_matches_the_reference_label() -> None:
    """빠른 정수 계산(scan)과 Decimal 기준 구현(label)이 모든 경우에 같다."""
    rnd = random.Random(11)
    checked = 0
    for _ in range(60):
        price, day = 10000, []
        start_min = rnd.choice([0, 200, 330])
        for m in range(start_min, 380):
            o = price
            price = max(100, price + rnd.choice([-60, -30, -10, 0, 10, 30, 60]))
            gap = rnd.choice([0, 0, 0, -120, 120])
            o, price = o + gap, price + gap
            day.append(
                bar(m, o, max(o, price) + rnd.randint(0, 40), min(o, price) - rnd.randint(0, 40), price)
            )
        arrays = DayArrays.of(day, P)
        assert arrays is not None
        for start in range(1, len(day), 7):
            atr = Decimal(rnd.randint(5, 80))
            for sm, tm in COMBOS:
                q = with_(P, atr_stop_mult=sm, atr_take_mult=tm)
                ref = label(day, start, atr, q)
                if ref is None:
                    continue
                stop, take = levels(day[start].open, atr, sm, tm)
                assert scan(arrays, start, int(stop), int(take)) == (ref.cls, int(ref.raw_exit))
                checked += 1
    assert checked > 1000


# ── 특징 ─────────────────────────────────────────────────────────────────────


def test_features_have_a_fixed_order_and_reset_daily() -> None:
    fb, book = FeatureBuilder(), IndicatorBook()
    prev_day = DAY - timedelta(days=1)
    for i in range(3):
        b0 = bar(i, 100, 100, 100, 100 + i, day=prev_day)
        fb.update(b0, book.add(b0))
    b = bar(0, 110, 112, 108, 111)
    v = dict(zip(FEATURES, fb.update(b, book.add(b)), strict=True))
    assert v["ret_1"] is None  # 날이 바뀌면 오늘 안에서만
    assert v["gap_open"] == pytest.approx(110 / 102 - 1)
    assert v["day_ret"] == pytest.approx(111 / 110 - 1)
    assert v["range_pos"] == pytest.approx((111 - 108) / 4)
    assert v["minutes"] == 0.0
    assert v["kospi_ret_5"] is None


def test_index_feature_uses_only_earlier_bars() -> None:
    track = IndexTrack()
    for i in range(20):
        track.add(Bar("KOSPI", 60, DAY + timedelta(minutes=i), *(Decimal(2500 + i),) * 4, Decimal(1)))
    ret5_at_10 = track.at(DAY + timedelta(minutes=10))[0]
    assert ret5_at_10 == pytest.approx(2509 / 2504 - 1)  # 09:09 봉까지 (09:10 봉은 아직 안 쓴다)
    assert track.at(DAY) == (None, None, None)  # 그날 앞선 봉이 없다
    assert track.at(DAY + timedelta(days=1)) == (None, None, None)  # 다른 날


def test_atr15_uses_only_finished_15_minute_buckets() -> None:
    track = AtrTrack(15, period=2)
    # 첫 묶음 09:00~09:14: 고가 110 · 저가 100 → TR 10
    for m in range(15):
        assert track.add(bar(m, 105, 110 if m == 3 else 106, 100 if m == 7 else 104, 105)) is None
    # 둘째 묶음 09:15~09:29: 고가 130 · 저가 120, 직전 종가 105 → TR 25. 묶음이 끝나기 전에는 반영하지 않는다
    for m in range(15, 29):
        assert track.add(bar(m, 125, 130, 120, 125)) is None
    assert track.add(bar(29, 125, 130, 120, 125)) == Decimal("17.5")  # (10 + 25) / 2
    # 마지막 분 봉이 빠진 묶음은 다음 묶음 첫 봉에서 닫는다
    for m in range(30, 44):
        track.add(bar(m, 125, 127, 123, 125))
    assert track.value == Decimal("17.5")
    track.add(bar(45, 125, 126, 124, 125))
    assert track.value == (Decimal("17.5") + Decimal(4)) / 2  # 셋째 묶음 TR = 127 - 123


# ── 학습 데이터 ──────────────────────────────────────────────────────────────


def write_minutes(path: Path, days: list[date], seed: int, *, nxt: bool = True) -> None:
    rnd = random.Random(seed)
    price = 50000
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        for d in days:
            if nxt:  # 프리마켓 봉 — 버려져야 한다
                w.writerow([datetime.combine(d, time(8, 30), KST).isoformat(), 1, 1, 1, 1, 1])
            for m in range(380):
                t = datetime.combine(d, time(9, 0), KST) + timedelta(minutes=m)
                o = price
                price = max(1000, price + rnd.choice([-100, -50, 0, 50, 100]))
                hi, lo = max(o, price) + 50, min(o, price) - 50
                w.writerow([t.isoformat(), o, hi, lo, price, rnd.randint(100, 1000)])


def trading_days(n: int) -> list[date]:
    out, d = [], date(2026, 6, 1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def test_read_bars_keeps_regular_session_only(tmp_path: Path) -> None:
    path = file_for(tmp_path, "005930", index=False)
    write_minutes(path, trading_days(2), 1)
    bars = read_bars(path, "005930")
    assert len(bars) == 2 * 380
    assert all(time(9) <= b.start_ts.astimezone(KST).time() < time(15, 20) for b in bars)


def test_dataset_rows_do_not_change_when_the_future_changes(tmp_path: Path) -> None:
    """특징·라벨에 미래 정보가 없으면, 뒷날 데이터를 바꿔도 앞날 행은 그대로다."""
    days = trading_days(6)
    a, b = tmp_path / "a", tmp_path / "b"
    write_minutes(file_for(a, "005930", index=False), days, 3)
    write_minutes(file_for(b, "005930", index=False), days, 3)
    path_b = file_for(b, "005930", index=False)
    rows = path_b.read_text(encoding="utf-8").splitlines()
    last = days[-1].isoformat()
    changed = 0
    for i, r in enumerate(rows):
        if r.startswith(last):
            t, o, h, lo, c, v = r.split(",")
            rows[i] = ",".join([t, o, str(int(h) + 3000), lo, str(int(c) + 2000), v])
            changed += 1
    assert changed > 300
    path_b.write_text("\n".join(rows) + "\n", encoding="utf-8")

    da = build_dataset(a, ["005930"], P, combos=COMBOS, stride=3)
    db = build_dataset(b, ["005930"], P, combos=COMBOS, stride=3)
    cutoff = int(days[-2].strftime("%Y%m%d"))
    ma, mb = da.day <= cutoff, db.day <= cutoff
    assert ma.sum() > 100 and ma.sum() == mb.sum()
    np.testing.assert_array_equal(da.X[ma], db.X[mb])
    np.testing.assert_array_equal(da.cls[ma], db.cls[mb])
    np.testing.assert_array_equal(da.exit[ma], db.exit[mb])
    # 바꾼 날의 행은 실제로 달라졌다 (시험이 헛돌지 않는다)
    assert not np.array_equal(da.X[~ma], db.X[~mb], equal_nan=True)
    # 라벨은 조합마다 세 가지, 장 초반(09:10 전) 판단은 없다
    assert da.cls.shape == (len(da), 9) and set(np.unique(da.cls)) <= {-1, STOP, TAKE, TIMEOUT}
    minutes = (da.ts // 60 + 9 * 60) % (24 * 60)  # KST 분
    assert minutes.min() >= 9 * 60 + 10
    assert da.X.shape[1] == len(FEATURES)


def test_dataset_save_and_load(tmp_path: Path) -> None:
    write_minutes(file_for(tmp_path, "005930", index=False), trading_days(2), 5)
    ds = build_dataset(tmp_path, ["005930", "000660"], P, combos=COMBOS[:2], stride=7)  # 000660 없음 → 건너뜀
    ds.save(tmp_path / "ds.npz")
    back = Dataset.load(tmp_path / "ds.npz")
    np.testing.assert_array_equal(back.X, ds.X)
    np.testing.assert_array_equal(back.cls, ds.cls)
    assert back.symbols == ["005930", "000660"] and back.combos == COMBOS[:2]


def test_dataset_with_15_minute_atr(tmp_path: Path) -> None:
    write_minutes(file_for(tmp_path, "005930", index=False), trading_days(3), 9)
    d1 = build_dataset(tmp_path, ["005930"], P, stride=5)
    d15 = build_dataset(tmp_path, ["005930"], with_(P, atr_minutes=15), stride=5)
    # 15분봉 ATR 14개가 쌓이려면 3시간 반이 걸린다 → 첫날 오전에는 표본이 없다
    assert 0 < len(d15) < len(d1)
    assert not np.isnan(d15.X[:, FEATURES.index("atr15_pct")]).all()


# ── 배수 비교·walk-forward·최종 확인 ─────────────────────────────────────────


def synthetic(n_days: int = 80, per_day: int = 100, seed: int = 0, *, edge: float = 0.012) -> Dataset:
    """첫 특징이 클수록 목표 도달이 많은 데이터. 조합 2개 (둘째는 신호가 없다)."""
    rng = np.random.default_rng(seed)
    n = n_days * per_day
    X = rng.normal(size=(n, len(FEATURES))).astype(np.float32)
    # 조합 0 (손절 1.5 · 목표 3) 의 손절·목표 폭과 맞는 ATR 비율 — 기대 순수익 점수가 쓴다
    X[:, FEATURES.index("atr_pct")] = X[:, FEATURES.index("atr15_pct")] = edge / 3
    p_take = 1 / (1 + np.exp(-2.5 * X[:, 0]))
    u = rng.random(n)
    good = np.where(u < p_take * 0.8, TAKE, np.where(u < p_take * 0.8 + 0.1, TIMEOUT, STOP))
    noise = rng.choice([STOP, TAKE, TIMEOUT], size=n)
    cls = np.stack([good, noise], axis=1).astype(np.int8)
    ref = np.full(n, 10000.0)
    exit_of = {TAKE: 10000 * (1 + edge), STOP: 10000 * (1 - edge / 2), TIMEOUT: 10010.0}
    exit_ = np.vectorize(lambda c: exit_of[int(c)])(cls).astype(np.float64)
    days = np.repeat(
        np.array([int((date(2026, 1, 1) + timedelta(days=i)).strftime("%Y%m%d")) for i in range(n_days)]),
        per_day,
    )
    return Dataset(
        X=X,
        cls=cls,
        ref=ref,
        exit=exit_,
        ts=np.arange(n, dtype=np.int64),
        day=days.astype(np.int32),
        sym=np.zeros(n, dtype=np.int16),
        rule=rng.integers(0, 31, n).astype(np.float32),
        ma=(rng.random(n) < 0.05).astype(np.int8),
        sampled=np.ones(n, dtype=np.int8),
        symbols=["005930"],
        combos=[(Decimal("1.5"), Decimal("3")), (Decimal("1.0"), Decimal("2"))],
    )


def test_grid_picks_a_setting_that_survives_20bp_and_checks_holdout_once(tmp_path: Path) -> None:
    lgb = pytest.importorskip("lightgbm")
    from trader.ml.train import ML_POSITIVE, auc, run_grid, save_model, split_days

    ds = synthetic()
    s = split_days(ds.day, holdout_frac=0.15, folds=3, wf_frac=0.5)
    # 최종 확인 구간은 개발·walk-forward 구간보다 뒤, 겹치지 않는다
    assert s.holdout_days[0] > s.dev_days[-1] and s.chunks[-1][-1] == s.dev_days[-1]
    assert not np.isin(s.holdout_days, np.concatenate(s.chunks)).any()

    g = run_grid(ds, P, slips=(10, 20), folds=3, min_trades=50)
    assert g.chosen is not None and g.chosen[0] == ds.combos[0] and g.chosen[1].startswith("ML ")
    picked = g.combos[0].wf[g.chosen[1]]
    assert picked["20bp"]["avg"] > 0  # type: ignore[operator]
    assert picked["10bp"]["avg"] > picked["20bp"]["avg"]  # type: ignore[operator]
    assert g.combos[0].auc is not None and g.combos[0].auc > 0.7
    assert set(g.holdout) >= {
        "전부 (조건 없음)",
        "이동평균 골든크로스 (지금 주문 전략)",
        ML_POSITIVE,
        g.chosen[1],
    }
    assert g.holdout["전부 (조건 없음)"]["비용 전"]["avg"] > g.holdout["전부 (조건 없음)"]["10bp"]["avg"]  # type: ignore[operator]
    shares = g.combos[0].label_share
    assert pytest.approx(sum(shares.values())) == 1.0

    d = save_model(tmp_path, ds, g, extra={"stride": 1})
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    assert meta["features"] == list(FEATURES) and meta["target"] == "take_stop_timeout" and meta["candidate"]
    assert meta["label"]["entry_start"] == "09:10:00" and meta["combo"] == {
        "atr_stop_mult": "1.5",
        "atr_take_mult": "3",
    }
    assert meta["score"] == "expected_net_return" and meta["score_rule"]["take_mult"] == 3.0
    # 저장한 파일은 LF 바이트 그대로 — sha256 이 파일과 같고, LightGBM 이 다시 읽어 같은 예측을 낸다
    raw = (d / "model.txt").read_bytes()
    assert b"\r" not in raw and hashlib.sha256(raw).hexdigest() == meta["sha256"]
    loaded = lgb.Booster(model_file=str(d / "model.txt"))
    np.testing.assert_allclose(
        loaded.predict(ds.X[:50]),
        g.booster.predict(ds.X[:50], num_iteration=g.booster.best_iteration),
        rtol=1e-6,
    )
    report = (d / "report.md").read_text(encoding="utf-8")
    assert "최종 확인 구간" in report and "고른 설정" in report and "20bp" in report
    assert auc(np.array([0, 0, 1, 1]), np.array([0.1, 0.2, 0.3, 0.4])) == 1.0


def test_no_candidate_when_profit_vanishes_at_20bp() -> None:
    pytest.importorskip("lightgbm")
    from trader.ml.train import run_grid

    ds = synthetic(edge=0.0022)  # 10bp 에서는 조금 남지만 20bp 왕복 비용이면 사라진다
    g = run_grid(ds, P, slips=(10, 20), folds=3, min_trades=50)
    assert g.chosen is None and "20bp" in g.reason
    assert g.holdout  # 참고용 최종 확인은 남긴다


def test_too_little_data_is_refused() -> None:
    pytest.importorskip("lightgbm")
    from trader.ml.train import run_grid

    with pytest.raises(ValueError, match="너무 적다"):
        run_grid(synthetic(n_days=10, per_day=10), P)


def test_expected_return_score_does_not_favor_doing_nothing() -> None:
    """장 막판처럼 아무 일도 안 일어날 매수(만료 확률 1)는 비용만큼 손해 — 목표 가능성이 큰 매수보다 낮아야 한다.

    예전 점수 P(목표) − P(손절) 은 앞의 것을 0, 뒤의 것을 −0.1 로 쳐서 장 막판 매수만 골랐다 (2026-11-30 첫 학습).
    """
    from trader.ml.train import ScoreRule, expected_return, net_of_costs

    rule = ScoreRule(stop_mult=2.0, take_mult=4.0, atr_feature="atr15_pct", timeout_gross=0.0)
    X = np.zeros((2, len(FEATURES)), dtype=np.float32)
    X[:, FEATURES.index("atr15_pct")] = 0.01
    prob = np.array([[0.0, 0.0, 1.0], [0.3, 0.2, 0.5]])  # 손절·목표·만료
    s = expected_return(prob, X, rule, P)
    assert s[0] == pytest.approx(net_of_costs(np.array([0.0]), P, float(P.slippage_bps))[0]) and s[0] < 0
    # 0.2×4% − 0.3×2% = +0.2% (비용 전)
    assert s[1] == pytest.approx(net_of_costs(np.array([0.002]), P, float(P.slippage_bps))[0], rel=1e-5)
    assert s[1] > s[0]
    X[0, FEATURES.index("atr15_pct")] = np.nan
    assert expected_return(prob, X, rule, P)[0] == -1.0  # ATR 이 없으면 사지 않는다
