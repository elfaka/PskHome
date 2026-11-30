"""가격 점수 모델의 특징 — **학습과 운영이 같은 코드로 계산한다.**

봉이 완성될 때마다 `FeatureBuilder.update(bar, snapshot)` 을 부르면 그 봉까지의 값만으로 특징을 만든다 (미래 정보 없음).
지수(코스피·코스닥)는 `IndexTrack` 에 지수 1분봉을 넣어 두고, 종목 봉보다 **앞선** 봉 중 가장 최근 값을 쓴다
(같은 분 봉은 쓰지 않는다 — 운영에서 지수 봉이 종목 봉보다 늦게 들어와도 학습 때와 같은 값이 되게 1분 늦춘다).

- 특징은 금액이 아니라 비율이라 float 이다. 값을 계산할 수 없으면 None (모델에서는 결측).
- 정규장 봉만 넣는다 (엔진과 같다). 날이 바뀌면 그날 기준 값(시가·고가·저가)을 새로 잡는다.
- 특징을 바꾸면 모델을 다시 학습해야 한다 — 모델 메타의 `features` 와 `FEATURES` 가 다르면 운영에서 쓰지 않는다.
"""

from __future__ import annotations

import bisect
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from trader.clock import kst_trade_date, to_kst
from trader.domain import Bar
from trader.indicators import IndicatorSnapshot

SESSION_OPEN_MINUTES = 9 * 60  # 09:00 KST

INDEXES = ("KOSPI", "KOSDAQ")

FEATURES: tuple[str, ...] = (
    "ret_1",
    "ret_5",
    "ret_15",
    "ret_30",
    "day_ret",
    "gap_open",
    "range_pos",
    "hl_pct",
    "rsi",
    "macd_hist_pct",
    "atr_pct",
    "atr15_pct",
    "vwap_gap",
    "sma_gap",
    "volume_ratio",
    "minutes",
    *(f"{ix.lower()}_{k}" for ix in INDEXES for k in ("ret_5", "ret_15", "day_ret")),
)


def _ratio(a: Decimal | None, b: Decimal | None) -> float | None:
    """a / b - 1"""
    if a is None or b is None or b == 0:
        return None
    return float(a / b - 1)


def _div(a: Decimal | None, b: Decimal | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return float(a / b)


class AtrTrack:
    """N분봉 ATR(14, Wilder) — 1분봉을 정규장 시작(09:00)부터 N분씩 묶는다. **다 끝난 묶음만** 반영한다.

    묶음의 마지막 분 봉이 들어오면 그 묶음을 바로 닫는다 (예: 15분이면 09:14 봉이 끝날 때 09:00 묶음 완성).
    마지막 분 봉이 빠졌으면 다음 묶음의 첫 봉이 올 때 닫는다. 날을 넘어 이어간다 (TR 은 직전 묶음 종가 기준).
    """

    def __init__(self, minutes: int, period: int = 14) -> None:
        self.minutes = minutes
        self.period = period
        self._key: tuple[date, int] | None = None
        self._open = self._high = self._low = self._close = Decimal(0)
        self._prev_close: Decimal | None = None
        self._seed: list[Decimal] = []
        self.value: Decimal | None = None

    def _close_bucket(self) -> None:
        tr = self._high - self._low
        if self._prev_close is not None:
            tr = max(tr, abs(self._high - self._prev_close), abs(self._low - self._prev_close))
        self._prev_close = self._close
        if self.value is None:
            self._seed.append(tr)
            if len(self._seed) == self.period:
                self.value = sum(self._seed, Decimal(0)) / self.period
        else:
            self.value = (self.value * (self.period - 1) + tr) / self.period
        self._key = None

    def add(self, bar: Bar) -> Decimal | None:
        k = to_kst(bar.start_ts)
        offset = k.hour * 60 + k.minute - SESSION_OPEN_MINUTES
        key = (k.date(), offset // self.minutes)
        if self._key is not None and key != self._key:
            self._close_bucket()  # 마지막 분 봉이 빠진 묶음
        if self._key is None:
            self._key = key
            self._open, self._high, self._low = bar.open, bar.high, bar.low
        else:
            self._high, self._low = max(self._high, bar.high), min(self._low, bar.low)
        self._close = bar.close
        if (offset + 1) % self.minutes == 0:
            self._close_bucket()
        return self.value


@dataclass(slots=True)
class DayTrack:
    """한 종목(또는 지수)의 오늘 값 — 종가 기록·시가·고가·저가와 전날 종가."""

    day: date | None = None
    closes: deque[Decimal] = field(default_factory=lambda: deque(maxlen=31))
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    prev_day_close: Decimal | None = None

    def add(self, bar: Bar) -> None:
        d = kst_trade_date(bar.start_ts)
        if d != self.day:
            if self.closes:
                self.prev_day_close = self.closes[-1]
            self.day = d
            self.closes.clear()
            self.open, self.high, self.low = bar.open, bar.high, bar.low
        else:
            assert self.high is not None and self.low is not None
            self.high = max(self.high, bar.high)
            self.low = min(self.low, bar.low)
        self.closes.append(bar.close)

    def ret(self, n: int) -> float | None:
        """오늘 안에서 n봉 전 종가 대비 수익률"""
        if len(self.closes) <= n:
            return None
        return _ratio(self.closes[-1], self.closes[-1 - n])

    def day_ret(self) -> float | None:
        return _ratio(self.closes[-1], self.open) if self.closes else None


class IndexTrack:
    """지수 1분봉 → 시각별 (ret_5, ret_15, day_ret). 종목 봉 시각보다 앞선 가장 최근 값을 꺼낸다 (같은 날 안에서)."""

    def __init__(self) -> None:
        self._day = DayTrack()
        self._times: list[datetime] = []
        self._values: list[tuple[float | None, float | None, float | None]] = []

    def add(self, bar: Bar) -> None:
        if self._times and bar.start_ts <= self._times[-1]:
            return  # 같은 봉을 다시 받으면 무시 (순서대로만 넣는다)
        self._day.add(bar)
        self._times.append(bar.start_ts)
        self._values.append((self._day.ret(5), self._day.ret(15), self._day.day_ret()))

    def at(self, ts: datetime) -> tuple[float | None, float | None, float | None]:
        i = bisect.bisect_left(self._times, ts) - 1
        if i < 0 or kst_trade_date(self._times[i]) != kst_trade_date(ts):
            return (None, None, None)
        return self._values[i]

    def trim_before(self, ts: datetime) -> None:
        """운영에서 오래 쌓이지 않게 ts 이전 기록을 버린다."""
        i = bisect.bisect_left(self._times, ts)
        del self._times[:i], self._values[:i]


class FeatureBuilder:
    """종목 하나의 특징. 엔진의 IndicatorBook 이 만든 스냅숏과 같은 봉을 넣는다."""

    def __init__(self) -> None:
        self.day = DayTrack()
        self.atr15 = AtrTrack(15)

    def update(
        self, bar: Bar, snap: IndicatorSnapshot, indexes: dict[str, IndexTrack] | None = None
    ) -> list[float | None]:
        self.day.add(bar)
        atr15 = self.atr15.add(bar)
        d = self.day
        close = bar.close
        k = to_kst(bar.start_ts)
        span = (d.high - d.low) if d.high is not None and d.low is not None else None
        values: list[float | None] = [
            d.ret(1),
            d.ret(5),
            d.ret(15),
            d.ret(30),
            d.day_ret(),
            _ratio(d.open, d.prev_day_close),
            _div(close - d.low, span) if span and d.low is not None else None,
            _div(bar.high - bar.low, close),
            float(snap.rsi14) / 100 if snap.rsi14 is not None else None,
            _div(snap.macd_hist, close),
            _div(snap.atr14, close),
            _div(atr15, close),
            _ratio(close, snap.vwap),
            _ratio(close, snap.sma20),
            float(snap.volume_ratio) if snap.volume_ratio is not None else None,
            float(k.hour * 60 + k.minute - SESSION_OPEN_MINUTES),
        ]
        for ix in INDEXES:
            track = (indexes or {}).get(ix)
            values.extend(track.at(bar.start_ts) if track is not None else (None, None, None))
        assert len(values) == len(FEATURES)
        return values
