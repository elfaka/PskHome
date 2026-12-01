"""백엔드 공개 API 클라이언트 — **읽기 전용 (GET 만)**.

엔진이 네트워크를 쓰는 유일한 모듈이다 (tests/test_no_bypass.py 가 검사한다).
- 거래소 시세는 백엔드가 받아 준다 (`/api/crypto/**`, 업비트 공개 시세). 엔진은 거래소에 직접 연결하지 않는다.
- 주문 경로는 없다 (테스트가 이 파일에 주문·초기화 경로 문자열과 GET 외 메서드가 없는지 검사한다).

응답 숫자는 float 을 거치지 않도록 Decimal 로 파싱한다.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx

from trader.clock import ensure_utc

API_PREFIX = "/api"
ALLOWED_PATHS = (
    "/crypto/{market}/history",  # 코인 원화 일봉 (KRW-BTC·KRW-ETH) — 검증용 수집 (trader research crypto-collect)
)

_MARKET = re.compile(r"^KRW-[A-Z0-9]{2,10}$")


class BackendError(Exception):
    """백엔드 응답 실패·형식 오류. 호출 측은 데이터 이상으로 다룬다."""


def parse_ts(raw: object) -> datetime:
    """오프셋이 있는 ISO-8601 만 받는다 (시간대를 추측하지 않는다)."""
    if not isinstance(raw, str):
        raise BackendError(f"시각 형식 오류: {raw!r}")
    try:
        return ensure_utc(datetime.fromisoformat(raw))
    except ValueError as e:
        raise BackendError(f"시각 형식 오류: {raw!r}") from e


def dec(raw: object) -> Decimal:
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, int) and not isinstance(raw, bool):
        return Decimal(raw)
    if isinstance(raw, str):
        return Decimal(raw)
    raise BackendError(f"숫자 형식 오류: {raw!r}")


def dec_or_none(raw: object) -> Decimal | None:
    return None if raw is None else dec(raw)


class BackendClient:
    def __init__(
        self, base_url: str, *, timeout_s: float = 5.0, transport: httpx.AsyncBaseTransport | None = None
    ):
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + API_PREFIX,
            timeout=timeout_s,
            headers={"User-Agent": "pskhome-trader/0.1", "Accept": "application/json"},
            transport=transport,
            follow_redirects=False,
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def _get(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        try:
            res = await self._http.get(path, params=params)
        except httpx.HTTPError as e:
            raise BackendError(f"GET {path}: {type(e).__name__}") from e
        if res.status_code != 200:
            raise BackendError(f"GET {path}: HTTP {res.status_code}")
        try:
            return json.loads(res.text, parse_float=Decimal, parse_int=Decimal)
        except ValueError as e:
            raise BackendError(f"GET {path}: JSON 형식 오류") from e

    async def crypto_history(
        self, market: str, to: str | None = None
    ) -> tuple[list[dict[str, Any]], str | None]:
        """코인 원화 일봉 한 페이지 (최대 200개, 오래된 것부터, 값은 문자열)와 더 과거 페이지의 to."""
        if not _MARKET.match(market):
            raise BackendError(f"마켓 형식 오류: {market!r}")
        data = await self._get(f"/crypto/{market}/history", {"to": to} if to else None)
        candles = data.get("candles") if isinstance(data, dict) else None
        nxt = data.get("nextTo") if isinstance(data, dict) else None
        if not isinstance(candles, list) or not (nxt is None or isinstance(nxt, str)):
            raise BackendError("crypto history 응답 형식 오류")
        return candles, nxt
