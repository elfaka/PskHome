"""명령줄.

trader run                     엔진 실행 (가상매매)
trader halt --reason "..."     킬스위치 켜기: 신규 주문 차단 + 실행 중 엔진이 미체결 일괄 취소
trader resume                  킬스위치 끄기
trader status                  잔고·포지션·미체결·킬스위치 상태 (JSON)
trader ml collect --symbols ...  학습용 1분봉 과거 기록을 data/minutes 에 모으기 (DB 불필요)

운영 설정(수수료·한도 등)은 DB 에 있다 — halt/resume/status 는 trader.env 의 DB 접속 정보만으로 동작한다.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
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
    results = asyncio.run(
        collect(
            StockSimClient(base_url, timeout_s=15.0),
            symbols=symbols,
            indexes=indexes,
            out_dir=Path(args.out),
            since=since,
            max_pages=args.max_pages,
            pause_s=args.pause,
        )
    )
    return 1 if any(r.stopped.startswith("error") for r in results) else 0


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
    c.add_argument("--out", default="data/minutes")
    c.add_argument(
        "--base-url",
        default="",
        help="백엔드 주소 (기본: trader.env 의 TRADER_STOCKSIM_BASE_URL 또는 https://elfaka.kr)",
    )
    args = p.parse_args(argv)

    if args.cmd == "ml":
        setup_logging("INFO", json_output=False, secrets=[])
        return cmd_ml_collect(args)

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
