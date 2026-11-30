"""ML-2 — 라벨 규칙, 특징(미래 정보 없음), 학습 데이터, 학습·검증 (네트워크·DB 없이)."""

from __future__ import annotations

import csv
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
from trader.ml.features import FEATURES, FeatureBuilder, IndexTrack
from trader.ml.labels import LabelParams, can_enter, label

P = LabelParams(
    commission_buy=Decimal("0.0001"),
    commission_sell=Decimal("0.0001"),
    sell_tax=Decimal("0.002"),
    slippage_bps=Decimal("5"),
)
DAY = datetime(2026, 11, 27, 9, 0, tzinfo=KST)


def bar(minute: int, o: int, h: int, lo: int, c: int, *, day: datetime = DAY, vol: int = 100) -> Bar:
    p = [Decimal(x) for x in (o, h, lo, c)]
    return Bar("005930", 60, day + timedelta(minutes=minute), *p, Decimal(vol))


# ── 라벨 ─────────────────────────────────────────────────────────────────────


def test_label_take_first_with_costs() -> None:
    day = [bar(0, 100, 100, 100, 100), bar(1, 1000, 1001, 999, 1000), bar(2, 1000, 1031, 1000, 1030)]
    # ATR 10: 손절 1000-15=985, 목표 1000+30=1030
    out = label(day, 1, Decimal(10), P)
    assert out is not None and out.exit == "take" and out.win
    assert (out.stop, out.take) == (Decimal(985), Decimal(1030))
    entry = Decimal(1000) * Decimal("1.0005")
    got = Decimal(1030) * Decimal("0.9995") * (1 - Decimal("0.0021"))
    assert out.net_ret == pytest.approx(float(got / (entry * Decimal("1.0001")) - 1))


def test_label_both_in_one_bar_counts_as_stop() -> None:
    day = [bar(0, 1000, 1000, 1000, 1000), bar(1, 1000, 1040, 980, 1000)]
    out = label(day, 1, Decimal(10), P)
    assert out is not None and out.exit == "stop" and not out.win and out.net_ret < 0


def test_label_gap_beyond_stop_sells_at_open() -> None:
    day = [bar(0, 1000, 1000, 1000, 1000), bar(1, 1000, 1002, 998, 1000), bar(2, 970, 975, 960, 970)]
    out = label(day, 1, Decimal(10), P)
    assert out is not None and out.exit == "stop" and out.exit_price == Decimal(970) * Decimal("0.9995")


def test_label_eod_exit_and_entry_limits() -> None:
    late = DAY.replace(hour=15, minute=13)
    day = [bar(0, 1000, 1000, 1000, 1000, day=late), bar(1, 1000, 1001, 999, 1000, day=late)]
    day.append(bar(2, 1003, 1004, 1002, 1003, day=late))  # 15:15 봉 → 그 시가에 판다
    out = label(day, 1, Decimal(10), P)
    assert out is not None and out.exit == "eod" and out.exit_price == Decimal(1003) * Decimal("0.9995")
    # 15:15 이후에 사는 판단은 없다 / 신규 매수 마감
    assert label(day, 2, Decimal(10), P) is None
    assert can_enter(DAY.replace(hour=14, minute=59), P) and not can_enter(DAY.replace(hour=15), P)
    assert label(day, 1, Decimal(0), P) is None


# ── 특징 ─────────────────────────────────────────────────────────────────────


def test_features_have_a_fixed_order_and_reset_daily() -> None:
    fb, book = FeatureBuilder(), IndicatorBook()
    prev_day = DAY - timedelta(days=1)
    for i in range(3):
        fb.update(
            bar(i, 100, 100, 100, 100 + i, day=prev_day),
            book.add(bar(i, 100, 100, 100, 100 + i, day=prev_day)),
        )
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
    # b 는 마지막 날만 다른 값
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

    da = build_dataset(a, ["005930"], P, stride=3)
    db = build_dataset(b, ["005930"], P, stride=3)
    cutoff = int(days[-2].strftime("%Y%m%d"))
    ma, mb = da.day <= cutoff, db.day <= cutoff
    assert ma.sum() > 100 and ma.sum() == mb.sum()
    np.testing.assert_array_equal(da.X[ma], db.X[mb])
    np.testing.assert_array_equal(da.y[ma], db.y[mb])
    # 바꾼 날의 행은 실제로 달라졌다 (시험이 헛돌지 않는다)
    assert not np.array_equal(da.X[~ma], db.X[~mb], equal_nan=True)
    # 표본은 매수 마감 전, 지표가 준비된 봉만
    assert (da.sampled == 1).sum() > 0 and set(np.unique(da.y)) <= {0, 1}
    assert da.X.shape[1] == len(FEATURES)


def test_dataset_save_and_load(tmp_path: Path) -> None:
    write_minutes(file_for(tmp_path, "005930", index=False), trading_days(2), 5)
    ds = build_dataset(tmp_path, ["005930", "000660"], P, stride=7)  # 000660 파일 없음 → 건너뜀
    ds.save(tmp_path / "ds.npz")
    back = Dataset.load(tmp_path / "ds.npz")
    np.testing.assert_array_equal(back.X, ds.X)
    assert back.symbols == ["005930", "000660"]


# ── 학습·검증 ────────────────────────────────────────────────────────────────


def synthetic(n_days: int = 60, per_day: int = 120, seed: int = 0) -> Dataset:
    """첫 특징이 클수록 목표가에 먼저 닿는 데이터."""
    rng = np.random.default_rng(seed)
    n = n_days * per_day
    X = rng.normal(size=(n, len(FEATURES))).astype(np.float32)
    p = 1 / (1 + np.exp(-2 * X[:, 0]))
    y = (rng.random(n) < p).astype(np.int8)
    ret = np.where(y == 1, 0.01, -0.006).astype(np.float32)
    days = np.repeat(
        np.array([int((date(2026, 1, 1) + timedelta(days=i)).strftime("%Y%m%d")) for i in range(n_days)]),
        per_day,
    )
    return Dataset(
        X=X,
        y=y,
        ret=ret,
        ts=np.arange(n, dtype=np.int64),
        day=days.astype(np.int32),
        sym=np.zeros(n, dtype=np.int16),
        rule=rng.integers(0, 31, n).astype(np.float32),
        ma=(rng.random(n) < 0.05).astype(np.int8),
        sampled=np.ones(n, dtype=np.int8),
        symbols=["005930"],
    )


def test_walk_forward_learns_and_reports(tmp_path: Path) -> None:
    pytest.importorskip("lightgbm")
    from trader.ml.train import auc, save_model, train_final, walk_forward

    ds = synthetic()
    r = walk_forward(ds, folds=3, test_frac=0.3)
    assert r.overall_auc is not None and r.overall_auc > 0.7
    # 시험 구간은 학습보다 뒤 날짜
    assert all(f.test_from > 20260101 for f in r.folds)
    top = r.overall["ML 상위 10%"]
    assert top["n"] and top["avg"] is not None and top["avg"] > r.overall["전부 (조건 없음)"]["avg"]  # type: ignore[operator]
    assert r.importance[0][0] == FEATURES[0]

    booster = train_final(ds, 50)
    d = save_model(tmp_path, ds, P, r, booster, extra={"stride": 1})
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    assert meta["features"] == list(FEATURES) and meta["target"] == "take_before_stop"
    assert meta["label"]["slippage_bps"] == "5"
    assert (d / "model.txt").exists() and "시험 구간 성과" in (d / "report.md").read_text(encoding="utf-8")
    assert auc(np.array([0, 0, 1, 1]), np.array([0.1, 0.2, 0.3, 0.4])) == 1.0
    assert auc(np.array([0, 1]), np.array([0.5, 0.5])) == 0.5


def test_too_little_data_is_refused() -> None:
    pytest.importorskip("lightgbm")
    from trader.ml.train import walk_forward

    with pytest.raises(ValueError, match="너무 적다"):
        walk_forward(synthetic(n_days=5, per_day=10))
