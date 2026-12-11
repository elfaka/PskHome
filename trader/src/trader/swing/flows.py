"""F-2 수급 팩터 (일봉 팩터 검증) — 투자자 동향·공매도 일별 기록(`trader collect --kind flows`)으로 만든다.

평가용이라 float 배열이다 (주문 금액 계산이 아니다).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from trader.swing.backtest import liquidity_top
from trader.swing.daily import clean, read_daily


def ever_top(daily_dir: Path, top: int, since: int) -> list[str]:
    """since(YYYYMMDD) 이후 월말 판단일에 60거래일 평균 거래대금 상위 top 에 한 번이라도 든 종목 (수급 수집 대상)."""
    series = []
    for p in sorted(daily_dir.glob("*.csv")):
        d = clean(read_daily(p, p.stem))
        if len(d) > 0:
            series.append(d)
    out = []
    for d, m in zip(series, liquidity_top(series, top), strict=True):
        months = d.date // 100
        month_end = np.concatenate([months[1:] != months[:-1], [True]])
        if np.any(m & month_end & (d.date >= since)):
            out.append(d.symbol)
    return sorted(out)
