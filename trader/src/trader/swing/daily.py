"""일봉 읽기·정리·지표 (스윙 검증용).

- 입력: `trader collect --interval 1d` 가 만든 CSV (time,open,high,low,close,volume, 수정주가)
- 정리: 거래량 0 인 날(거래정지)은 없는 날로 뺀다 — 사거나 팔 수 없고, 재개일 시가가 그사이 변동을 담는다.
  고가·저가는 전일 종가 기준 가격제한폭(2015-06-15 부터 ±30%, 그 전 ±15%) 안으로 자른다
  (예: 2026-02-06 005930 저가 111,600 은 하한가 아래 — 수집 데이터 오류로 보고 그대로 두면 손절이 잘못 걸린다)
- 지표는 모두 그날 종가까지의 값만 쓴다 (판단은 장 마감 뒤). 평가용이라 float 배열이다 (주문 금액 계산이 아니다)
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

import numpy as np
import numpy.typing as npt

F = npt.NDArray[np.float64]
I32 = npt.NDArray[np.int32]

LIMIT_WIDENED = 20150615  # 가격제한폭 ±15% → ±30%
ATR_DAYS = 14


@dataclass(frozen=True)
class Daily:
    symbol: str
    date: I32  # yyyymmdd (KST 거래일)
    open: F
    high: F
    low: F
    close: F
    volume: F
    clipped: int = 0  # 가격제한폭 밖이라 자른 날
    halted: int = 0  # 거래정지라 뺀 날

    def __len__(self) -> int:
        return len(self.date)


def read_daily(path: Path, symbol: str | None = None) -> Daily:
    """CSV → 날짜순 일봉 (같은 날은 뒤의 값)."""
    by_day: dict[int, tuple[float, float, float, float, float]] = {}
    with path.open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            day = int(r["time"][:10].replace("-", ""))
            by_day[day] = (
                float(r["open"]),
                float(r["high"]),
                float(r["low"]),
                float(r["close"]),
                float(r["volume"]),
            )
    days = sorted(by_day)
    a = np.array([by_day[d] for d in days], dtype=np.float64).reshape(-1, 5)
    return Daily(
        symbol or path.stem,
        np.array(days, dtype=np.int32),
        a[:, 0].copy(),
        a[:, 1].copy(),
        a[:, 2].copy(),
        a[:, 3].copy(),
        a[:, 4].copy(),
    )


def clean(d: Daily) -> Daily:
    """가격제한폭 밖 고가·저가 자르기 + 거래정지일 빼기."""
    if len(d) == 0:
        return d
    lim = np.where(d.date >= LIMIT_WIDENED, 0.30, 0.15)
    prev = np.concatenate([[np.nan], d.close[:-1]])
    upper, lower = prev * (1 + lim), prev * (1 - lim)
    high = np.where(np.isfinite(upper), np.minimum(d.high, upper), d.high)
    low = np.where(np.isfinite(lower), np.maximum(d.low, lower), d.low)
    body_hi, body_lo = np.maximum(d.open, d.close), np.minimum(d.open, d.close)
    high, low = np.maximum(high, body_hi), np.minimum(low, body_lo)
    clipped = int(((high < d.high) | (low > d.low)).sum())
    keep = (d.volume > 0) & (d.open > 0) & (d.close > 0)
    return replace(
        d,
        date=d.date[keep],
        open=d.open[keep],
        high=high[keep],
        low=low[keep],
        close=d.close[keep],
        volume=d.volume[keep],
        clipped=clipped,
        halted=int((~keep).sum()),
    )


def _rolling_mean(x: F, n: int, *, lag: int = 0) -> F:
    """x[i-lag-n+1 .. i-lag] 평균 (모자라면 nan)."""
    out = np.full(len(x), np.nan)
    if len(x) < n + lag:
        return out
    c = np.concatenate([[0.0], np.cumsum(x)])
    end = np.arange(n + lag - 1, len(x))  # 창 끝 = i - lag
    out[end] = (c[end - lag + 1] - c[end - lag + 1 - n]) / n
    return out


def _rolling_max_prev(x: F, n: int) -> F:
    """x[i-n .. i-1] 최댓값 (오늘 제외)."""
    out = np.full(len(x), np.nan)
    if len(x) <= n:
        return out
    w = np.lib.stride_tricks.sliding_window_view(x, n)  # w[k] = x[k .. k+n-1]
    out[n:] = w[: len(x) - n].max(axis=1)
    return out


def _rsi(close: F, n: int = 14) -> F:
    out = np.full(len(close), np.nan)
    if len(close) <= n:
        return out
    diff = np.diff(close)
    gain, loss = np.clip(diff, 0, None), np.clip(-diff, 0, None)
    ag, al = gain[:n].mean(), loss[:n].mean()
    for i in range(n, len(close)):
        if i > n:
            ag = (ag * (n - 1) + gain[i - 1]) / n
            al = (al * (n - 1) + loss[i - 1]) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def _shift(x: F, k: int) -> F:
    """k 일 전 값 (없으면 nan)."""
    return np.concatenate([np.full(min(k, len(x)), np.nan), x[: max(len(x) - k, 0)]])


@dataclass(frozen=True)
class Indicators:
    atr: F  # 14일 TR 단순 평균 (원)
    sma20: F
    sma60: F
    ret5: F
    ret20: F
    high20: F  # 직전 20일 최고 종가 (오늘 제외)
    vol_ratio: F  # 오늘 거래량 / 직전 20일 평균
    rsi: F


def indicators(d: Daily) -> Indicators:
    c = d.close
    prev = np.concatenate([[np.nan], c[:-1]])
    tr = np.maximum(d.high - d.low, np.maximum(np.abs(d.high - prev), np.abs(d.low - prev)))
    tr[0] = np.nan
    atr = _rolling_mean(np.nan_to_num(tr), ATR_DAYS)
    atr[:ATR_DAYS] = np.nan  # 첫 TR 은 전일 종가가 없다
    with np.errstate(divide="ignore", invalid="ignore"):
        return Indicators(
            atr=atr,
            sma20=_rolling_mean(c, 20),
            sma60=_rolling_mean(c, 60),
            ret5=c / _shift(c, 5) - 1,
            ret20=c / _shift(c, 20) - 1,
            high20=_rolling_max_prev(c, 20),
            vol_ratio=d.volume / _rolling_mean(d.volume, 20, lag=1),
            rsi=_rsi(c),
        )


def _to_date(v: int) -> date:
    return date(v // 10000, v // 100 % 100, v % 100)


def _years(a: int, b: int) -> float:
    """yyyymmdd 두 날짜 사이의 햇수 (최소 1일)."""
    return max((_to_date(b) - _to_date(a)).days, 1) / 365.25


def _mdd(values: F) -> float:
    """최대 낙폭 (음수)."""
    peak = np.maximum.accumulate(values)
    return float((values / peak - 1).min())
