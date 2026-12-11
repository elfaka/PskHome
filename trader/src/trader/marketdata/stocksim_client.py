"""백엔드 stocksim 공개 API 클라이언트 — **읽기 전용 (GET 만)**.

엔진이 네트워크를 쓰는 유일한 모듈이다 (tests/test_no_bypass.py 가 검사한다).
- 토스 키·토큰은 백엔드가 갖고 있다. 엔진은 키 없이 백엔드를 거쳐 실시세만 읽는다.
- stocksim 의 주문·초기화 경로는 호출하지 않는다 (테스트가 이 파일에 그 경로 문자열이 없는지 검사한다).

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

API_PREFIX = "/api/stocksim"
ALLOWED_PATHS = (
    "/trades/{symbol}",
    "/orderbook/{symbol}",
    "/stocks/{symbol}/investors/intraday",
    "/stocks/{symbol}/overview",
    "/market",
    "/rankings/investors",  # 종목 자동 선정 (외국인·기관 순매수 상위)
    "/chart/{symbol}",  # 새로 들어온 종목의 지표 미리 채우기 (1분봉)
    "/history/{symbol}",  # 학습·검증용 1분봉·일봉 과거 기록 (trader collect)
    "/market/{symbol}/history",  # 같은 용도의 지수(코스피·코스닥) 1분봉·일봉
    "/universe",  # 상장 종목 목록 — 스윙 검증 종목군 수집 (trader collect --universe common)
    "/stocks/{symbol}/investors/history",  # 투자자 동향 일별 과거 — 일봉 팩터 검증 수집 (trader collect --kind flows)
    "/stocks/{symbol}/short-selling/history",  # 공매도 일별 과거 — 같은 용도
)
FLOW_KINDS = ("investors", "short-selling")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HISTORY_INTERVALS = ("1m", "1d")

_SYMBOL = re.compile(r"^[A-Za-z0-9]{1,12}$")
# 허용 목록을 실제 검사에 쓴다 — {symbol} 자리는 영숫자 1~12자만 (경로 조작·목록 밖 호출을 막는다)
_ALLOWED = tuple(
    re.compile("^" + re.escape(t).replace(re.escape("{symbol}"), "[A-Za-z0-9]{1,12}") + "$")
    for t in ALLOWED_PATHS
)


def allowed_path(path: str) -> bool:
    return any(r.match(path) for r in _ALLOWED)


class StockSimError(Exception):
    """백엔드 응답 실패·형식 오류. 호출 측은 데이터 이상으로 다룬다."""


def parse_ts(raw: object) -> datetime:
    """오프셋이 있는 ISO-8601 만 받는다 (시간대를 추측하지 않는다)."""
    if not isinstance(raw, str):
        raise StockSimError(f"시각 형식 오류: {raw!r}")
    try:
        return ensure_utc(datetime.fromisoformat(raw))
    except ValueError as e:
        raise StockSimError(f"시각 형식 오류: {raw!r}") from e


def dec(raw: object) -> Decimal:
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, int) and not isinstance(raw, bool):
        return Decimal(raw)
    if isinstance(raw, str):
        return Decimal(raw)
    raise StockSimError(f"숫자 형식 오류: {raw!r}")


def dec_or_none(raw: object) -> Decimal | None:
    return None if raw is None else dec(raw)


class StockSimClient:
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
        if not allowed_path(path):
            raise StockSimError(f"허용 목록에 없는 경로: {path!r}")
        try:
            res = await self._http.get(path, params=params)
        except httpx.HTTPError as e:
            raise StockSimError(f"GET {path}: {type(e).__name__}") from e
        if res.status_code != 200:
            raise StockSimError(f"GET {path}: HTTP {res.status_code}")
        try:
            return json.loads(res.text, parse_float=Decimal, parse_int=Decimal)
        except ValueError as e:
            raise StockSimError(f"GET {path}: JSON 형식 오류") from e

    async def trades(self, symbol: str) -> list[dict[str, Any]]:
        """당일 최근 체결 (최신순, 최대 50건). [{price, volume, time}]"""
        data = await self._get(f"/trades/{symbol}")
        if not isinstance(data, list):
            raise StockSimError("trades 응답이 배열이 아니다")
        return data

    async def orderbook(self, symbol: str) -> dict[str, Any]:
        """{timestamp, asks(높은 가격순), bids(높은 가격순)}"""
        data = await self._get(f"/orderbook/{symbol}")
        if not isinstance(data, dict):
            raise StockSimError("orderbook 응답 형식 오류")
        return data

    async def intraday_flows(self, symbol: str) -> dict[str, Any]:
        data = await self._get(f"/stocks/{symbol}/investors/intraday")
        if not isinstance(data, dict):
            raise StockSimError("intraday flows 응답 형식 오류")
        return data

    async def overview(self, symbol: str) -> dict[str, Any]:
        data = await self._get(f"/stocks/{symbol}/overview")
        if not isinstance(data, dict):
            raise StockSimError("overview 응답 형식 오류")
        return data

    async def universe(self) -> list[dict[str, Any]]:
        """코스피·코스닥 상장 종목 전체 (symbol·name·market·securityType·isCommonShare)."""
        data = await self._get("/universe")
        stocks = data.get("stocks") if isinstance(data, dict) else None
        if not isinstance(stocks, list) or not all(isinstance(s, dict) for s in stocks):
            raise StockSimError("universe 응답 형식 오류")
        return stocks

    async def market(self) -> dict[str, Any]:
        data = await self._get("/market")
        if not isinstance(data, dict):
            raise StockSimError("market 응답 형식 오류")
        return data

    async def investor_rankings(self, investor: str) -> dict[str, Any]:
        """{investor, rankedAt, netBuy: [{rank, symbol, name, amount, price}], netSell: [...]} (investor: foreigner|institution)"""
        if investor not in ("foreigner", "institution"):
            raise StockSimError(f"investor 값 오류: {investor!r}")
        data = await self._get("/rankings/investors", {"investor": investor})
        if not isinstance(data, dict):
            raise StockSimError("rankings 응답 형식 오류")
        return data

    async def candles_1m(self, symbol: str) -> list[dict[str, Any]]:
        """최근 1분봉 [{time, open, high, low, close, volume}] (오래된 것부터)."""
        data = await self._get(f"/chart/{symbol}", {"timeframe": "1m"})
        candles = data.get("candles") if isinstance(data, dict) else None
        if not isinstance(candles, list):
            raise StockSimError("chart 응답 형식 오류")
        return candles

    async def flow_history(
        self, symbol: str, kind: str, until: str | None = None
    ) -> tuple[list[dict[str, Any]], str | None]:
        """투자자 동향(kind=investors)·공매도(kind=short-selling) 일별 기록 한 페이지 (최대 100일, 오래된 것부터)와
        더 과거 페이지의 until (YYYY-MM-DD). 값은 문자열 그대로."""
        if not _SYMBOL.match(symbol):
            raise StockSimError(f"종목 코드 형식 오류: {symbol!r}")
        if kind not in FLOW_KINDS:
            raise StockSimError(f"수급 종류 오류: {kind!r}")
        if until is not None and not _DATE.match(until):
            raise StockSimError(f"until 형식 오류: {until!r}")
        data = await self._get(f"/stocks/{symbol}/{kind}/history", {"until": until} if until else None)
        records = data.get("records") if isinstance(data, dict) else None
        nxt = data.get("nextUntil") if isinstance(data, dict) else None
        if not isinstance(records, list) or not (nxt is None or isinstance(nxt, str)):
            raise StockSimError("flow history 응답 형식 오류")
        return records, nxt

    async def history(
        self, symbol: str, before: str | None = None, *, index: bool = False, interval: str = "1m"
    ) -> tuple[list[dict[str, Any]], str | None]:
        """1분봉·일봉 과거 기록 한 페이지 (최대 200개, 오래된 것부터)와 더 과거 페이지의 before.

        값은 문자열 그대로 둔다 (지수는 소수점이 있다 — Decimal 로 바꾸는 것은 받는 쪽이 한다).
        index=True 면 코스피·코스닥 지수. interval 은 1m·1d 만.
        """
        if not _SYMBOL.match(symbol):
            raise StockSimError(f"종목 코드 형식 오류: {symbol!r}")
        if interval not in HISTORY_INTERVALS:
            raise StockSimError(f"봉 주기 오류: {interval!r}")
        path = f"/market/{symbol}/history" if index else f"/history/{symbol}"
        params = {"interval": interval} if interval != "1m" else {}
        if before:
            params["before"] = before
        data = await self._get(path, params or None)
        candles = data.get("candles") if isinstance(data, dict) else None
        nxt = data.get("nextBefore") if isinstance(data, dict) else None
        if not isinstance(candles, list) or not (nxt is None or isinstance(nxt, str)):
            raise StockSimError("history 응답 형식 오류")
        return candles, nxt
