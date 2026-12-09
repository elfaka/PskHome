"""스윙 트레일링 익절 검증 (`trader swing trailing`) — 진입은 고정하고 청산만 바꿔 비교 (2026-12-01 사용자 승인, 결과 전에 고정).

진입: 판단일 거래대금 상위 300(60일 평균) 중 RSI14 < 30 → 다음 거래일 시가 매수. 같은 종목은 보유 중 다시 사지 않는다.

청산 (`RULES`, 늘리지 않는다)
| 이름 | 규칙 | 최대 보유 |
|---|---|---|
| B0 | 손절 2 ATR · 목표 4 ATR (S-2b 최종 확인 통과 설정) | 20일 |
| T1 | 최고 수익률(종가) ≥ 10% 면 종가 < 5일선, 5~10% 면 종가 < 5일선×0.98 → 다음 날 시가 매도. 손절 없음 | 60일 |
| T2 | T1 + 손절 2 ATR | 60일 |
| T3 | 손절 2 ATR + T1 트레일링 (목표 없음) | 20일 |

- 손절: 장중 저가가 닿으면 손절가(원 단위 올림), 다음 날부터 시가가 이미 아래면 그 시가. 같은 날 손절·목표 둘 다면 손절 (exits.py 와 같다)
- 트레일링은 종가로 판단하고 다음 날 시가에 판다 (일봉으로는 장중 고가와 5일선 이탈의 순서를 알 수 없다)
- 최대 보유일(매수일 포함)까지 안 팔리면 그날 종가. 데이터가 끝나 청산되지 않은 거래는 뺀다

평가: 같은 기간(매수일 시가 → 청산일 종가) 코스피200 ETF 대비 거래당 초과 수익. 판정 1 = 2003-01 ~ 2014-06 진입
(이 설정에 처음 쓰는 기간), 판정 2 = 2014-07 ~ 진입. 합격: 두 기간 모두 스트레스 슬리피지(20bp) 초과 수익이 B0 보다 크고 0 보다 크다.
한계: 상장폐지 종목이 없다 (끝까지 들고 있다 망한 종목이 빠져 손절 없는 T1 에 유리). 거래당 근사 (동시 보유·자금 배분 없음).
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from trader.clock import KST
from trader.ml.labels import LabelParams
from trader.swing.backtest import Index, liquidity_top
from trader.swing.daily import Daily, _rolling_mean, clean, indicators

F = npt.NDArray[np.float64]

STOP, TAKE, TRAIL, TIMEOUT = "손절", "목표", "트레일링", "만료"
KINDS = (STOP, TAKE, TRAIL, TIMEOUT)
RSI_MAX = 30.0
UNIVERSE_TOP = 300
SPLIT = 20140701
START = 20030101
TIER_HIGH, TIER_LOW, BUFFER = 0.10, 0.05, 0.98
GIVEBACK_FROM = 0.05


@dataclass(frozen=True)
class Rule:
    key: str
    hold: int
    stop_mult: float | None = None
    take_mult: float | None = None
    trailing: bool = False

    @property
    def name(self) -> str:
        parts = []
        if self.stop_mult is not None:
            parts.append(f"손절 {self.stop_mult:g} ATR")
        if self.take_mult is not None:
            parts.append(f"목표 {self.take_mult:g} ATR")
        if self.trailing:
            parts.append("트레일링(10%·5일선 / 5%·5일선−2%)")
        return f"{self.key}: {' · '.join(parts) or '보유만'}, 최대 {self.hold}일"


RULES: tuple[Rule, ...] = (
    Rule("B0", 20, 2.0, 4.0),
    Rule("T1", 60, None, None, True),
    Rule("T2", 60, 2.0, None, True),
    Rule("T3", 20, 2.0, None, True),
)


@dataclass(frozen=True)
class Exit:
    idx: int  # 청산일 위치
    price: float
    kind: str
    peak: float  # 보유 중 최고 종가 수익률 (매수가 대비)


def simulate(d: Daily, atr: F, sma5: F, i: int, rule: Rule) -> Exit | None:
    """판단일 i 장 마감 신호 → i+1 시가 매수 → 규칙대로 청산. 살 수 없거나 데이터가 끝나면 None."""
    n = len(d)
    j0 = i + 1
    if j0 >= n:
        return None
    ent = float(d.open[j0])
    if not ent > 0:
        return None
    stop = take = math.nan
    if rule.stop_mult is not None or rule.take_mult is not None:
        a = float(atr[i])
        if not (math.isfinite(a) and a > 0):
            return None
        if rule.stop_mult is not None:
            stop = math.ceil(ent - a * rule.stop_mult - 1e-9)
        if rule.take_mult is not None:
            take = math.floor(ent + a * rule.take_mult + 1e-9)
    peak = -math.inf
    pending = False
    last = j0 + rule.hold - 1
    for k in range(j0, min(last, n - 1) + 1):
        o, h, lo, c = float(d.open[k]), float(d.high[k]), float(d.low[k]), float(d.close[k])
        if k > j0:
            if pending:
                return Exit(k, o, TRAIL, peak)
            if o <= stop:
                return Exit(k, o, STOP, peak)
            if o >= take:
                return Exit(k, o, TAKE, peak)
        if lo <= stop:
            return Exit(k, stop, STOP, max(peak, c / ent - 1))
        if h >= take:
            return Exit(k, take, TAKE, max(peak, c / ent - 1))
        peak = max(peak, c / ent - 1)
        if k == last:
            return Exit(k, c, TIMEOUT, peak)
        if rule.trailing and math.isfinite(sma5[k]):
            pending = (peak >= TIER_HIGH and c < sma5[k]) or (
                TIER_LOW <= peak < TIER_HIGH and c < sma5[k] * BUFFER
            )
    return None  # 최대 보유일 전에 데이터가 끝났다 (아직 보유 중)


@dataclass(frozen=True)
class Trade:
    rule: str
    symbol: str
    signal: int
    entry_date: int
    exit_date: int
    entry: float
    exit: float
    kind: str
    days: int
    peak: float
    index_ret: float


def signals(d: Daily, rsi: F, eligible: npt.NDArray[np.bool_], start: int) -> npt.NDArray[np.intp]:
    with np.errstate(invalid="ignore"):
        return np.flatnonzero((rsi < RSI_MAX) & eligible & (d.date >= start))


def trades_for(
    d: Daily, eligible: npt.NDArray[np.bool_], index: Index, rules: Sequence[Rule], start: int
) -> list[Trade]:
    ind = indicators(d)
    sma5 = _rolling_mean(d.close, 5)
    sig = signals(d, ind.rsi, eligible, start)
    out: list[Trade] = []
    for rule in rules:
        busy_until = -1
        for i in sig.tolist():
            if i <= busy_until:
                continue  # 보유 중 (청산일 다음 판단일부터 다시 산다)
            ex = simulate(d, ind.atr, sma5, i, rule)
            if ex is None:
                continue
            busy_until = ex.idx
            ent_d, ex_d = int(d.date[i + 1]), int(d.date[ex.idx])
            idx_ret = float(index.ret(np.array([ent_d], dtype=np.int32), np.array([ex_d], dtype=np.int32))[0])
            out.append(
                Trade(
                    rule.key,
                    d.symbol,
                    int(d.date[i]),
                    ent_d,
                    ex_d,
                    float(d.open[i + 1]),
                    ex.price,
                    ex.kind,
                    ex.idx - i,
                    ex.peak,
                    idx_ret,
                )
            )
    return out


def net_returns(entry: F, exit_: F, p: LabelParams, slip_bps: float) -> F:
    """backtest.Trades.net 과 같은 계산."""
    slip = slip_bps / 10000
    cost_in = entry * (1 + slip) * (1 + float(p.commission_buy))
    got = exit_ * (1 - slip) * (1 - float(p.commission_sell) - float(p.sell_tax))
    return got / cost_in - 1


@dataclass(frozen=True)
class Stats:
    n: int
    win: float
    pf: float | None
    days: float
    net: float  # 10bp
    net_s: float  # 20bp
    excess: float
    excess_s: float
    worst5: float  # 20bp 순수익 하위 5%
    kinds: dict[str, float]
    giveback: float  # 최고 종가 수익 ≥ 5% 거래의 (최고 − 실현) 평균, 비용 전
    giveback_n: int


def stats(ts: Sequence[Trade], p: LabelParams, slips: tuple[float, float]) -> Stats | None:
    if not ts:
        return None
    ent = np.array([t.entry for t in ts])
    ex = np.array([t.exit for t in ts])
    idx = np.array([t.index_ret for t in ts])
    net = net_returns(ent, ex, p, slips[0])
    net_s = net_returns(ent, ex, p, slips[1])
    gains, losses = net_s[net_s > 0].sum(), -net_s[net_s < 0].sum()
    peak = np.array([t.peak for t in ts])
    gross = ex / ent - 1
    big = peak >= GIVEBACK_FROM
    kinds = [t.kind for t in ts]
    return Stats(
        n=len(ts),
        win=float((net_s > 0).mean()),
        pf=float(gains / losses) if losses > 0 else None,
        days=float(np.mean([t.days for t in ts])),
        net=float(net.mean()),
        net_s=float(net_s.mean()),
        excess=float(np.nanmean(net - idx)),
        excess_s=float(np.nanmean(net_s - idx)),
        worst5=float(np.percentile(net_s, 5)),
        kinds={k: kinds.count(k) / len(ts) for k in KINDS},
        giveback=float(np.mean(peak[big] - gross[big])) if big.any() else math.nan,
        giveback_n=int(big.sum()),
    )


@dataclass(frozen=True)
class Result:
    rules: tuple[Rule, ...]
    periods: dict[str, tuple[int, int | None]]
    stats: dict[str, dict[str, Stats | None]]  # 기간 → 규칙 → 통계
    passed: dict[str, dict[str, bool]]
    params: dict[str, str]
    slips: tuple[float, float]
    symbols: int
    first_date: int
    last_date: int
    started: str


def _checks(st: dict[str, dict[str, Stats | None]], rule: str) -> dict[str, bool]:
    out = {}
    for per in ("p1", "p2"):
        s, b = st[per][rule], st[per]["B0"]
        out[f"{per}_beats_b0"] = bool(s and b and s.excess_s > b.excess_s)
        out[f"{per}_positive"] = bool(s and s.excess_s > 0)
    return out


def run_trailing(
    series: Sequence[Daily],
    index: Index,
    p: LabelParams,
    *,
    slips: tuple[float, float],
    start: int = START,
    split: int = SPLIT,
    universe_top: int = UNIVERSE_TOP,
    end_before: int | None = None,
    rules: Sequence[Rule] = RULES,
    progress: Callable[[str], None] | None = None,
) -> Result:
    say = progress or (lambda _m: None)
    started = datetime.now(KST).isoformat(timespec="seconds")
    cleaned = [c for c in (clean(d) for d in series) if len(c) > 0]
    if end_before is not None:
        cleaned = [_cut(d, end_before) for d in cleaned]
        cleaned = [d for d in cleaned if len(d) > 0]
    if not cleaned:
        raise ValueError("일봉이 없다")
    eligible = liquidity_top(cleaned, universe_top)
    say(f"종목 {len(cleaned)}개 · 그날 거래대금 상위 {universe_top} 계산 완료")
    trades: list[Trade] = []
    for n, (d, el) in enumerate(zip(cleaned, eligible, strict=True)):
        trades += trades_for(d, el, index, rules, start)
        if (n + 1) % 500 == 0:
            say(f"  거래 만드는 중 {n + 1}/{len(cleaned)}종목 ({len(trades)}건)")
    periods = {"p1": (start, split), "p2": (split, None)}
    st: dict[str, dict[str, Stats | None]] = {}
    for per, (lo, hi) in periods.items():
        st[per] = {
            r.key: stats(
                [
                    t
                    for t in trades
                    if t.rule == r.key and t.entry_date >= lo and (hi is None or t.entry_date < hi)
                ],
                p,
                slips,
            )
            for r in rules
        }
    passed = {r.key: _checks(st, r.key) for r in rules if r.key != "B0"}
    return Result(
        rules=tuple(rules),
        periods=periods,
        stats=st,
        passed=passed,
        params=p.as_dict(),
        slips=slips,
        symbols=len(cleaned),
        first_date=min(t.entry_date for t in trades) if trades else 0,
        last_date=max(t.exit_date for t in trades) if trades else 0,
        started=started,
    )


def _cut(d: Daily, end_before: int) -> Daily:
    from dataclasses import replace

    keep = d.date < end_before
    return replace(
        d,
        date=d.date[keep],
        open=d.open[keep],
        high=d.high[keep],
        low=d.low[keep],
        close=d.close[keep],
        volume=d.volume[keep],
    )


# ── 보고서 ───────────────────────────────────────────────────────────────────


def _pct(v: float | None, digits: int = 2) -> str:
    return "—" if v is None or not math.isfinite(v) else f"{v * 100:+.{digits}f}%"


def _ymd(v: int) -> str:
    s = str(v)
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


def report_markdown(r: Result) -> str:
    lo, hi = (f"{s:g}" for s in r.slips)
    names = {
        "p1": f"판정 1 ({_ymd(r.periods['p1'][0])} ~ {_ymd(r.periods['p1'][1] or 0)} 전 진입, 처음 쓰는 기간)",
        "p2": f"판정 2 ({_ymd(r.periods['p2'][0])} ~ 진입)",
    }
    out = [
        "# 스윙 트레일링 익절 검증",
        "",
        f"- 진입(고정): 그날 거래대금 상위 {UNIVERSE_TOP} 중 RSI14 < {RSI_MAX:g} → 다음 거래일 시가 매수 (종목 {r.symbols}개, 진입 {_ymd(r.first_date)} ~)",
        "- 비교: 같은 기간 코스피200 ETF(069500) 매수일 시가 → 청산일 종가 대비 거래당 초과 수익",
        f"- 비용: 수수료 매수 {r.params['commission_buy']} · 매도 {r.params['commission_sell']}, 거래세 {r.params['sell_tax']}, 슬리피지 {lo}bp / {hi}bp",
        f"- 합격(결과 전에 고정): 두 기간 모두 {hi}bp 초과 수익이 B0 보다 크고 0 보다 크다",
        "- 한계: 상장폐지 종목 없음 (손절 없는 T1 에 유리), 거래당 근사 (동시 보유·자금 배분 없음)",
        "",
        "## 청산 규칙",
        "",
        *[f"- {rule.name}" for rule in r.rules],
        "",
        "## 판정",
        "",
        "| 규칙 | 판정 1: B0 보다 큼 · 0 보다 큼 | 판정 2: B0 보다 큼 · 0 보다 큼 | 결과 |",
        "|---|---|---|---|",
    ]
    mark = {True: "✓", False: "✗"}
    for key, c in r.passed.items():
        ok = all(c.values())
        out.append(
            f"| {key} | {mark[c['p1_beats_b0']]} · {mark[c['p1_positive']]} "
            f"| {mark[c['p2_beats_b0']]} · {mark[c['p2_positive']]} | **{'통과' if ok else '실패'}** |"
        )
    for per in ("p1", "p2"):
        out += [
            "",
            f"## {names[per]}",
            "",
            f"| 규칙 | 거래 | 승률({hi}bp) | 손익비 | 평균 보유 | 순수익 {lo}bp | {hi}bp | 초과 {lo}bp | **초과 {hi}bp** | 최악 5% | 손절·목표·트레일링·만료 | 반납률 (건) |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|",
        ]
        for rule in r.rules:
            s = r.stats[per][rule.key]
            if s is None:
                out.append(f"| {rule.key} | 0 | | | | | | | | | | |")
                continue
            kinds = " · ".join(f"{s.kinds[k] * 100:.0f}%" for k in KINDS)
            pf = "—" if s.pf is None else f"{s.pf:.2f}"
            out.append(
                f"| {rule.key} | {s.n} | {s.win * 100:.0f}% | {pf} | {s.days:.1f}일 | {_pct(s.net)} | {_pct(s.net_s)} "
                f"| {_pct(s.excess)} | **{_pct(s.excess_s)}** | {_pct(s.worst5, 1)} | {kinds} | {_pct(s.giveback, 1)} ({s.giveback_n}) |"
            )
    out += [
        "",
        "## 읽는 법",
        "",
        "- 초과 수익은 같은 보유 기간 동안 ETF 를 들고 있었을 때보다 거래 한 번에 얼마나 더 벌었는지 (비용 차감)",
        "- 반납률: 보유 중 종가 수익이 한 번이라도 +5% 이상이었던 거래가 최고점 대비 얼마나 돌려주고 팔았는지 (비용 전, 낮을수록 덜 반납)",
        "- 보유가 긴 규칙은 같은 종목을 다시 살 기회가 줄어 거래 수가 적다",
        "",
    ]
    return "\n".join(out)


def save(out_dir: Path, r: Result) -> Path:
    d = out_dir / f"trailing-{datetime.now(KST).strftime('%Y%m%d-%H%M%S')}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "report.md").write_text(report_markdown(r), encoding="utf-8")
    payload: dict[str, Any] = {
        "started": r.started,
        "params": r.params,
        "slips": list(r.slips),
        "rules": [asdict(x) for x in r.rules],
        "periods": r.periods,
        "passed": r.passed,
        "stats": {per: {k: (asdict(s) if s else None) for k, s in v.items()} for per, v in r.stats.items()},
    }
    (d / "result.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return d
