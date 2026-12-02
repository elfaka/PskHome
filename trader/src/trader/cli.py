"""명령줄.

trader run                     엔진 실행 (가상매매)
trader halt --reason "..."     킬스위치 켜기: 신규 주문 차단 + 실행 중 엔진이 미체결 일괄 취소
trader resume                  킬스위치 끄기
trader status                  잔고·포지션·미체결·킬스위치 상태 (JSON)
trader research crypto-collect   KRW-BTC·KRW-ETH 원화 일봉 수집 (data/crypto/, 백엔드 /api/crypto)
trader research crypto-minutes-collect  KRW-BTC·KRW-ETH 1분봉 수집 (data/crypto/minutes/, 분봉 ML 시험 M-1)
trader research crypto-ml-dataset       분봉 ML 시험 M-2 데이터셋 (입력값·후보 규칙·트리플 배리어 정답)
trader research crypto-ml-baseline      분봉 ML 시험 M-3 규칙만 쓴 기준선 (최종 확인 구간 제외)
trader research crypto-ml-validate      분봉 ML 시험 M-4 LightGBM 검증·최종 확인 1회·합격 판정
trader research crypto-swing            중간 주기 추세 시험 W-0·W-1 (4시간봉·일봉 T1~T3 vs 보유 vs C2, 반반 섞기)
trader research crypto --commission-buy ... 코인 C1 추세·C2 모멘텀·C3 변동성 타깃 vs 단순 보유 (data/research/crypto-<시각>/)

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
from datetime import UTC, datetime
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


def cmd_research_crypto_collect(args: argparse.Namespace) -> int:
    from pathlib import Path

    from trader.marketdata.backend_client import BackendClient, BackendError
    from trader.research.crypto import MARKETS, collect_crypto

    base_url = args.base_url or load_env_values().get("backend_base_url") or "https://elfaka.kr"

    async def go() -> list[tuple[str, int]]:
        c = BackendClient(base_url, timeout_s=30.0)
        try:
            return [(m, await collect_crypto(c, m, Path(args.out) / f"{m}.csv")) for m in MARKETS]
        finally:
            await c.close()

    try:
        for m, n in asyncio.run(go()):
            print(f"{m}: 일봉 {n}개 → {Path(args.out) / f'{m}.csv'}")
    except BackendError as e:
        print(f"수집 실패: {e}")
        return 1
    return 0


def cmd_research_crypto_minutes(args: argparse.Namespace) -> int:
    """분봉 ML 시험 M-1 — 1분봉 수집 (이어받기·갱신) + 빠진 분 점검."""
    import json
    from pathlib import Path

    from trader.marketdata.backend_client import BackendClient, BackendError
    from trader.research.minutes import collect_minutes, coverage

    base_url = args.base_url or load_env_values().get("backend_base_url") or "https://elfaka.kr"
    out = Path(args.out)
    markets = [m.strip() for m in args.markets.split(",") if m.strip()]

    async def go() -> None:
        c = BackendClient(base_url, timeout_s=30.0)
        try:
            for m in markets:
                r = await collect_minutes(
                    c.candles_1m, m, out, min_interval=float(args.min_interval), max_pages=args.max_pages
                )
                print(f"{m}: {r.pages}페이지, 봉 {r.rows}개 {r.first or ''} ~ {r.last or ''}")
        finally:
            await c.close()

    try:
        asyncio.run(go())
    except BackendError as e:
        print(f"수집 실패 (다시 실행하면 이어받는다): {e}")
        return 1
    for m in markets:
        f = out / f"{m}.csv.gz"
        if f.exists():
            cov = coverage(f, m)
            print(json.dumps(cov.__dict__, ensure_ascii=False))
    return 0


def cmd_research_crypto_ml_dataset(args: argparse.Namespace) -> int:
    """분봉 ML 시험 M-2 — 입력값·후보 규칙·정답 (docs/crypto-ml-plan.md 4장)."""
    from datetime import datetime
    from pathlib import Path

    from trader.clock import KST
    from trader.research.crypto_ml import run

    src = Path(args.minutes)
    missing = [m for m in ("KRW-BTC", "KRW-ETH") if not (src / f"{m}.csv.gz").exists()]
    if missing:
        print(f"1분봉 파일이 없다: {', '.join(missing)} (trader research crypto-minutes-collect)")
        return 1
    out = Path(args.out) / f"crypto-ml-dataset-{datetime.now(KST).strftime('%Y%m%d-%H%M%S')}"
    d = run(src, out)
    print(f"데이터셋: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def cmd_research_crypto_ml_baseline(args: argparse.Namespace) -> int:
    """분봉 ML 시험 M-3 — 규칙만 쓴 기준선 (한 번에 한 포지션, 최종 확인 구간 제외)."""
    from pathlib import Path

    from trader.research.crypto_ml_eval import latest_dataset, run_baseline

    src = Path(args.dataset) if args.dataset else latest_dataset(Path(args.out))
    if src is None or not src.exists():
        print("데이터셋이 없다 (trader research crypto-ml-dataset)")
        return 1
    d = run_baseline(src, Path(args.out))
    print(f"보고서: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def cmd_research_crypto_ml_validate(args: argparse.Namespace) -> int:
    """분봉 ML 시험 M-4 — 시간 순서 검증·보정·문턱 → 최종 확인 한 번 (계획서 5-2·6장)."""
    from pathlib import Path

    from trader.research.crypto_ml_eval import latest_dataset
    from trader.research.crypto_ml_model import run_validate

    src = Path(args.dataset) if args.dataset else latest_dataset(Path(args.out))
    if src is None or not src.exists():
        print("데이터셋이 없다 (trader research crypto-ml-dataset)")
        return 1
    d = run_validate(src, Path(args.out), progress=lambda m: print(m, flush=True))
    print(f"보고서: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def cmd_research_crypto_swing(args: argparse.Namespace) -> int:
    """중간 주기 추세 시험 W-0·W-1 (docs/crypto-swing-plan.md)."""
    from pathlib import Path

    from trader.research.crypto_swing import run_swing

    src = Path(args.minutes)
    missing = [m for m in ("KRW-BTC", "KRW-ETH") if not (src / f"{m}.csv.gz").exists()]
    if missing:
        print(f"1분봉 파일이 없다: {', '.join(missing)} (trader research crypto-minutes-collect)")
        return 1
    d = run_swing(src, Path(args.daily), Path(args.out), progress=lambda m: print(m, flush=True))
    print(f"보고서: {d}")
    print((d / "report.md").read_text(encoding="utf-8"))
    return 0


def cmd_research_crypto(args: argparse.Namespace) -> int:
    from decimal import Decimal
    from pathlib import Path

    from trader.clock import SystemClock
    from trader.market import trade_date
    from trader.research.costs import CostParams
    from trader.research.crypto import MARKETS, run_crypto, save
    from trader.research.daily import read_daily

    p = CostParams(
        commission_buy=Decimal(args.commission_buy),
        commission_sell=Decimal(args.commission_sell),
        sell_tax=Decimal("0"),
        slippage_bps=Decimal(args.slippage_bps),
    )
    paths = [Path(args.data) / f"{m}.csv" for m in MARKETS]
    missing = [str(x) for x in paths if not x.exists()]
    if missing:
        print(f"일봉 파일이 없다: {', '.join(missing)} (trader research crypto-collect)")
        return 1
    # 오늘 봉(09:00 KST 시작)은 아직 진행 중이다 — 기본은 어제 봉까지
    end_before = None if args.include_today else int(trade_date(SystemClock().now()).strftime("%Y%m%d"))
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


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="trader", description="개인용 코인 자동매매 엔진 (1단계: 가상매매)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    h = sub.add_parser("halt")
    h.add_argument("--reason", required=True)
    sub.add_parser("resume")
    sub.add_parser("status")
    rs = sub.add_parser("research", help="검증 (엔진과 분리, DB 불필요)").add_subparsers(
        dest="research_cmd", required=True
    )
    cc = rs.add_parser(
        "crypto-collect", help="KRW-BTC·KRW-ETH 원화 일봉 수집 (백엔드 /api/crypto, 업비트 공개 시세)"
    )
    cc.add_argument(
        "--base-url", default="", help="백엔드 주소 (기본: .env backend_base_url 또는 https://elfaka.kr)"
    )
    cc.add_argument("--out", default="data/crypto")
    cm = rs.add_parser(
        "crypto-minutes-collect",
        help="KRW-BTC·KRW-ETH 1분봉 수집 (분봉 ML 시험, 백엔드 /api/crypto candles, 이어받기·갱신)",
    )
    cm.add_argument(
        "--base-url", default="", help="백엔드 주소 (기본: .env backend_base_url 또는 https://elfaka.kr)"
    )
    cm.add_argument("--markets", default="KRW-BTC,KRW-ETH")
    cm.add_argument("--out", default="data/crypto/minutes")
    cm.add_argument(
        "--min-interval", default="0.34", help="요청 간격 초 (운영 엔진 시세 보호 — 0.34 = 초당 3회 이하)"
    )
    cm.add_argument(
        "--max-pages", type=int, default=None, help="이만큼 받고 멈춘다 (다시 실행하면 이어받는다)"
    )
    md = rs.add_parser("crypto-ml-dataset", help="분봉 ML 시험 M-2 데이터셋 (BTC·ETH, S 1분봉·D 5분봉)")
    md.add_argument("--minutes", default="data/crypto/minutes", help="crypto-minutes-collect 결과 디렉터리")
    md.add_argument("--out", default="data/research")
    mb = rs.add_parser("crypto-ml-baseline", help="분봉 ML 시험 M-3 규칙만 쓴 기준선")
    mb.add_argument(
        "--dataset", default="", help="데이터셋 디렉터리 (기본: --out 아래 가장 최근 crypto-ml-dataset-*)"
    )
    mb.add_argument("--out", default="data/research")
    mv = rs.add_parser("crypto-ml-validate", help="분봉 ML 시험 M-4 검증·최종 확인 1회·합격 판정")
    mv.add_argument(
        "--dataset", default="", help="데이터셋 디렉터리 (기본: --out 아래 가장 최근 crypto-ml-dataset-*)"
    )
    mv.add_argument("--out", default="data/research")
    sw = rs.add_parser("crypto-swing", help="중간 주기 추세 시험 W-0·W-1 (4시간봉·일봉)")
    sw.add_argument("--minutes", default="data/crypto/minutes", help="crypto-minutes-collect 결과 디렉터리")
    sw.add_argument("--daily", default="data/crypto", help="crypto-collect 일봉 (W-0 대조용)")
    sw.add_argument("--out", default="data/research")
    cr = rs.add_parser(
        "crypto", help="코인 C1 추세·C2 시계열 모멘텀·C3 변동성 타깃 vs 단순 보유 (규칙·기준 고정)"
    )
    cr.add_argument("--data", default="data/crypto", help="crypto-collect 결과 디렉터리")
    cr.add_argument("--commission-buy", required=True, help="매수 수수료율 (예: 업비트 원화 0.0005)")
    cr.add_argument("--commission-sell", required=True, help="매도 수수료율")
    cr.add_argument("--slippage-bps", required=True, help="슬리피지 (편도 bp)")
    cr.add_argument("--stress-slippage-bps", default="20", help="합격 판단에 쓰는 슬리피지")
    cr.add_argument("--include-today", action="store_true", help="오늘 봉도 쓴다 (진행 중인 봉)")
    cr.add_argument("--out", default="data/research")
    args = p.parse_args(argv)

    if args.cmd == "research":
        if isinstance(sys.stdout, io.TextIOWrapper):
            # 보고서에 cp949 로 못 쓰는 글자(—, − 등)가 있다 — Windows 콘솔·파일로 돌릴 때 출력이 끊기지 않게
            sys.stdout.reconfigure(errors="replace")
        setup_logging("INFO", json_output=False, secrets=[])
        if args.research_cmd == "crypto-collect":
            return cmd_research_crypto_collect(args)
        if args.research_cmd == "crypto-minutes-collect":
            return cmd_research_crypto_minutes(args)
        if args.research_cmd == "crypto-ml-dataset":
            return cmd_research_crypto_ml_dataset(args)
        if args.research_cmd == "crypto-ml-baseline":
            return cmd_research_crypto_ml_baseline(args)
        if args.research_cmd == "crypto-ml-validate":
            return cmd_research_crypto_ml_validate(args)
        if args.research_cmd == "crypto-swing":
            return cmd_research_crypto_swing(args)
        return cmd_research_crypto(args)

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
