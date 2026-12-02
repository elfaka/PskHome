"""코인 분봉 ML 시험 평가 — M-3 규칙만 쓴 기준선 (`trader research crypto-ml-baseline`), M-4 도 같은 계산을 쓴다.

- 조합: {S, D} × {R1, R2}, 마켓별. 후보 = 규칙 & BTC 필터 (비용 필터·빈 분 자격은 데이터셋에서 이미 걸렀다).
- **한 번에 한 포지션**: 시간 순으로, 앞 거래의 청산 시각 전에 나온 후보는 버린다.
- 성과는 슬리피지 10bp·20bp 둘 다. 누적 순수익·최대 낙폭은 매 거래 자금 전액(복리) 기준.
- 구간: 첫 학습 2019-01~2020-12, 검증 6개월 10칸 (2021-01~2025-11), 합계 2019-01~2025-11.
  **최종 확인 구간(2025-12~2026-11)은 여기서 계산하지 않는다** (M-4 에서 고른 조합만 한 번).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from trader.clock import KST
from trader.research.crypto_ml import DATA_START, FEE, FINAL_START, SLIPS, TRAIN_END, _epoch_min

F = npt.NDArray[np.float64]
B = npt.NDArray[np.bool_]
I64 = npt.NDArray[np.int64]

MARKETS = ("KRW-BTC", "KRW-ETH")
KIND_NAMES = ("S", "D")
RULES = ("R1", "R2")


def _valid_folds() -> list[tuple[str, int, int]]:
    out = []
    for y in range(2021, 2026):
        for h, (m0, m1) in enumerate(((1, 7), (7, 13))):
            start = _epoch_min(y, m0, 1)
            end = _epoch_min(y + 1, 1, 1) if m1 == 13 else _epoch_min(y, m1, 1)
            out.append((f"{y}H{h + 1}", start, min(end, FINAL_START)))
    return out


VALID_FOLDS = _valid_folds()  # 2025H2 는 2025-07-01 ~ 2025-11-30 (5개월)
SEGMENTS: list[tuple[str, int, int]] = [
    ("학습 2019-2020", DATA_START, TRAIN_END),
    *VALID_FOLDS,
    ("검증 합계 2021-01~2025-11", TRAIN_END, FINAL_START),
    ("전체 2019-01~2025-11", DATA_START, FINAL_START),
]


@dataclass
class Loaded:
    market: str
    kind: str
    ts: I64
    x: npt.NDArray[np.float32]
    features: list[str]
    btc_ok: B
    r1: B
    r2: B
    net10: F
    net20: F
    y: npt.NDArray[np.int8]
    outcome: npt.NDArray[np.int8]
    exit_ts: I64

    def __len__(self) -> int:
        return len(self.ts)


def load(path: Path, market: str, kind: str) -> Loaded:
    z = np.load(path)
    return Loaded(
        market,
        kind,
        z["ts"],
        z["x"],
        [str(s) for s in z["features"]],
        z["btc_ok"],
        z["r1"],
        z["r2"],
        z["net10"],
        z["net20"],
        z["y"],
        z["outcome"],
        z["exit_ts"],
    )


def take_one_at_a_time(ts: I64, exit_ts: I64, mask: B) -> I64:
    """mask 후보 중 한 번에 한 포지션으로 실제로 잡히는 위치 (ts 오름차순 가정). 진입은 ts, 청산 exit_ts — 다음 진입은 ts ≥ 직전 exit_ts."""
    out: list[int] = []
    free = np.iinfo(np.int64).min
    for i in np.flatnonzero(mask).tolist():
        t = int(ts[i])
        if t >= free:
            out.append(i)
            free = int(exit_ts[i])
    return np.array(out, dtype=np.int64)


def gross_from_net(net: F, slip: float) -> F:
    """비용 전 수익률 (청산가/진입 기준가 − 1)."""
    return (1 + net) * (1 + slip) * (1 + FEE) / ((1 - slip) * (1 - FEE)) - 1


def _mdd(net: F) -> float:
    if len(net) == 0:
        return 0.0
    eq = np.cumprod(1 + net)
    peak = np.maximum.accumulate(np.r_[1.0, eq])[1:]
    return float((eq / peak - 1).min())


def trade_stats(net: F, ts: I64, slip: float, days: float) -> dict[str, Any]:
    n = len(net)
    if n == 0:
        return {"trades": 0}
    win, loss = net[net > 0], net[net <= 0]
    gross = gross_from_net(net, slip)
    gl = float(-loss.sum())
    return {
        "trades": n,
        "win_rate": float((net > 0).mean()),
        "avg_win": float(win.mean()) if len(win) else 0.0,
        "avg_loss": float(loss.mean()) if len(loss) else 0.0,
        "expectancy": float(net.mean()),
        "gross_mean": float(gross.mean()),
        "cost_mean": float((gross - net).mean()),
        "cum_net": float(np.prod(1 + net) - 1),
        "profit_factor": float(win.sum() / gl) if gl > 0 else None,
        "mdd": _mdd(net),
        "trades_per_day": n / days if days > 0 else None,
    }


def monthly(net: F, ts: I64) -> dict[str, float]:
    """월별 복리 순수익 (KST 거래일 기준 달 = UTC 날짜의 달)."""
    out: dict[str, float] = {}
    for r, t in zip(net.tolist(), ts.tolist(), strict=True):
        k = datetime.fromtimestamp(t * 60, UTC).strftime("%Y-%m")
        out[k] = (1 + out.get(k, 0.0)) * (1 + r) - 1
    return out


def rule_mask(d: Loaded, rule: str) -> B:
    r = d.r1 if rule == "R1" else d.r2
    return r & d.btc_ok


def evaluate(d: Loaded, picked: I64) -> dict[str, Any]:
    """잡힌 거래를 구간별로 (최종 확인 구간 거래는 넣지 않는다)."""
    ts = d.ts[picked]
    keep = ts <= FINAL_START
    picked, ts = picked[keep], ts[keep]
    out: dict[str, Any] = {"segments": {}, "monthly10": monthly(d.net10[picked], ts)}
    for name, a, b in SEGMENTS:
        s = (ts > a) & (ts <= b)
        days = (b - a) / 1440
        out["segments"][name] = {
            "10bp": trade_stats(d.net10[picked][s], ts[s], SLIPS[0], days),
            "20bp": trade_stats(d.net20[picked][s], ts[s], SLIPS[1], days),
        }
    return out


def baseline(dataset_dir: Path) -> list[dict[str, Any]]:
    res = []
    for mk in MARKETS:
        for kind in KIND_NAMES:
            d = load(dataset_dir / f"{mk}-{kind}.npz", mk, kind)
            for rule in RULES:
                picked = take_one_at_a_time(d.ts, d.exit_ts, rule_mask(d, rule))
                res.append({"market": mk, "kind": kind, "rule": rule, **evaluate(d, picked)})
    return res


def _p(v: float | None, d: int = 2) -> str:
    return "—" if v is None else f"{v * 100:+.{d}f}%"


def report_markdown(res: list[dict[str, Any]], dataset_dir: Path) -> str:
    out = [
        "# 코인 분봉 ML 시험 M-3 — 규칙만 쓴 기준선",
        "",
        f"데이터셋 `{dataset_dir.name}`. 후보 = 규칙 & BTC 필터 & 비용 필터, 한 번에 한 포지션. 최종 확인 구간(2025-12~)은 계산하지 않았다.",
        "",
        "## 요약 (전체 2019-01~2025-11 · 검증 합계 2021-01~2025-11)",
        "",
        "| 마켓 | 정답 | 규칙 | 구간 | 거래 | 승률 | 거래당 순 10bp | 20bp | 비용 전 | 누적 10bp | PF | 최대 낙폭 | 하루 거래 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in res:
        for seg in ("전체 2019-01~2025-11", "검증 합계 2021-01~2025-11"):
            a, b = r["segments"][seg]["10bp"], r["segments"][seg]["20bp"]
            if a["trades"] == 0:
                out.append(
                    f"| {r['market']} | {r['kind']} | {r['rule']} | {'전체' if seg.startswith('전체') else '검증'} | 0 | | | | | | | | |"
                )
                continue
            pf = "—" if a["profit_factor"] is None else f"{a['profit_factor']:.2f}"
            out.append(
                f"| {r['market']} | {r['kind']} | {r['rule']} | {'전체' if seg.startswith('전체') else '검증'} | {a['trades']:,} | {a['win_rate'] * 100:.1f}% | "
                f"{_p(a['expectancy'], 3)} | {_p(b['expectancy'], 3)} | {_p(a['gross_mean'], 3)} | {_p(a['cum_net'], 1)} | "
                f"{pf} | {_p(a['mdd'], 1)} | {a['trades_per_day']:.2f} |"
            )
    out += [
        "",
        "## 구간별 거래당 순수익 (10bp) — 학습·검증 6개월 칸",
        "",
        "| 마켓·정답·규칙 | " + " | ".join(n for n, _, _ in SEGMENTS[: 1 + len(VALID_FOLDS)]) + " |",
        "|---|" + "---|" * (1 + len(VALID_FOLDS)),
    ]
    for r in res:
        cells = []
        for n, _, _ in SEGMENTS[: 1 + len(VALID_FOLDS)]:
            a = r["segments"][n]["10bp"]
            cells.append("—" if a["trades"] == 0 else f"{_p(a['expectancy'], 2)} ({a['trades']})")
        out.append(f"| {r['market']} {r['kind']} {r['rule']} | " + " | ".join(cells) + " |")
    out.append("")
    return "\n".join(out)


def run_baseline(dataset_dir: Path, out_root: Path) -> Path:
    res = baseline(dataset_dir)
    d = out_root / f"crypto-ml-baseline-{datetime.now(KST).strftime('%Y%m%d-%H%M%S')}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    (d / "report.md").write_text(report_markdown(res, dataset_dir), encoding="utf-8")
    return d


def latest_dataset(root: Path) -> Path | None:
    ds = sorted(p for p in root.glob("crypto-ml-dataset-*") if p.is_dir())
    return ds[-1] if ds else None
