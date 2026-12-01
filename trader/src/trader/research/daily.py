"""일봉 읽기 (검증용) — CSV (time,open,high,low,close,volume) → 날짜순 배열. 평가용이라 float 이다 (주문 금액 계산이 아니다)."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import numpy.typing as npt

F = npt.NDArray[np.float64]
I32 = npt.NDArray[np.int32]


@dataclass(frozen=True)
class Daily:
    symbol: str
    date: I32  # yyyymmdd (봉 시작 시각의 KST 날짜)
    open: F
    high: F
    low: F
    close: F
    volume: F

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


def rolling_mean(x: F, n: int) -> F:
    """x[i-n+1 .. i] 평균 (모자라면 nan)."""
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        c = np.concatenate([[0.0], np.cumsum(x)])
        out[n - 1 :] = (c[n:] - c[:-n]) / n
    return out
