"""명령줄.

trader run                     엔진 실행 (가상매매)
trader halt --reason "..."     킬스위치 켜기: 신규 주문 차단 + 실행 중 엔진이 미체결 일괄 취소
trader resume                  킬스위치 끄기
trader status                  잔고·포지션·미체결·킬스위치 상태 (JSON)
trader ml collect --symbols ...  학습용 1분봉 과거 기록을 data/minutes 에 모으기 (DB 불필요, --interval 1d 면 일봉 → data/daily)
trader ml train --commission-buy ... 가격 점수 모델 학습·날짜 순서 검증·보고서 (data/ml/<버전>/)
trader swing backtest --commission-buy ... 일봉 며칠 보유 백테스트, 코스피 대비 (data/swing/<버전>/)
trader swing portfolio --commission-buy ... 정해진 자금·동시 보유 한도로 계좌 시뮬레이션 (data/swing/portfolio-<시각>/)
trader swing breadth --commission-buy ... 시장 폭(과매도 종목 비율) 기준 지수 매수 검증 (data/swing/breadth-<시각>/)
trader swing trend --commission-buy ... 코스피200 ETF 월말 200일선 추세 전략 vs 단순 보유 (data/swing/trend-<시각>/)
trader swing factors --commission-buy ... 가격 팩터 4개 월별 5분위 검증 (data/swing/factors-<시각>/)
trader swing trailing --commission-buy ... 과매도 진입 고정, 트레일링 익절 vs ATR 손절·목표 (data/swing/trailing-<시각>/)
trader swing voltarget --commission-buy ... 코스피200 ETF 변동성 타깃팅 vs 단순 보유 (data/swing/voltarget-<시각>/)
trader swing shares                     상장 보통주 발행주식수 수집 (data/shares.csv)
trader swing tilt --commission-buy ...  코스피 시총 상위 200 저변동성 기울이기 vs 시총 가중 (data/swing/tilt-<시각>/)
trader swing crypto-collect             KRW-BTC·KRW-ETH 원화 일봉 수집 (data/crypto/)
trader swing crypto --commission-buy .. 코인 C1 추세·C2 모멘텀·C3 변동성 타깃 vs 단순 보유 (data/swing/crypto-<시각>/)

운영 설정(수수료·한도 등)은 DB 에 있다 — halt/resume/status 는 trader.env 의 DB 접속 정보만으로 동작한다.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import logging
import signal
import sys
from datetime import UTC, date, datetime
from typing import Any

from trader.config import BootSettings, load_env_values
from trader.logging_setup import setup_logging
from trader.storage.db import create_db_engine
from trader.storage.store import SqlTradingStore, jsonable

log = logging.getLogger("trader")


def _store(s: BootSettings) -> SqlTradingStore:
    return SqlTradingStore(create_db_engine(s.database_url.get_secret_value()))


def cmd_run(env: dict[str, Any]) -> int:
    from trader.app import build_engine

    async def main() -> int:
        engine = build_engine(env, explicit=tuple(env))
        s = engine.controls.current if engine.controls else None
        task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            # Windows 에서는 지원되지 않는다 — Ctrl+C 는 KeyboardInterrupt 로 들어온다
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(sig, lambda: task.cancel() if task else None)
        if s is not None:
            log.info(
                "engine starting",
                extra={"fields": {"mode": s.mode, "feed": s.feed, "pace": s.pace, "symbols": s.symbols}},
            )
        return await engine.run()

    try:
        return asyncio.run(main())
    except (KeyboardInterrupt, asyncio.CancelledError):
        log.info("stopped by signal")
        return 0


def cmd_halt(s: BootSettings, reason: str) -> int:
    from trader.risk.killswitch import KillSwitch

    KillSwitch(_store(s), 0).halt(reason, "cli", datetime.now(UTC))
    print("halted: 실행 중인 엔진이 다음 감시 주기에 미체결 주문을 일괄 취소한다")
    return 0


def cmd_resume(s: BootSettings) -> int:
    from trader.risk.killswitch import KillSwitch

    KillSwitch(_store(s), 0).resume("cli", datetime.now(UTC))
    print("resumed")
    return 0


def cmd_status(s: BootSettings) -> int:
    from sqlalchemy import select

    from trader.risk.killswitch import KEY
    from trader.storage import models as m

    store = _store(s)
    with store._engine.connect() as c:
        acc = c.execute(select(m.accounts.c.id).where(m.accounts.c.name == s.account_name)).scalar()
    if acc is None:
        print(json.dumps({"account": s.account_name, "exists": False}, ensure_ascii=False))
        return 1
    bal = store.load_balance(int(acc))
    out = {
        "account": s.account_name,
        "killswitch": store.get_engine_state(KEY) or {"halted": False},
        "cash": bal.cash,
        "positions": {
            k: {"qty": p.qty, "avg_price": p.avg_price, "realized_pnl": p.realized_pnl}
            for k, p in bal.positions.items()
        },
        "open_orders": [
            {
                "coid": o.client_order_id,
                "symbol": o.symbol,
                "side": o.side,
                "qty": o.qty,
                "filled": o.filled_qty,
                "status": o.status,
            }
            for o in store.list_open_orders(int(acc))
        ],
    }
    print(json.dumps(jsonable(out), ensure_ascii=False, indent=2))
    return 0


def cmd_ml_collect(args: argparse.Namespace) -> int:
    from pathlib import Path

    from trader.marketdata.stocksim_client import StockSimClient
    from trader.ml.collect import collect

    base_url = args.base_url or load_env_values().get("stocksim_base_url") or "https://elfaka.kr"
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    indexes = [s.strip().upper() for s in args.index.split(",") if s.strip()]
    since = date.fromisoformat(args.since) if args.since else None
    if args.universe == "common":
        from trader.ml.collect import common_stocks

        async def listed() -> list[dict[str, Any]]:
            c = StockSimClient(base_url, timeout_s=30.0)
            try:
                return await c.universe()
            finally:
                await c.close()

        common = common_stocks(asyncio.run(listed()))
        print(f"상장 보통주 {len(common)}종목 (스팩·우선주·ETF 제외)")
        symbols = sorted(set(symbols) | set(common))
    if args.shard:
        k, n = (int(x) for x in args.shard.split("/"))
        symbols = [s for i, s in enumerate(symbols) if i % n == k - 1]
        print(f"나눠 받기 {k}/{n}: {len(symbols)}종목")
    results = asyncio.run(
        collect(
            StockSimClient(base_url, timeout_s=15.0),
            symbols=symbols,
            indexes=indexes,
            out_dir=Path(args.out or ("data/daily" if args.interval == "1d" else "data/minutes")),
            since=since,
            max_pages=args.max_pages,
            pause_s=args.pause,
            interval=args.interval,
        )
    )
    return 1 if any(r.stopped.startswith("error") for r in results) else 0


def cmd_ml_train(args: argparse.Namespace) -> int:
    from decimal import Decimal
    from pathlib import Path

    from trader.ml.collect import file_for
    from trader.ml.dataset import Dataset, build_dataset
    from trader.ml.labels import LabelParams
    from trader.ml.train import run_grid, save_model

    def hm(v: str) -> Any:
        return datetime.strptime(v, "%H:%M").time()  # noqa: DTZ007 — 시각만 쓴다

    data = Path(args.data)
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()] or sorted(
        f.stem for f in (data / "stocks").glob("*.csv")
    )
    p = LabelParams(
        commission_buy=Decimal(args.commission_buy),
        commission_sell=Decimal(args.commission_sell),
        sell_tax=Decimal(args.sell_tax),
        slippage_bps=Decimal(args.slippage_bps),
        entry_start=hm(args.entry_start),
        entry_cutoff=hm(args.entry_cutoff),
        eod_exit=hm(args.eod_exit),
        atr_minutes=args.atr_minutes,
    )
    combos = [(Decimal(s), Decimal(t)) for s in args.atr_stops.split(",") for t in args.atr_takes.split(",")]
    since = date.fromisoformat(args.since) if args.since else None
    until = date.fromisoformat(args.until) if args.until else None
    missing = [s for s in symbols if not file_for(data, s, index=False).exists()]
    if missing:
        print(f"파일 없는 종목: {', '.join(missing)} (건너뜀)")
    cache = Path(args.out) / "dataset.npz"
    key = json.dumps(
        [symbols, p.as_dict(), [[str(a), str(b)] for a, b in combos], args.stride, args.since, args.until],
        sort_keys=True,
    )
    key_file = cache.with_suffix(".key")
    if (
        cache.exists()
        and key_file.exists()
        and key_file.read_text(encoding="utf-8") == key
        and not args.rebuild
    ):
        ds = Dataset.load(cache)
        print(f"저장해 둔 학습 데이터 사용: {cache} ({len(ds)}행)")
    else:
        ds = build_dataset(
            data, symbols, p, combos=combos, stride=args.stride, since=since, until=until, progress=print
        )
        ds.save(cache)
        key_file.write_text(key, encoding="utf-8")
    print(
        f"표본 {int((ds.sampled == 1).sum())}개 · 골든크로스 {int(ds.ma.sum())}개 · 배수 조합 {len(combos)}개"
    )
    try:
        g = run_grid(
            ds,
            p,
            slips=(float(args.slippage_bps), float(args.stress_slippage_bps)),
            holdout_frac=args.holdout_frac,
            folds=args.folds,
            wf_frac=args.wf_frac,
            min_trades=args.min_trades,
            progress=print,
        )
    except ValueError as e:
        print(f"학습하지 않음: {e}")
        return 1
    d = save_model(Path(args.out), ds, g, extra={"stride": args.stride})
    print(f"모델·보고서: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def cmd_swing_backtest(args: argparse.Namespace) -> int:
    from decimal import Decimal
    from pathlib import Path

    from trader.ml.labels import LabelParams
    from trader.swing.backtest import load_series, run, save

    def ymd(v: str) -> int:
        return int(date.fromisoformat(v).strftime("%Y%m%d"))

    p = LabelParams(
        commission_buy=Decimal(args.commission_buy),
        commission_sell=Decimal(args.commission_sell),
        sell_tax=Decimal(args.sell_tax),
        slippage_bps=Decimal(args.slippage_bps),
    )
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    try:
        series, index = load_series(Path(args.data), symbols)
        r = run(
            series,
            index,
            p,
            slips=(float(args.slippage_bps), float(args.stress_slippage_bps)),
            start=ymd(args.start),
            exclude_from=ymd(args.exclude_from),
            holdout_frac=args.holdout_frac,
            min_trades=args.min_trades,
            universe_top=args.universe_top,
            progress=print,
        )
    except ValueError as e:
        print(f"백테스트하지 않음: {e}")
        return 1
    d = save(Path(args.out), r)
    print(f"보고서: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def cmd_swing_portfolio(args: argparse.Namespace) -> int:
    from decimal import Decimal
    from pathlib import Path

    from trader.ml.labels import LabelParams
    from trader.swing.backtest import load_series
    from trader.swing.exits import ExitRule
    from trader.swing.portfolio import run_portfolio, save

    def ymd(v: str) -> int:
        return int(date.fromisoformat(v).strftime("%Y%m%d"))

    p = LabelParams(
        commission_buy=Decimal(args.commission_buy),
        commission_sell=Decimal(args.commission_sell),
        sell_tax=Decimal(args.sell_tax),
        slippage_bps=Decimal(args.slippage_bps),
    )
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    try:
        slots = tuple(int(v) for v in args.slots.split(",") if v.strip())
        stop = float(args.stop_mult) if args.stop_mult else None
        take = float(args.take_mult) if args.take_mult else None
        if (stop is None) != (take is None):
            raise ValueError("--stop-mult 와 --take-mult 는 같이 넣거나 같이 비운다")
        series, index = load_series(Path(args.data), symbols)
        r = run_portfolio(
            series,
            index,
            p,
            condition=args.condition,
            rule=ExitRule(args.hold, stop, take),
            capital=float(args.capital),
            slots=slots,
            slips=(float(args.slippage_bps), float(args.stress_slippage_bps)),
            start=ymd(args.start),
            exclude_from=ymd(args.exclude_from),
            holdout_frac=args.holdout_frac,
            universe_top=args.universe_top,
            random_runs=args.random_runs,
            progress=print,
        )
    except ValueError as e:
        print(f"시뮬레이션하지 않음: {e}")
        return 1
    d = save(Path(args.out), r)
    print(f"보고서: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def cmd_swing_breadth(args: argparse.Namespace) -> int:
    from decimal import Decimal
    from pathlib import Path

    from trader.ml.labels import LabelParams
    from trader.swing.backtest import load_series
    from trader.swing.breadth import run_breadth, save

    def ymd(v: str) -> int:
        return int(date.fromisoformat(v).strftime("%Y%m%d"))

    p = LabelParams(
        commission_buy=Decimal(args.commission_buy),
        commission_sell=Decimal(args.commission_sell),
        sell_tax=Decimal(args.sell_tax),
        slippage_bps=Decimal(args.slippage_bps),
    )
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    try:
        thresholds = tuple(float(v) / 100 for v in args.thresholds.split(",") if v.strip())
        holds = tuple(int(v) for v in args.holds.split(",") if v.strip())
        fixed = None
        if args.fixed:
            f_thr, f_hold = args.fixed.split(",")
            fixed = (float(f_thr) / 100, int(f_hold))
        index_path = Path(args.index_file) if args.index_file else None
        series, index = load_series(Path(args.data), symbols, index_path)
        r = run_breadth(
            series,
            index,
            p,
            thresholds=thresholds,
            holds=holds,
            slips=(float(args.slippage_bps), float(args.stress_slippage_bps)),
            capital=float(args.capital),
            start=ymd(args.start),
            exclude_from=ymd(args.exclude_from),
            holdout_frac=args.holdout_frac,
            universe_top=args.universe_top,
            random_runs=args.random_runs,
            fixed=fixed,
            holdout_start=ymd(args.holdout_start) if args.holdout_start else None,
            progress=print,
        )
    except ValueError as e:
        print(f"검증하지 않음: {e}")
        return 1
    d = save(Path(args.out), r)
    print(f"보고서: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def cmd_swing_factors(args: argparse.Namespace) -> int:
    from datetime import date
    from decimal import Decimal
    from pathlib import Path

    from trader.clock import SystemClock, kst_trade_date
    from trader.ml.labels import LabelParams
    from trader.swing.backtest import load_series
    from trader.swing.daily import read_daily
    from trader.swing.factors import run_factors, save

    p = LabelParams(
        commission_buy=Decimal(args.commission_buy),
        commission_sell=Decimal(args.commission_sell),
        sell_tax=Decimal(args.sell_tax),
        slippage_bps=Decimal(args.slippage_bps),
    )
    etf_path = Path(args.etf_file)
    if not etf_path.exists():
        print(
            f"ETF 일봉 파일이 없다: {etf_path} (trader ml collect --interval 1d --symbols 069500 --out data/etf)"
        )
        return 1
    end_before = None if args.include_today else int(kst_trade_date(SystemClock().now()).strftime("%Y%m%d"))
    try:
        series, _ = load_series(Path(args.data), [], etf_path)
        print(f"일봉 {len(series)}종목 읽음")
        r = run_factors(
            series,
            read_daily(etf_path, etf_path.stem),
            p,
            slips=(float(args.slippage_bps), float(args.stress_slippage_bps)),
            start=int(date.fromisoformat(args.start).strftime("%Y%m%d")),
            universe_top=args.universe_top,
            end_before=end_before,
            progress=print,
        )
    except ValueError as e:
        print(f"검증하지 않음: {e}")
        return 1
    d = save(Path(args.out), r)
    print(f"보고서: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def cmd_swing_trailing(args: argparse.Namespace) -> int:
    from decimal import Decimal
    from pathlib import Path

    from trader.clock import SystemClock, kst_trade_date
    from trader.ml.labels import LabelParams
    from trader.swing.backtest import load_series
    from trader.swing.trailing import run_trailing, save

    p = LabelParams(
        commission_buy=Decimal(args.commission_buy),
        commission_sell=Decimal(args.commission_sell),
        sell_tax=Decimal(args.sell_tax),
        slippage_bps=Decimal(args.slippage_bps),
    )
    etf_path = Path(args.etf_file)
    if not etf_path.exists():
        print(
            f"ETF 일봉 파일이 없다: {etf_path} (trader ml collect --interval 1d --symbols 069500 --out data/etf)"
        )
        return 1
    end_before = None if args.include_today else int(kst_trade_date(SystemClock().now()).strftime("%Y%m%d"))
    try:
        series, index = load_series(Path(args.data), [], etf_path)
        print(f"일봉 {len(series)}종목 읽음")
        r = run_trailing(
            series,
            index,
            p,
            slips=(float(args.slippage_bps), float(args.stress_slippage_bps)),
            end_before=end_before,
            progress=print,
        )
    except ValueError as e:
        print(f"검증하지 않음: {e}")
        return 1
    d = save(Path(args.out), r)
    print(f"보고서: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def cmd_swing_voltarget(args: argparse.Namespace) -> int:
    from decimal import Decimal
    from pathlib import Path

    from trader.clock import SystemClock, kst_trade_date
    from trader.ml.labels import LabelParams
    from trader.swing.daily import read_daily
    from trader.swing.voltarget import run_voltarget, save

    p = LabelParams(
        commission_buy=Decimal(args.commission_buy),
        commission_sell=Decimal(args.commission_sell),
        sell_tax=Decimal(args.sell_tax),
        slippage_bps=Decimal(args.slippage_bps),
    )
    path = Path(args.data_file)
    if not path.exists():
        print(f"일봉 파일이 없다: {path} (trader ml collect --interval 1d --symbols 069500 --out data/etf)")
        return 1
    end_before = None if args.include_today else int(kst_trade_date(SystemClock().now()).strftime("%Y%m%d"))
    try:
        r = run_voltarget(
            read_daily(path, path.stem),
            p,
            slips=(float(args.slippage_bps), float(args.stress_slippage_bps)),
            end_before=end_before,
            progress=print,
        )
    except ValueError as e:
        print(f"검증하지 않음: {e}")
        return 1
    d = save(Path(args.out), r)
    print(f"보고서: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def cmd_swing_shares(args: argparse.Namespace) -> int:
    import asyncio
    from pathlib import Path

    from trader.marketdata.stocksim_client import StockSimClient, StockSimError
    from trader.swing.tilt import collect_shares

    base_url = args.base_url or load_env_values().get("stocksim_base_url") or "https://elfaka.kr"

    async def go() -> int:
        c = StockSimClient(base_url, timeout_s=30.0)
        try:
            return await collect_shares(c, Path(args.out))
        finally:
            await c.close()

    try:
        n = asyncio.run(go())
    except StockSimError as e:
        print(f"수집 실패: {e}")
        return 1
    print(f"발행주식수 {n}종목 → {args.out}")
    return 0


def cmd_swing_tilt(args: argparse.Namespace) -> int:
    from decimal import Decimal
    from pathlib import Path

    from trader.clock import SystemClock, kst_trade_date
    from trader.ml.labels import LabelParams
    from trader.swing.backtest import load_series
    from trader.swing.daily import read_daily
    from trader.swing.tilt import read_shares, run_tilt, save

    p = LabelParams(
        commission_buy=Decimal(args.commission_buy),
        commission_sell=Decimal(args.commission_sell),
        sell_tax=Decimal(args.sell_tax),
        slippage_bps=Decimal(args.slippage_bps),
    )
    etf_path, shares_path = Path(args.etf_file), Path(args.shares_file)
    for f in (etf_path, shares_path):
        if not f.exists():
            print(
                f"파일이 없다: {f} (ETF: trader ml collect --interval 1d --symbols 069500 --out data/etf · 발행주식수: trader swing shares)"
            )
            return 1
    end_before = None if args.include_today else int(kst_trade_date(SystemClock().now()).strftime("%Y%m%d"))
    try:
        series, _ = load_series(Path(args.data), [], etf_path)
        print(f"일봉 {len(series)}종목 읽음")
        r = run_tilt(
            series,
            read_shares(shares_path),
            read_daily(etf_path, etf_path.stem),
            p,
            slips=(float(args.slippage_bps), float(args.stress_slippage_bps)),
            end_before=end_before,
            progress=print,
        )
    except ValueError as e:
        print(f"검증하지 않음: {e}")
        return 1
    d = save(Path(args.out), r)
    print(f"보고서: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def cmd_swing_crypto_collect(args: argparse.Namespace) -> int:
    import asyncio
    from pathlib import Path

    from trader.marketdata.stocksim_client import StockSimClient, StockSimError
    from trader.swing.crypto import MARKETS, collect_crypto

    base_url = args.base_url or load_env_values().get("stocksim_base_url") or "https://elfaka.kr"

    async def go() -> list[tuple[str, int]]:
        c = StockSimClient(base_url, timeout_s=30.0)
        try:
            return [(m, await collect_crypto(c, m, Path(args.out) / f"{m}.csv")) for m in MARKETS]
        finally:
            await c.close()

    try:
        for m, n in asyncio.run(go()):
            print(f"{m}: 일봉 {n}개 → {Path(args.out) / f'{m}.csv'}")
    except StockSimError as e:
        print(f"수집 실패: {e}")
        return 1
    return 0


def cmd_swing_crypto(args: argparse.Namespace) -> int:
    from decimal import Decimal
    from pathlib import Path

    from trader.clock import SystemClock, kst_trade_date
    from trader.ml.labels import LabelParams
    from trader.swing.crypto import MARKETS, run_crypto, save
    from trader.swing.daily import read_daily

    p = LabelParams(
        commission_buy=Decimal(args.commission_buy),
        commission_sell=Decimal(args.commission_sell),
        sell_tax=Decimal("0"),
        slippage_bps=Decimal(args.slippage_bps),
    )
    paths = [Path(args.data) / f"{m}.csv" for m in MARKETS]
    missing = [str(x) for x in paths if not x.exists()]
    if missing:
        print(f"일봉 파일이 없다: {', '.join(missing)} (trader swing crypto-collect)")
        return 1
    # 오늘 봉(09:00 KST 시작)은 아직 진행 중이다 — 기본은 어제 봉까지
    end_before = None if args.include_today else int(kst_trade_date(SystemClock().now()).strftime("%Y%m%d"))
    try:
        r = run_crypto(
            [read_daily(x, x.stem) for x in paths],
            p,
            slips=(float(args.slippage_bps), float(args.stress_slippage_bps)),
            end_before=end_before,
            progress=print,
        )
    except ValueError as e:
        print(f"검증하지 않음: {e}")
        return 1
    d = save(Path(args.out), r)
    print(f"보고서: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def cmd_swing_trend(args: argparse.Namespace) -> int:
    from decimal import Decimal
    from pathlib import Path

    from trader.clock import SystemClock, kst_trade_date
    from trader.ml.labels import LabelParams
    from trader.swing.daily import read_daily
    from trader.swing.trend import run_trend, save

    p = LabelParams(
        commission_buy=Decimal(args.commission_buy),
        commission_sell=Decimal(args.commission_sell),
        sell_tax=Decimal(args.sell_tax),
        slippage_bps=Decimal(args.slippage_bps),
    )
    path = Path(args.data_file)
    if not path.exists():
        print(f"일봉 파일이 없다: {path} (trader ml collect --interval 1d --symbols 069500 --out data/etf)")
        return 1
    # 장중에 받은 오늘 봉은 덜 찼을 수 있다 — 기본은 어제까지
    end_before = None if args.include_today else int(kst_trade_date(SystemClock().now()).strftime("%Y%m%d"))
    try:
        r = run_trend(
            read_daily(path, path.stem),
            p,
            slips=(float(args.slippage_bps), float(args.stress_slippage_bps)),
            capital=float(args.capital),
            end_before=end_before,
            progress=print,
        )
    except ValueError as e:
        print(f"검증하지 않음: {e}")
        return 1
    d = save(Path(args.out), r)
    print(f"보고서: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="trader", description="개인용 자동매매 엔진 (1단계: 가상매매)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    h = sub.add_parser("halt")
    h.add_argument("--reason", required=True)
    sub.add_parser("resume")
    sub.add_parser("status")
    ml = sub.add_parser("ml", help="머신러닝 (학습 데이터 수집 등)").add_subparsers(
        dest="ml_cmd", required=True
    )
    c = ml.add_parser("collect", help="1분봉 과거 기록을 CSV 로 모은다 (이어 받기)")
    c.add_argument("--symbols", default="", help="종목 코드, 쉼표로 (예: 005930,000660)")
    c.add_argument("--index", default="KOSPI,KOSDAQ", help="지수 (KOSPI,KOSDAQ), 빈 값이면 안 받음")
    c.add_argument("--since", default="", help="이 날짜(YYYY-MM-DD)보다 과거로 가면 멈춘다")
    c.add_argument("--max-pages", type=int, default=500, help="종목당 최대 페이지 (1페이지 = 200봉)")
    c.add_argument("--pause", type=float, default=0.3, help="페이지 사이 쉬는 초")
    c.add_argument("--interval", choices=("1m", "1d"), default="1m", help="봉 주기 (1d = 스윙 검증용 일봉)")
    c.add_argument(
        "--universe",
        choices=("", "common"),
        default="",
        help="common = 상장 보통주 전체를 --symbols 에 더한다",
    )
    c.add_argument("--shard", default="", help="여러 개로 나눠 동시에 받을 때 k/n (예: 1/3)")
    c.add_argument("--out", default="", help="저장 위치 (기본: 1m → data/minutes, 1d → data/daily)")
    c.add_argument(
        "--base-url",
        default="",
        help="백엔드 주소 (기본: trader.env 의 TRADER_STOCKSIM_BASE_URL 또는 https://elfaka.kr)",
    )
    t = ml.add_parser("train", help="가격 점수 모델 학습·검증 (수수료·세율·슬리피지는 설정 화면 값을 넣는다)")
    t.add_argument("--data", default="data/minutes")
    t.add_argument("--symbols", default="", help="비우면 data/minutes/stocks 의 모든 종목")
    t.add_argument("--commission-buy", required=True, help="매수 수수료율 (예: 0.00015)")
    t.add_argument("--commission-sell", required=True, help="매도 수수료율")
    t.add_argument("--sell-tax", required=True, help="매도 거래세율")
    t.add_argument("--slippage-bps", required=True, help="슬리피지 (편도 bp)")
    t.add_argument(
        "--stress-slippage-bps", default="20", help="민감도 확인용 슬리피지 — 여기서도 남아야 실전 후보"
    )
    t.add_argument("--atr-stops", default="1.0,1.5,2.0", help="비교할 손절 ATR 배수")
    t.add_argument("--atr-takes", default="2,3,4", help="비교할 목표 ATR 배수")
    t.add_argument(
        "--atr-minutes",
        type=int,
        choices=(1, 15),
        default=15,
        help="손절·목표 ATR 봉 주기 (엔진은 지금 1분봉)",
    )
    t.add_argument("--entry-start", default="09:10", help="이 시각 전에는 사지 않는다 (장 초반 제외)")
    t.add_argument("--entry-cutoff", default="15:00")
    t.add_argument("--eod-exit", default="15:15")
    t.add_argument("--since", default="")
    t.add_argument("--until", default="")
    t.add_argument("--stride", type=int, default=5, help="몇 봉마다 표본 하나")
    t.add_argument("--holdout-frac", type=float, default=0.15, help="마지막 몇 할을 최종 확인용으로 남길지")
    t.add_argument("--folds", type=int, default=4, help="walk-forward 구간 수")
    t.add_argument(
        "--wf-frac", type=float, default=0.5, help="개발 구간 뒤쪽 몇 할을 walk-forward 시험에 쓸지"
    )
    t.add_argument(
        "--min-trades",
        type=int,
        default=200,
        help="실전 후보가 되려면 walk-forward 거래 수가 이만큼은 있어야",
    )
    t.add_argument("--out", default="data/ml")
    t.add_argument("--rebuild", action="store_true", help="저장해 둔 학습 데이터를 쓰지 않고 다시 만든다")
    sw = sub.add_parser("swing", help="스윙(며칠 보유) 검증").add_subparsers(dest="swing_cmd", required=True)
    b = sw.add_parser("backtest", help="일봉 며칠 보유 백테스트 (코스피 대비, 비용은 설정 화면 값을 넣는다)")
    b.add_argument("--data", default="data/daily", help="trader ml collect --interval 1d 가 만든 폴더")
    b.add_argument("--symbols", default="", help="비우면 data/daily/stocks 의 모든 종목")
    b.add_argument("--commission-buy", required=True, help="매수 수수료율 (예: 0.00015)")
    b.add_argument("--commission-sell", required=True, help="매도 수수료율")
    b.add_argument("--sell-tax", required=True, help="매도 거래세율")
    b.add_argument("--slippage-bps", required=True, help="슬리피지 (편도 bp)")
    b.add_argument("--stress-slippage-bps", default="20", help="민감도 — 여기서도 코스피를 이겨야 실전 후보")
    b.add_argument("--start", default="2014-07-01", help="이 날짜부터 판단 (코스피 일봉이 있는 때부터)")
    b.add_argument(
        "--exclude-from",
        default="2026-08-14",
        help="이 날짜부터는 이미 본 기간 — 고르기·최종 확인에 쓰지 않고 참고로만 (1분봉 학습의 최종 확인 구간)",
    )
    b.add_argument(
        "--holdout-frac", type=float, default=0.15, help="그 앞 마지막 몇 할을 최종 확인용으로 남길지"
    )
    b.add_argument(
        "--min-trades", type=int, default=200, help="실전 후보가 되려면 개발 구간 거래가 이만큼은 있어야"
    )
    b.add_argument(
        "--universe-top",
        type=int,
        default=0,
        help="판단일마다 그날까지 60거래일 평균 거래대금 상위 N종목만 매수 대상 (0 = 모든 종목)",
    )
    b.add_argument("--out", default="data/swing")
    pf = sw.add_parser(
        "portfolio", help="스윙 포트폴리오 시뮬레이션 (정해진 자금·동시 보유 한도, 코스피 대비)"
    )
    pf.add_argument("--data", default="data/daily", help="trader ml collect --interval 1d 가 만든 폴더")
    pf.add_argument("--symbols", default="", help="비우면 data/daily/stocks 의 모든 종목")
    pf.add_argument("--commission-buy", required=True, help="매수 수수료율 (예: 0.00015)")
    pf.add_argument("--commission-sell", required=True, help="매도 수수료율")
    pf.add_argument("--sell-tax", required=True, help="매도 거래세율")
    pf.add_argument("--slippage-bps", required=True, help="슬리피지 (편도 bp)")
    pf.add_argument("--stress-slippage-bps", default="20", help="민감도 — 여기서도 코스피를 이겨야 한다")
    pf.add_argument(
        "--condition",
        default="과매도 (RSI14 < 30)",
        help="매수 조건 이름 (trader swing backtest 보고서와 같은 이름)",
    )
    pf.add_argument("--hold", type=int, default=20, help="최대 보유 거래일")
    pf.add_argument("--stop-mult", default="2", help="손절 ATR 배수 (비우면 보유일로만 판다)")
    pf.add_argument("--take-mult", default="4", help="목표 ATR 배수")
    pf.add_argument("--capital", default="10000000", help="시작 자금 (원)")
    pf.add_argument("--slots", default="5,10,20", help="비교할 동시 보유 종목 수 (쉼표)")
    pf.add_argument(
        "--universe-top",
        type=int,
        default=300,
        help="그날까지 60거래일 평균 거래대금 상위 N종목만 (0 = 전부)",
    )
    pf.add_argument(
        "--random-runs", type=int, default=5, help="신호를 무작위 순서로 고르는 시뮬 횟수 (순서 영향 점검)"
    )
    pf.add_argument("--start", default="2014-07-01")
    pf.add_argument("--exclude-from", default="2026-08-14", help="이 날짜부터는 이미 본 기간 — 참고로만")
    pf.add_argument("--holdout-frac", type=float, default=0.15, help="그 앞 마지막 몇 할을 최종 확인용으로")
    pf.add_argument("--out", default="data/swing")
    bd = sw.add_parser("breadth", help="시장 폭(과매도 종목 비율) 기준 지수 매수 검증 (ETF 는 --sell-tax 0)")
    bd.add_argument("--data", default="data/daily", help="trader ml collect --interval 1d 가 만든 폴더")
    bd.add_argument("--symbols", default="", help="비우면 data/daily/stocks 의 모든 종목")
    bd.add_argument("--commission-buy", required=True, help="매수 수수료율 (예: 0.00015)")
    bd.add_argument("--commission-sell", required=True, help="매도 수수료율")
    bd.add_argument("--sell-tax", required=True, help="매도 거래세율 (주식형 ETF 는 0)")
    bd.add_argument("--slippage-bps", required=True, help="슬리피지 (편도 bp)")
    bd.add_argument(
        "--stress-slippage-bps", default="20", help="민감도 — 여기서도 아무 날 평균보다 나아야 한다"
    )
    bd.add_argument("--thresholds", default="10,15,20,30,40", help="과매도 비율 기준 %% (쉼표)")
    bd.add_argument("--holds", default="5,10,20,40", help="보유 거래일 (쉼표, 매수일 포함)")
    bd.add_argument("--capital", default="10000000", help="계좌 기준 계산의 시작 자금 (원)")
    bd.add_argument(
        "--universe-top",
        type=int,
        default=300,
        help="그날까지 60거래일 평균 거래대금 상위 N종목으로 비율 계산",
    )
    bd.add_argument("--random-runs", type=int, default=200, help="무작위 진입 비교 횟수")
    bd.add_argument("--start", default="2014-07-01")
    bd.add_argument("--exclude-from", default="2026-08-14", help="이 날짜부터는 이미 본 기간 — 참고로만")
    bd.add_argument("--holdout-frac", type=float, default=0.15, help="그 앞 마지막 몇 할을 최종 확인용으로")
    bd.add_argument(
        "--index-file",
        default="",
        help="사고팔 지수 일봉 CSV (비우면 data/index/KOSPI.csv, 예: 코스피200 ETF 069500)",
    )
    bd.add_argument(
        "--fixed", default="", help="미리 정한 조합 '기준%%,보유일' (예: 30,40) — 고르지 않고 이것만 판단"
    )
    bd.add_argument("--holdout-start", default="", help="최종 확인 시작일 (비우면 --holdout-frac 로 나눈다)")
    bd.add_argument("--out", default="data/swing")
    tr = sw.add_parser(
        "trend", help="코스피200 ETF 월말 200일선 추세 전략 vs 단순 보유 (규칙·통과 기준 고정)"
    )
    tr.add_argument("--data-file", default="data/etf/stocks/069500.csv", help="ETF 일봉 CSV")
    tr.add_argument("--commission-buy", required=True, help="매수 수수료율 (예: 0.00015)")
    tr.add_argument("--commission-sell", required=True, help="매도 수수료율")
    tr.add_argument("--sell-tax", required=True, help="매도 거래세율 (주식형 ETF 는 0)")
    tr.add_argument("--slippage-bps", required=True, help="슬리피지 (편도 bp)")
    tr.add_argument("--stress-slippage-bps", default="20", help="민감도")
    tr.add_argument("--capital", default="10000000", help="시작 자금 (원)")
    tr.add_argument("--include-today", action="store_true", help="오늘 봉도 쓴다 (장 마감 뒤에 받았을 때만)")
    tr.add_argument("--out", default="data/swing")
    fa = sw.add_parser("factors", help="F-1 가격 팩터 4개 월별 5분위 검증 (정의·통과 기준 고정)")
    fa.add_argument("--data", default="data/daily", help="종목 일봉 디렉터리 (stocks/*.csv)")
    fa.add_argument("--etf-file", default="data/etf/stocks/069500.csv", help="비교용 코스피200 ETF 일봉 CSV")
    fa.add_argument("--commission-buy", required=True, help="매수 수수료율 (예: 0.00015)")
    fa.add_argument("--commission-sell", required=True, help="매도 수수료율")
    fa.add_argument("--sell-tax", required=True, help="매도 거래세율 (예: 0.002)")
    fa.add_argument("--slippage-bps", required=True, help="슬리피지 (편도 bp)")
    fa.add_argument("--stress-slippage-bps", default="20", help="합격 판단에 쓰는 슬리피지")
    fa.add_argument("--universe-top", type=int, default=300, help="거래대금 상위 N종목")
    fa.add_argument("--start", default="2003-01-01", help="첫 리밸런싱 이후 날짜")
    fa.add_argument("--include-today", action="store_true", help="오늘 봉도 쓴다 (장 마감 뒤에 받았을 때만)")
    fa.add_argument("--out", default="data/swing")
    tl = sw.add_parser(
        "trailing", help="과매도 진입 고정, 트레일링 익절 3종 vs 손절 2·목표 4 ATR (규칙·기준 고정)"
    )
    tl.add_argument("--data", default="data/daily", help="종목 일봉 디렉터리 (stocks/*.csv)")
    tl.add_argument("--etf-file", default="data/etf/stocks/069500.csv", help="비교용 코스피200 ETF 일봉 CSV")
    tl.add_argument("--commission-buy", required=True, help="매수 수수료율 (예: 0.00015)")
    tl.add_argument("--commission-sell", required=True, help="매도 수수료율")
    tl.add_argument("--sell-tax", required=True, help="매도 거래세율 (예: 0.002)")
    tl.add_argument("--slippage-bps", required=True, help="슬리피지 (편도 bp)")
    tl.add_argument("--stress-slippage-bps", default="20", help="합격 판단에 쓰는 슬리피지")
    tl.add_argument("--include-today", action="store_true", help="오늘 봉도 쓴다 (장 마감 뒤에 받았을 때만)")
    tl.add_argument("--out", default="data/swing")
    vt = sw.add_parser(
        "voltarget", help="3b 코스피200 ETF 변동성 타깃팅 50~100% vs 단순 보유·고정 혼합 (규칙·기준 고정)"
    )
    vt.add_argument("--data-file", default="data/etf/stocks/069500.csv", help="ETF 일봉 CSV")
    vt.add_argument("--commission-buy", required=True, help="매수 수수료율 (예: 0.00015)")
    vt.add_argument("--commission-sell", required=True, help="매도 수수료율")
    vt.add_argument("--sell-tax", required=True, help="매도 거래세율 (주식형 ETF 는 0)")
    vt.add_argument("--slippage-bps", required=True, help="슬리피지 (편도 bp)")
    vt.add_argument("--stress-slippage-bps", default="20", help="합격 판단에 쓰는 슬리피지")
    vt.add_argument("--include-today", action="store_true", help="오늘 봉도 쓴다 (장 마감 뒤에 받았을 때만)")
    vt.add_argument("--out", default="data/swing")
    sh = sw.add_parser(
        "shares", help="상장 보통주 발행주식수 수집 (백엔드 /api/stocksim/shares, 200개씩) → CSV"
    )
    sh.add_argument(
        "--base-url", default="", help="백엔드 주소 (기본: .env stocksim_base_url 또는 https://elfaka.kr)"
    )
    sh.add_argument("--out", default="data/shares.csv")
    ti = sw.add_parser("tilt", help="3a 코스피 시총 상위 200 저변동성 기울이기 vs 시총 가중 (규칙·기준 고정)")
    ti.add_argument("--data", default="data/daily", help="종목 일봉 디렉터리 (stocks/*.csv)")
    ti.add_argument("--etf-file", default="data/etf/stocks/069500.csv", help="비교용 코스피200 ETF 일봉 CSV")
    ti.add_argument("--shares-file", default="data/shares.csv", help="trader swing shares 결과")
    ti.add_argument("--commission-buy", required=True, help="매수 수수료율 (예: 0.00015)")
    ti.add_argument("--commission-sell", required=True, help="매도 수수료율")
    ti.add_argument("--sell-tax", required=True, help="매도 거래세율 (예: 0.002)")
    ti.add_argument("--slippage-bps", required=True, help="슬리피지 (편도 bp)")
    ti.add_argument("--stress-slippage-bps", default="20", help="합격 판단에 쓰는 슬리피지")
    ti.add_argument("--include-today", action="store_true", help="오늘 봉도 쓴다 (장 마감 뒤에 받았을 때만)")
    ti.add_argument("--out", default="data/swing")
    cc = sw.add_parser(
        "crypto-collect",
        help="KRW-BTC·KRW-ETH 원화 일봉 수집 (백엔드 /api/stocksim/crypto, 업비트 공개 시세)",
    )
    cc.add_argument(
        "--base-url", default="", help="백엔드 주소 (기본: .env stocksim_base_url 또는 https://elfaka.kr)"
    )
    cc.add_argument("--out", default="data/crypto")
    cr = sw.add_parser(
        "crypto", help="코인 시험 C1 추세·C2 시계열 모멘텀·C3 변동성 타깃 vs 단순 보유 (규칙·기준 고정)"
    )
    cr.add_argument("--data", default="data/crypto", help="trader swing crypto-collect 결과 디렉터리")
    cr.add_argument("--commission-buy", required=True, help="매수 수수료율 (예: 업비트 원화 0.0005)")
    cr.add_argument("--commission-sell", required=True, help="매도 수수료율")
    cr.add_argument("--slippage-bps", required=True, help="슬리피지 (편도 bp)")
    cr.add_argument("--stress-slippage-bps", default="20", help="합격 판단에 쓰는 슬리피지")
    cr.add_argument("--include-today", action="store_true", help="오늘 봉도 쓴다 (진행 중인 봉)")
    cr.add_argument("--out", default="data/swing")
    args = p.parse_args(argv)

    if args.cmd in ("swing", "ml") and isinstance(sys.stdout, io.TextIOWrapper):
        # 보고서에 cp949 로 못 쓰는 글자(—, − 등)가 있다 — Windows 콘솔·파일로 돌릴 때 출력이 끊기지 않게
        sys.stdout.reconfigure(errors="replace")
    if args.cmd == "swing":
        setup_logging("INFO", json_output=False, secrets=[])
        if args.swing_cmd == "portfolio":
            return cmd_swing_portfolio(args)
        if args.swing_cmd == "breadth":
            return cmd_swing_breadth(args)
        if args.swing_cmd == "trend":
            return cmd_swing_trend(args)
        if args.swing_cmd == "factors":
            return cmd_swing_factors(args)
        if args.swing_cmd == "trailing":
            return cmd_swing_trailing(args)
        if args.swing_cmd == "voltarget":
            return cmd_swing_voltarget(args)
        if args.swing_cmd == "shares":
            return cmd_swing_shares(args)
        if args.swing_cmd == "tilt":
            return cmd_swing_tilt(args)
        if args.swing_cmd == "crypto-collect":
            return cmd_swing_crypto_collect(args)
        if args.swing_cmd == "crypto":
            return cmd_swing_crypto(args)
        return cmd_swing_backtest(args)
    if args.cmd == "ml":
        setup_logging("INFO", json_output=False, secrets=[])
        return cmd_ml_collect(args) if args.ml_cmd == "collect" else cmd_ml_train(args)

    env = load_env_values()
    s = BootSettings.model_validate(env)
    setup_logging(s.log_level, json_output=s.log_json, secrets=s.secret_values())
    if args.cmd == "run":
        return cmd_run(env)
    if args.cmd == "halt":
        return cmd_halt(s, args.reason)
    if args.cmd == "resume":
        return cmd_resume(s)
    return cmd_status(s)


if __name__ == "__main__":
    sys.exit(main())
