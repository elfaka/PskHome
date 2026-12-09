"""학습 데이터 — 모은 1분봉 CSV 를 엔진과 같은 지표·특징 코드로 돌려 (특징, 라벨) 표를 만든다.

- 정규장 봉(09:00 ≤ 시작 < 15:20 KST)만. 종목마다 IndicatorBook 을 날짜를 넘어 이어 쓴다 (엔진과 같다)
- 표본: 매수할 수 있는 봉(장 초반 제외 ~ 신규 매수 마감 전, ATR 있음) 중 `stride` 봉마다 하나
  + 이동평균 교차(골든크로스) 봉은 기준선 비교를 위해 늘 넣는다 (`sampled` 로 구분)
- 라벨은 손절·목표 배수 조합마다 한 번에 계산한다 (`combos`). 조합마다 라벨 번호와 청산 기준가를 남기고,
  수익률은 평가할 때 슬리피지를 바꿔 다시 계산한다 (`net_return_array`)
- 기준선 값도 함께 남긴다: 규칙 가격 점수(30점 만점), 골든크로스 여부
"""

from __future__ import annotations

import csv
import itertools
from collections import deque
from collections.abc import Callable, Iterable, Sequence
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
from trader.ml.labels import DayArrays, LabelParams, can_enter, label, levels, net_return_array, scan
from trader.scoring.price import RulePriceScorer

SESSION_OPEN = time(9, 0)
SESSION_CLOSE = time(15, 20)

Combo = tuple[Decimal, Decimal]  # (손절 배수, 목표 배수)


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
    cls: npt.NDArray[np.int8]  # [n, K] 0 손절 · 1 목표 · 2 시간 만료 · -1 살 수 없음
    ref: npt.NDArray[np.float64]  # [n] 매수 기준가 (다음 봉 시가)
    exit: npt.NDArray[np.float64]  # [n, K] 청산 기준가 (슬리피지 전)
    ts: npt.NDArray[np.int64]  # 판단 시각 (봉 끝, epoch 초)
    day: npt.NDArray[np.int32]  # KST 날짜 yyyymmdd
    sym: npt.NDArray[np.int16]  # symbols 의 위치
    rule: npt.NDArray[np.float32]  # 규칙 가격 점수 (0~30, 지표 준비 전이면 nan)
    ma: npt.NDArray[np.int8]  # 이동평균 골든크로스 봉 = 1
    sampled: npt.NDArray[np.int8]  # stride 표본 = 1 (학습·평가), 0 = 골든크로스라 기준선용으로만 넣은 봉
    symbols: list[str]
    combos: list[Combo]

    def __len__(self) -> int:
        return len(self.ts)

    def combo_index(self, combo: Combo) -> int:
        return self.combos.index(combo)

    def returns(self, k: int, p: LabelParams, slippage_bps: float) -> npt.NDArray[np.float64]:
        return net_return_array(self.ref, self.exit[:, k], p, slippage_bps)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            path,
            X=self.X,
            cls=self.cls,
            ref=self.ref,
            exit=self.exit,
            ts=self.ts,
            day=self.day,
            sym=self.sym,
            rule=self.rule,
            ma=self.ma,
            sampled=self.sampled,
            symbols=np.array(self.symbols),
            combos=np.array([[str(a), str(b)] for a, b in self.combos]),
            features=np.array(FEATURES),
        )

    @classmethod
    def load(cls, path: Path) -> Dataset:
        z = np.load(path)
        if tuple(z["features"].tolist()) != FEATURES:
            raise ValueError(f"{path}: 특징 목록이 지금 코드와 다르다 — 다시 만든다")
        return cls(
            z["X"], z["cls"], z["ref"], z["exit"], z["ts"], z["day"], z["sym"], z["rule"], z["ma"], z["sampled"],
            [str(s) for s in z["symbols"]],
            [(Decimal(a), Decimal(b)) for a, b in z["combos"].tolist()],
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


def _outcomes(
    day: Sequence[Bar],
    arrays: DayArrays | None,
    start: int,
    atr: Decimal,
    p: LabelParams,
    combos: Sequence[Combo],
) -> tuple[list[int], list[float]] | None:
    """조합마다 (라벨 번호, 청산 기준가). 그날 살 수 없으면 None."""
    end = arrays.end if arrays is not None else None
    if start >= len(day) or (end is not None and start >= end):
        return None
    ref = day[start].open
    classes, exits = [], []
    for sm, tm in combos:
        stop, take = levels(ref, atr, sm, tm)
        if stop <= 0 or take <= ref:
            classes.append(-1)
            exits.append(float("nan"))
            continue
        if arrays is not None:
            c, x = scan(arrays, start, int(stop), int(take))
            classes.append(c)
            exits.append(float(x))
        else:
            q = LabelParams(
                **{
                    **{k: getattr(p, k) for k in p.__dataclass_fields__},
                    "atr_stop_mult": sm,
                    "atr_take_mult": tm,
                }
            )
            out = label(day, start, atr, q)
            if out is None:
                return None
            classes.append(out.cls)
            exits.append(float(out.raw_exit))
    return classes, exits


def build_dataset(
    data_dir: Path,
    symbols: list[str],
    p: LabelParams,
    *,
    combos: Sequence[Combo] | None = None,
    stride: int = 5,
    since: date | None = None,
    until: date | None = None,
    ma_fast: int = 5,
    ma_slow: int = 20,
    progress: Callable[[str], None] = lambda _: None,
) -> Dataset:
    if p.atr_minutes not in (1, 15):
        raise ValueError("atr_minutes 는 1 또는 15")
    combos = list(combos or [(p.atr_stop_mult, p.atr_take_mult)])
    indexes = load_indexes(data_dir, since=since, until=until)
    progress(f"지수: {', '.join(indexes) or '없음'}")
    rows_x: list[list[float | None]] = []
    rows_cls: list[list[int]] = []
    rows_exit: list[list[float]] = []
    cols: dict[str, list[float]] = {k: [] for k in ("ref", "ts", "day", "sym", "rule", "ma", "sampled")}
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
            arrays = DayArrays.of(day, p)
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
                atr = snap.atr14 if p.atr_minutes == 1 else fb.atr15.value
                if atr is None or atr <= 0 or not can_enter(b.start_ts + minute, p):
                    continue
                out = _outcomes(day, arrays, i + 1, atr, p, combos)
                if out is None or all(c < 0 for c in out[0]):
                    continue
                part = rule_scorer.score(symbol, snap, b.start_ts).parts[0]
                rows_x.append(feats)
                rows_cls.append(out[0])
                rows_exit.append(out[1])
                cols["ref"].append(float(day[i + 1].open))
                cols["ts"].append((b.start_ts + minute).timestamp())
                cols["day"].append(float(d_int))
                cols["sym"].append(float(si))
                cols["rule"].append(float(part.points) if part.available else float("nan"))
                cols["ma"].append(1.0 if golden else 0.0)
                cols["sampled"].append(1.0 if sampled else 0.0)
        progress(f"{symbol}: {len(bars)}봉 · {len(days)}일 → 표본 {len(rows_x) - n0}")

    k = len(combos)
    if rows_x:
        X = np.array([[np.nan if v is None else v for v in r] for r in rows_x], dtype=np.float32)
    else:
        X = np.zeros((0, len(FEATURES)), dtype=np.float32)
    return Dataset(
        X=X,
        cls=np.array(rows_cls, dtype=np.int8).reshape(-1, k),
        ref=np.array(cols["ref"], dtype=np.float64),
        exit=np.array(rows_exit, dtype=np.float64).reshape(-1, k),
        ts=np.array(cols["ts"], dtype=np.int64),
        day=np.array(cols["day"], dtype=np.int32),
        sym=np.array(cols["sym"], dtype=np.int16),
        rule=np.array(cols["rule"], dtype=np.float32),
        ma=np.array(cols["ma"], dtype=np.int8),
        sampled=np.array(cols["sampled"], dtype=np.int8),
        symbols=list(symbols),
        combos=combos,
    )
