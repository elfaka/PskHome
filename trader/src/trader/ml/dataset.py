"""학습 데이터 — 모은 1분봉 CSV 를 엔진과 같은 지표·특징 코드로 돌려 (특징, 라벨) 표를 만든다.

- 정규장 봉(09:00 ≤ 시작 < 15:20 KST)만. 종목마다 IndicatorBook 을 날짜를 넘어 이어 쓴다 (엔진과 같다)
- 표본: 매수할 수 있는 봉 중 `stride` 봉마다 하나 (이웃한 봉은 결과가 거의 같아 다 넣을 필요가 없다)
  + 이동평균 교차(골든크로스) 봉은 기준선 비교를 위해 늘 넣는다 (`sampled` 로 구분)
- 기준선 값도 함께 남긴다: 규칙 가격 점수(30점 만점), 골든크로스 여부
"""

from __future__ import annotations

import csv
import itertools
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, time, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import numpy.typing as npt

from trader.clock import kst_trade_date, to_kst
from trader.domain import Bar
from trader.indicators import IndicatorBook
from trader.marketdata.stocksim_client import parse_ts
from trader.ml.collect import file_for
from trader.ml.features import FEATURES, INDEXES, FeatureBuilder, IndexTrack
from trader.ml.labels import LabelParams, can_enter, label
from trader.scoring.price import RulePriceScorer

SESSION_OPEN = time(9, 0)
SESSION_CLOSE = time(15, 20)


def read_bars(path: Path, symbol: str, *, since: date | None = None, until: date | None = None) -> list[Bar]:
    """CSV → 정규장 1분봉 (오래된 것부터, 같은 시각 하나)."""
    out: dict[object, Bar] = {}
    with path.open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            ts = parse_ts(r["time"])
            k = to_kst(ts)
            if k.weekday() >= 5 or not (SESSION_OPEN <= k.time() < SESSION_CLOSE):
                continue
            d = k.date()
            if (since and d < since) or (until and d > until):
                continue
            o, h, lo, c, v = (Decimal(r[x]) for x in ("open", "high", "low", "close", "volume"))
            if c <= 0 or h < lo:
                continue
            out[ts] = Bar(symbol, 60, ts, o, h, lo, c, v)
    return [out[t] for t in sorted(out)]  # type: ignore[type-var]


def by_day(bars: Iterable[Bar]) -> list[list[Bar]]:
    return [list(g) for _, g in itertools.groupby(bars, key=lambda b: kst_trade_date(b.start_ts))]


@dataclass
class Dataset:
    X: npt.NDArray[np.float32]  # [n, len(FEATURES)]
    y: npt.NDArray[np.int8]  # 목표가 먼저 = 1
    ret: npt.NDArray[np.float32]  # 비용 차감 수익률
    ts: npt.NDArray[np.int64]  # 판단 시각 (봉 끝, epoch 초)
    day: npt.NDArray[np.int32]  # KST 날짜 yyyymmdd
    sym: npt.NDArray[np.int16]  # symbols 의 위치
    rule: npt.NDArray[np.float32]  # 규칙 가격 점수 (0~30, 지표 준비 전이면 nan)
    ma: npt.NDArray[np.int8]  # 이동평균 골든크로스 봉 = 1
    sampled: npt.NDArray[np.int8]  # stride 표본 = 1 (학습·평가), 0 = 골든크로스라 기준선용으로만 넣은 봉
    symbols: list[str]

    def __len__(self) -> int:
        return len(self.y)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            path,
            X=self.X,
            y=self.y,
            ret=self.ret,
            ts=self.ts,
            day=self.day,
            sym=self.sym,
            rule=self.rule,
            ma=self.ma,
            sampled=self.sampled,
            symbols=np.array(self.symbols),
            features=np.array(FEATURES),
        )

    @classmethod
    def load(cls, path: Path) -> Dataset:
        z = np.load(path)
        if tuple(z["features"].tolist()) != FEATURES:
            raise ValueError(f"{path}: 특징 목록이 지금 코드와 다르다 — 다시 만든다")
        return cls(
            z["X"], z["y"], z["ret"], z["ts"], z["day"], z["sym"], z["rule"], z["ma"], z["sampled"],
            [str(s) for s in z["symbols"]],
        )  # fmt: skip


def load_indexes(data_dir: Path, *, since: date | None, until: date | None) -> dict[str, IndexTrack]:
    out: dict[str, IndexTrack] = {}
    for ix in INDEXES:
        path = file_for(data_dir, ix, index=True)
        if not path.exists():
            continue
        track = IndexTrack()
        for b in read_bars(path, ix, since=since, until=until):
            track.add(b)
        out[ix] = track
    return out


def build_dataset(
    data_dir: Path,
    symbols: list[str],
    p: LabelParams,
    *,
    stride: int = 5,
    since: date | None = None,
    until: date | None = None,
    ma_fast: int = 5,
    ma_slow: int = 20,
    progress: Callable[[str], None] = lambda _: None,
) -> Dataset:
    indexes = load_indexes(data_dir, since=since, until=until)
    progress(f"지수: {', '.join(indexes) or '없음'}")
    rows_x: list[list[float | None]] = []
    cols: dict[str, list[float]] = {k: [] for k in ("y", "ret", "ts", "day", "sym", "rule", "ma", "sampled")}
    minute = timedelta(minutes=1)
    rule_scorer = RulePriceScorer()

    for si, symbol in enumerate(symbols):
        path = file_for(data_dir, symbol, index=False)
        if not path.exists():
            progress(f"{symbol}: 파일 없음 — 건너뜀")
            continue
        bars = read_bars(path, symbol, since=since, until=until)
        book, fb = IndicatorBook(), FeatureBuilder()
        closes: deque[Decimal] = deque(maxlen=ma_slow + 1)
        prev_diff: Decimal | None = None
        n0 = len(rows_x)
        days = by_day(bars)
        for day in days:
            d_int = int(kst_trade_date(day[0].start_ts).strftime("%Y%m%d"))
            for i, b in enumerate(day):
                snap = book.add(b)
                feats = fb.update(b, snap, indexes)
                closes.append(b.close)
                golden = False
                if len(closes) >= ma_slow:
                    window = list(closes)
                    fast = sum(window[-ma_fast:], Decimal(0)) / ma_fast
                    slow = sum(window[-ma_slow:], Decimal(0)) / ma_slow
                    diff = fast - slow
                    golden = prev_diff is not None and prev_diff <= 0 < diff
                    prev_diff = diff
                sampled = i % stride == 0
                if not (sampled or golden):
                    continue
                if snap.atr14 is None or not can_enter(b.start_ts + minute, p):
                    continue
                out = label(day, i + 1, snap.atr14, p)
                if out is None:
                    continue
                part = rule_scorer.score(symbol, snap, b.start_ts).parts[0]
                rows_x.append(feats)
                cols["y"].append(1.0 if out.win else 0.0)
                cols["ret"].append(out.net_ret)
                cols["ts"].append((b.start_ts + minute).timestamp())
                cols["day"].append(float(d_int))
                cols["sym"].append(float(si))
                cols["rule"].append(float(part.points) if part.available else float("nan"))
                cols["ma"].append(1.0 if golden else 0.0)
                cols["sampled"].append(1.0 if sampled else 0.0)
        progress(f"{symbol}: {len(bars)}봉 · {len(days)}일 → 표본 {len(rows_x) - n0}")

    X = np.array([[np.nan if v is None else v for v in r] for r in rows_x], dtype=np.float32)
    if len(rows_x) == 0:
        X = np.zeros((0, len(FEATURES)), dtype=np.float32)
    return Dataset(
        X=X,
        y=np.array(cols["y"], dtype=np.int8),
        ret=np.array(cols["ret"], dtype=np.float32),
        ts=np.array(cols["ts"], dtype=np.int64),
        day=np.array(cols["day"], dtype=np.int32),
        sym=np.array(cols["sym"], dtype=np.int16),
        rule=np.array(cols["rule"], dtype=np.float32),
        ma=np.array(cols["ma"], dtype=np.int8),
        sampled=np.array(cols["sampled"], dtype=np.int8),
        symbols=list(symbols),
    )
