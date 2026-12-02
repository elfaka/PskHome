"""코인 분봉 ML 시험 M-2 데이터셋 (`trader research crypto-ml-dataset`) — docs/crypto-ml-plan.md 4장 (결과를 보기 전에 고정).

수집한 1분봉(`data/crypto/minutes/<마켓>.csv.gz`)에서 두 정답 종류의 데이터셋을 만든다.

| 이름 | 판단 봉 | 목표 | 손절 | 최대 보유 |
|---|---|---|---|---|
| S 초단타 | 1분봉 | 진입가 + 2.0×ATR14(1분) | 진입가 − 1.0×ATR14(1분) | 5분 |
| D 단타 | 5분봉 | 진입가 + 3.0×ATR14(5분) | 진입가 − 1.5×ATR14(5분) | 60분 |

- 진입: 판단 봉 다음 1분봉 시가 + 슬리피지. 청산: 먼저 닿은 배리어 − 슬리피지, 시가가 배리어를 건너뛰어 열리면 그 시가.
  같은 1분봉에서 목표·손절이 둘 다 닿으면 손절 (보수적). 시간 초과는 마지막 봉 종가.
- 비용: 수수료 편도 0.05%, 슬리피지 편도 10bp(기본)·20bp(스트레스). 정답 y = 10bp 순수익 > 0.
- 입력값은 **판단 봉이 끝난 시점까지**의 봉으로만 계산한다 (테스트: 뒤를 잘라도 값이 같다).
- 빈 분(업비트가 봉을 주지 않은 분)은 직전 종가로 채운 봉으로 계산한다. 후보 자격: 판단 봉·진입 봉이 실제 봉이고
  판단 시점까지 최근 60분 중 채운 봉 ≤ 20%.
- 저장하는 행: 비용 필터(목표 거리 ≥ 왕복 비용(10bp) × 2)를 넘고 자격이 되는 봉. BTC 필터·R1·R2 는 열로 둔다.
  한 번에 한 포지션 처리는 M-3·M-4 에서 조합마다 한다.
"""

from __future__ import annotations

import csv
import gzip
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
from numpy.lib.stride_tricks import sliding_window_view

F = npt.NDArray[np.float64]
B = npt.NDArray[np.bool_]
I64 = npt.NDArray[np.int64]

BTC = "KRW-BTC"
FEE = 0.0005
SLIPS = (0.0010, 0.0020)  # 기본·스트레스 (편도)
COST_MULT = 2.0  # 목표 거리 ≥ 왕복 비용 × 2
QUALITY_WINDOW = 60
QUALITY_MAX_FILLED = 0.20
BTC_DRAWDOWN = -0.03
DAY = 1440


def _epoch_min(y: int, m: int, d: int) -> int:
    return int(datetime(y, m, d, tzinfo=UTC).timestamp()) // 60


# 기간 (2026-12-02 사용자 확정). 경계는 UTC 자정 = KST 09:00 (거래일 시작)
DATA_START = _epoch_min(2019, 1, 1)
WARMUP_START = _epoch_min(2018, 12, 1)
TRAIN_END = _epoch_min(2021, 1, 1)  # 첫 학습 2019-01-01 ~ 2020-12-31
FINAL_START = _epoch_min(2025, 12, 1)  # 검증 2021-01-01 ~ 2025-11-30
FINAL_END = _epoch_min(2026, 12, 1)  # 최종 확인 2025-12-01 ~ 2026-11-30


@dataclass(frozen=True)
class Kind:
    name: str
    minutes: int  # 판단 봉 길이
    tp: float
    sl: float
    hold: int  # 최대 보유 (분)


KINDS = {"S": Kind("S", 1, 2.0, 1.0, 5), "D": Kind("D", 5, 3.0, 1.5, 60)}


# ---------------------------------------------------------------- 1분봉


@dataclass
class Minutes:
    """빈 분을 채운 1분봉 격자. t0 = 첫 봉 시작(UTC epoch 분), real = 실제 봉 여부."""

    t0: int
    o: F
    h: F
    low: F
    c: F
    v: F
    real: B

    def __len__(self) -> int:
        return len(self.c)

    def slice(self, start: int, end: int) -> Minutes:
        """[start, end) epoch 분 구간 (격자 밖은 잘린다)."""
        a = max(0, start - self.t0)
        b = max(a, min(len(self), end - self.t0))
        return Minutes(
            self.t0 + a,
            self.o[a:b],
            self.h[a:b],
            self.low[a:b],
            self.c[a:b],
            self.v[a:b],
            self.real[a:b],
        )


def fill_minutes(t: I64, o: F, h: F, low: F, c: F, v: F) -> Minutes:
    """시각 순 실제 봉 → 빈 분을 직전 종가(거래량 0)로 채운 격자."""
    t0 = int(t[0])
    n = int(t[-1]) - t0 + 1
    pos = (t - t0).astype(np.int64)
    real = np.zeros(n, dtype=bool)
    real[pos] = True
    last = np.maximum.accumulate(np.where(real, np.arange(n), 0))  # 그 분까지 마지막 실제 봉 위치
    src = np.zeros(n, dtype=np.int64)
    src[pos] = np.arange(len(t))
    k = src[last]
    cc = c[k]
    return Minutes(
        t0,
        np.where(real, o[k], cc),
        np.where(real, h[k], cc),
        np.where(real, low[k], cc),
        cc,
        np.where(real, v[k], 0.0),
        real,
    )


def read_minutes(path: Path) -> Minutes:
    """수집 파일(csv.gz, KST ISO 시각) → 격자. 같은 폴더에 .npz 캐시를 둔다 (원본이 바뀌면 다시 만든다)."""
    cache = path.with_suffix(".npz")
    if cache.exists() and cache.stat().st_mtime >= path.stat().st_mtime:
        z = np.load(cache)
        return Minutes(int(z["t0"]), z["o"], z["h"], z["low"], z["c"], z["v"], z["real"])
    times: list[str] = []
    cols: list[list[float]] = [[], [], [], [], []]
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        r = csv.reader(f)
        next(r, None)
        for row in r:
            times.append(row[0][:16])  # 2017-09-25T12:00 (KST)
            for i in range(5):
                cols[i].append(float(row[i + 1]))
    kst = np.array(times, dtype="datetime64[m]").astype(np.int64)
    t = kst - 9 * 60
    m = fill_minutes(t, *(np.array(x, dtype=np.float64) for x in cols))
    np.savez(cache, t0=m.t0, o=m.o, h=m.h, low=m.low, c=m.c, v=m.v, real=m.real)
    return m


# ---------------------------------------------------------------- 봉 묶기·지표


@dataclass
class Bars:
    """판단 봉 (1분 또는 5분). last = 이 봉의 마지막 1분봉 위치 (1분봉 격자 기준)."""

    t: I64  # 봉 시작 epoch 분
    o: F
    h: F
    low: F
    c: F
    v: F
    last: I64


def bars(m: Minutes, minutes: int) -> Bars:
    """1분봉을 UTC `minutes` 분 경계로 묶는다 (끝나지 않은 마지막 봉은 버린다)."""
    idx = np.arange(len(m), dtype=np.int64)
    if minutes == 1:
        return Bars(m.t0 + idx, m.o, m.h, m.low, m.c, m.v, idx)
    skip = (-m.t0) % minutes
    n = (len(m) - skip) // minutes
    a, b = skip, skip + n * minutes

    def shape(x: F) -> F:
        return x[a:b].reshape(n, minutes)

    return Bars(
        m.t0 + skip + np.arange(n, dtype=np.int64) * minutes,
        shape(m.o)[:, 0].copy(),
        shape(m.h).max(axis=1),
        shape(m.low).min(axis=1),
        shape(m.c)[:, -1].copy(),
        shape(m.v).sum(axis=1),
        skip + np.arange(n, dtype=np.int64) * minutes + minutes - 1,
    )


def _recursive(x: F, alpha: float) -> F:
    """y[i] = y[i-1] + alpha × (x[i] − y[i-1]), y[0] = x[0] (앞에서부터만 — 뒤를 잘라도 값이 같다)."""
    out = np.empty(len(x))
    if len(x) == 0:
        return out
    y = float(x[0])
    xs = x.tolist()
    for i, xi in enumerate(xs):
        y += alpha * (xi - y)
        out[i] = y
    return out


def ema(x: F, n: int) -> F:
    return _recursive(x, 2.0 / (n + 1))


def wilder(x: F, n: int) -> F:
    return _recursive(x, 1.0 / n)


def atr(h: F, low: F, c: F, n: int = 14) -> F:
    pc = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(h - low, np.maximum(np.abs(h - pc), np.abs(low - pc)))
    return wilder(tr, n)


def rsi(c: F, n: int) -> F:
    d = np.diff(c, prepend=c[0])
    up = wilder(np.maximum(d, 0.0), n)
    dn = wilder(np.maximum(-d, 0.0), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(up + dn > 0, 100.0 * up / (up + dn), 50.0)


def _roll(x: F, n: int, fn: Callable[..., F]) -> F:
    """x[i-n+1 .. i] 에 fn (모자라면 nan)."""
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1 :] = fn(sliding_window_view(x, n), axis=1)
    return out


def _shift(x: F, k: int) -> F:
    """x[i-k] (앞은 nan)."""
    out = np.full(len(x), np.nan)
    if k < len(x):
        out[k:] = x[: len(x) - k]
    return out


def _ret(c: F, k: int) -> F:
    with np.errstate(divide="ignore", invalid="ignore"):
        return c / _shift(c, k) - 1.0


def vwap_dist(b: Bars) -> F:
    """거래일(UTC 자정 = KST 09:00 시작) VWAP 대비 종가 거리. 그날 거래량이 아직 0 이면 nan."""
    pv = (b.h + b.low + b.c) / 3.0 * b.v
    day = b.t // DAY
    start = np.r_[True, day[1:] != day[:-1]]
    grp = np.cumsum(start) - 1
    cpv = np.cumsum(pv)
    cv = np.cumsum(b.v)
    base_pv = (cpv - pv)[start][grp]
    base_v = (cv - b.v)[start][grp]
    with np.errstate(divide="ignore", invalid="ignore"):
        vw = (cpv - base_pv) / (cv - base_v)
        return np.where(cv - base_v > 0, (b.c - vw) / b.c, np.nan)


@dataclass
class Indicators:
    ema20: F
    ema60: F
    atr: F
    vol_ratio: F


def indicators(b: Bars) -> Indicators:
    with np.errstate(divide="ignore", invalid="ignore"):
        vr = b.v / _shift(_roll(b.v, 20, np.mean), 1)
    return Indicators(ema(b.c, 20), ema(b.c, 60), atr(b.h, b.low, b.c), vr)


FEATURES = (
    "ret_1", "ret_3", "ret_6", "ret_12", "ret_24", "ret_48",
    "ema5_dist", "ema20_dist", "ema60_dist", "ema20_60",
    "rsi7", "rsi14", "macd_hist",
    "atr_pct", "bb_width", "ret_std20",
    "vol_ratio", "value_ratio",
    "hi20_atr", "lo20_atr", "hi60_atr", "lo60_atr", "vwap_dist",
    "btc_ret_1m", "btc_ret_5m", "btc_ret_15m", "btc_ret_60m", "btc_atr_pct", "rel_btc_12",
    "hour_kst", "weekday_kst",
)  # fmt: skip


def own_features(b: Bars, ind: Indicators, rows: I64) -> dict[str, F]:
    """판단 봉 자체의 입력값 (rows 위치만)."""
    c = b.c
    out: dict[str, F] = {}
    for k in (1, 3, 6, 12, 24, 48):
        out[f"ret_{k}"] = _ret(c, k)[rows]
    cr = c[rows]
    with np.errstate(divide="ignore", invalid="ignore"):
        out["ema5_dist"] = (cr - ema(c, 5)[rows]) / cr
        out["ema20_dist"] = (cr - ind.ema20[rows]) / cr
        out["ema60_dist"] = (cr - ind.ema60[rows]) / cr
        out["ema20_60"] = (ind.ema20[rows] - ind.ema60[rows]) / cr
        out["rsi7"] = rsi(c, 7)[rows]
        out["rsi14"] = rsi(c, 14)[rows]
        macd = ema(c, 12) - ema(c, 26)
        out["macd_hist"] = (macd - ema(macd, 9))[rows] / cr
        a = ind.atr[rows]
        out["atr_pct"] = a / cr
        sd = _roll(c, 20, np.std)[rows]
        out["bb_width"] = 4.0 * sd / _roll(c, 20, np.mean)[rows]
        out["ret_std20"] = _roll(_ret(c, 1), 20, np.std)[rows]
        out["vol_ratio"] = ind.vol_ratio[rows]
        val = c * b.v
        out["value_ratio"] = val[rows] / _shift(_roll(val, 20, np.mean), 1)[rows]
        for n in (20, 60):
            out[f"hi{n}_atr"] = (_roll(b.h, n, np.max)[rows] - cr) / a
            out[f"lo{n}_atr"] = (cr - _roll(b.low, n, np.min)[rows]) / a
    out["vwap_dist"] = vwap_dist(b)[rows]
    kst = b.t[rows] + 9 * 60
    out["hour_kst"] = ((kst // 60) % 24).astype(np.float64)
    out["weekday_kst"] = (((kst // DAY) + 3) % 7).astype(np.float64)  # 1970-01-01 = 목요일 → 월요일 0
    return out


# ---------------------------------------------------------------- 정답 (트리플 배리어)


@dataclass
class Labels:
    net: dict[float, F]  # 슬리피지별 비용 차감 순수익
    outcome: npt.NDArray[np.int8]  # 1 목표, -1 손절, 0 시간 초과
    exit_idx: I64  # 청산한 1분봉 위치


def barrier(m: Minutes, entry: I64, tp: F, sl: F, hold: int) -> Labels:
    """entry 위치 1분봉 시가로 들어가 hold 분 안에 tp·sl 중 먼저 닿는 곳에서 나온다 (entry + hold − 1 < len 이어야 한다)."""
    n = len(entry)
    exit_px = np.full(n, np.nan)
    outcome = np.zeros(n, dtype=np.int8)
    exit_idx = entry + hold - 1
    open_ = np.ones(n, dtype=bool)
    for k in range(hold):
        i = entry + k
        if k > 0:
            o = m.o[i]
            gap_up = open_ & (o >= tp)
            gap_dn = open_ & (o <= sl)
            for mask, px, oc in ((gap_dn, o, -1), (gap_up, o, 1)):
                exit_px[mask] = px[mask]
                outcome[mask] = oc
                exit_idx[mask] = i[mask]
                open_ &= ~mask
        hit_sl = open_ & (m.low[i] <= sl)  # 같은 봉에서 둘 다 닿으면 손절
        exit_px[hit_sl] = sl[hit_sl]
        outcome[hit_sl] = -1
        exit_idx[hit_sl] = i[hit_sl]
        open_ &= ~hit_sl
        hit_tp = open_ & (m.h[i] >= tp)
        exit_px[hit_tp] = tp[hit_tp]
        outcome[hit_tp] = 1
        exit_idx[hit_tp] = i[hit_tp]
        open_ &= ~hit_tp
    last = entry + hold - 1
    exit_px[open_] = m.c[last[open_]]
    ref = m.o[entry]
    net = {s: exit_px * (1 - s) * (1 - FEE) / (ref * (1 + s) * (1 + FEE)) - 1.0 for s in SLIPS}
    return Labels(net, outcome, exit_idx)


# ---------------------------------------------------------------- 데이터셋


@dataclass
class Dataset:
    market: str
    kind: str
    ts: I64  # 판단 시각 = 판단 봉이 끝난 시각 (epoch 분 UTC)
    x: dict[str, F]
    btc_ok: B
    r1: B
    r2: B
    net10: F
    net20: F
    y: npt.NDArray[np.int8]
    outcome: npt.NDArray[np.int8]
    exit_ts: I64  # 청산 1분봉이 끝난 시각
    stats: dict[str, Any] = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.ts)


def _quality(m: Minutes) -> F:
    """판단 1분봉까지 최근 60분 중 채운 봉 비율."""
    filled = (~m.real).astype(np.float64)
    return _roll(filled, QUALITY_WINDOW, np.mean)


def build(m: Minutes, btc: Minutes, market: str, kind: Kind, start: int = DATA_START) -> Dataset:
    """m·btc 는 같은 격자(t0·길이)여야 한다. start(epoch 분) 이후에 끝나는 판단 봉만."""
    if m.t0 != btc.t0 or len(m) != len(btc):
        raise ValueError("마켓과 BTC 의 1분봉 격자가 다르다 (같은 구간으로 자른다)")
    b = bars(m, kind.minutes)
    ind = indicators(b)
    d = b.last  # 판단 봉의 마지막 1분봉
    entry = d + 1
    n1 = len(m)
    rt_cost = 2 * (FEE + SLIPS[0])
    with np.errstate(invalid="ignore"):
        cost_ok = kind.tp * ind.atr / b.c >= COST_MULT * rt_cost
    q = _quality(m)
    ok = (entry + kind.hold - 1 < n1) & (b.t + kind.minutes >= start) & cost_ok
    ok &= np.isfinite(ind.atr) & (ind.atr > 0)
    idx = np.flatnonzero(ok)
    di = d[idx]
    good = m.real[di] & m.real[np.minimum(di + 1, n1 - 1)] & (q[di] <= QUALITY_MAX_FILLED)
    rows = idx[good]
    di, ei = d[rows], entry[rows]

    # 규칙 (판단 봉 시간 틀)
    prev_hi20 = _shift(_roll(b.h, 20, np.max), 1)
    with np.errstate(invalid="ignore"):
        r1 = (b.c > prev_hi20) & (ind.vol_ratio >= 1.5)
        r2 = (
            (ind.ema20 > ind.ema60)
            & (_shift(b.low, 1) <= _shift(ind.ema20, 1) + 0.25 * ind.atr)
            & (b.c > _shift(b.h, 1))
            & (b.c > ind.ema20)
        )

    # BTC 필터: 판단 시각에 끝난 가장 최근 BTC 5분봉의 EMA20 > EMA60, 최근 60분 고점 대비 −3% 미만 하락
    b5 = bars(btc, 5)
    e20, e60 = ema(b5.c, 20), ema(b5.c, 60)
    k5 = np.searchsorted(b5.last, di, side="right") - 1  # last ≤ d 인 마지막 5분봉
    trend = np.where(k5 >= 0, e20[np.maximum(k5, 0)] > e60[np.maximum(k5, 0)], False)
    with np.errstate(divide="ignore", invalid="ignore"):
        dd = btc.c[di] / _roll(btc.h, 60, np.max)[di] - 1.0
    btc_ok = trend & (dd > BTC_DRAWDOWN)

    x = own_features(b, ind, rows)
    with np.errstate(divide="ignore", invalid="ignore"):
        for k in (1, 5, 15, 60):
            x[f"btc_ret_{k}m"] = _ret(btc.c, k)[di]
        bb = bars(btc, kind.minutes)
        x["btc_atr_pct"] = (atr(bb.h, bb.low, bb.c) / bb.c)[rows]
        x["rel_btc_12"] = x["ret_12"] - _ret(bb.c, 12)[rows] if market != BTC else np.full(len(rows), np.nan)
    x = {k: x[k] for k in FEATURES}

    a = ind.atr[rows]
    ref = m.o[ei]
    lab = barrier(m, ei, ref + kind.tp * a, ref - kind.sl * a, kind.hold)
    net10, net20 = lab.net[SLIPS[0]], lab.net[SLIPS[1]]
    return Dataset(
        market,
        kind.name,
        b.t[rows] + kind.minutes,
        x,
        btc_ok,
        r1[rows],
        r2[rows],
        net10,
        net20,
        (net10 > 0).astype(np.int8),
        lab.outcome,
        m.t0 + lab.exit_idx + 1,
        {"bars": int(np.sum(b.t + kind.minutes >= start)), "cost_ok": int(ok.sum()), "rows": len(rows)},
    )


def common(ms: dict[str, Minutes], start: int = WARMUP_START) -> dict[str, Minutes]:
    """모든 마켓을 같은 격자로 자른다 (start ~ 가장 이른 마지막 봉)."""
    end = min(x.t0 + len(x) for x in ms.values())
    return {k: v.slice(start, end) for k, v in ms.items()}


# ---------------------------------------------------------------- 저장·요약


def periods(ts: I64) -> dict[str, B]:
    return {
        "train": ts <= TRAIN_END,
        "valid": (ts > TRAIN_END) & (ts <= FINAL_START),
        "final": (ts > FINAL_START) & (ts <= FINAL_END),
    }


def summarize(ds: Dataset) -> dict[str, Any]:
    """후보 수와 정답 분포. **최종 확인 구간은 행 수만** 센다 (정답·성과를 보지 않는다)."""
    p = periods(ds.ts)
    seen = p["train"] | p["valid"]
    out: dict[str, Any] = {"market": ds.market, "kind": ds.kind, **ds.stats}
    out["rows_by_period"] = {k: int(v.sum()) for k, v in p.items()}
    groups = {
        "all": np.ones(len(ds), dtype=bool),
        "btc_ok": ds.btc_ok,
        "R1": ds.r1,
        "R2": ds.r2,
        "R1+btc": ds.r1 & ds.btc_ok,
        "R2+btc": ds.r2 & ds.btc_ok,
    }
    g_out: dict[str, Any] = {}
    for name, g in groups.items():
        s = g & seen
        n = int(s.sum())
        g_out[name] = {
            "rows_2019_2025_11": n,
            "rows_final": int((g & p["final"]).sum()),
            "pos_rate": round(float(ds.y[s].mean()), 4) if n else None,
            "mean_net10": round(float(ds.net10[s].mean()), 5) if n else None,
            "mean_net20": round(float(ds.net20[s].mean()), 5) if n else None,
            "tp_rate": round(float((ds.outcome[s] == 1).mean()), 4) if n else None,
            "sl_rate": round(float((ds.outcome[s] == -1).mean()), 4) if n else None,
        }
    out["groups"] = g_out
    return out


def save_dataset(out_dir: Path, ds: Dataset) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{ds.market}-{ds.kind}.npz"
    np.savez_compressed(
        p,
        ts=ds.ts,
        x=np.column_stack([ds.x[k] for k in FEATURES]).astype(np.float32)
        if len(ds)
        else np.zeros((0, len(FEATURES)), np.float32),
        features=np.array(FEATURES),
        btc_ok=ds.btc_ok,
        r1=ds.r1,
        r2=ds.r2,
        net10=ds.net10,
        net20=ds.net20,
        y=ds.y,
        outcome=ds.outcome,
        exit_ts=ds.exit_ts,
    )
    return p


def _pct(v: float | None, d: int = 1) -> str:
    return "—" if v is None else f"{v * 100:.{d}f}%"


def report_markdown(summaries: list[dict[str, Any]]) -> str:
    out = [
        "# 코인 분봉 ML 시험 M-2 — 데이터셋 요약",
        "",
        "정답 분포·평균 순수익은 2019-01 ~ 2025-11 만 (최종 확인 구간은 행 수만 셌다). 한 번에 한 포지션 처리 전 (겹치는 후보 포함).",
        "",
    ]
    for s in summaries:
        rp = s["rows_by_period"]
        out += [
            f"## {s['market']} · {s['kind']}",
            "",
            f"판단 봉 {s['bars']:,} → 비용 필터 통과 {s['cost_ok']:,} → 자격(빈 분) 통과 {s['rows']:,}"
            f" (학습 {rp['train']:,} · 검증 {rp['valid']:,} · 최종 {rp['final']:,})",
            "",
            "| 묶음 | 행 (2019~2025-11) | 행 (최종) | 순수익>0 | 평균 순수익 10bp | 20bp | 목표 | 손절 |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for name, g in s["groups"].items():
            out.append(
                f"| {name} | {g['rows_2019_2025_11']:,} | {g['rows_final']:,} | {_pct(g['pos_rate'])} | "
                f"{_pct(g['mean_net10'], 3)} | {_pct(g['mean_net20'], 3)} | {_pct(g['tp_rate'])} | {_pct(g['sl_rate'])} |"
            )
        out.append("")
    return "\n".join(out)


def run(minutes_dir: Path, out_dir: Path, markets: tuple[str, ...] = (BTC, "KRW-ETH")) -> Path:
    ms = common({mk: read_minutes(minutes_dir / f"{mk}.csv.gz") for mk in markets})
    summaries = []
    for mk in markets:
        for kind in KINDS.values():
            ds = build(ms[mk], ms[BTC], mk, kind)
            save_dataset(out_dir, ds)
            summaries.append(summarize(ds))
    (out_dir / "summary.json").write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "report.md").write_text(report_markdown(summaries), encoding="utf-8")
    return out_dir
