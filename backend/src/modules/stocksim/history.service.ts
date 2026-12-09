import { HttpError } from "../../lib/httpError.js";
import { TtlCache } from "../../lib/ttlCache.js";
import { CANDLE_PAGE } from "./candleSeries.js";
import { getIndexCandlePage, parseIndexSymbol } from "./market.service.js";
import { getTossClient } from "./toss/tossClient.js";
import type { TossCandle } from "./toss/toss.types.js";

/**
 * 1분봉·일봉 과거 기록 — 자동매매 학습·검증 데이터용 (`trader ml collect`, `--interval 1d` 는 스윙 검증).
 *
 * 한 번에 토스 한 페이지(최대 200개)만 돌려준다. 과거로 더 가려면 응답의 `nextBefore` 를 다음 `before` 로 넘긴다.
 * 값은 **문자열**이다 — 엔진은 금액을 Decimal 로만 다루고 float 를 받지 않는다 (지수는 소수점이 있다).
 *
 * | 대상 | 토스 한도(초당) | 이 서버 |
 * |---|---|---|
 * | 종목 1분봉·일봉 | 20회 (차트·관심종목 화면과 공유) | 호출 간격 `historyThrottle` (수집이 한도를 다 쓰지 않게), 과거 페이지 1시간 캐시 |
 * | 지수 1분봉·일봉 | 5회 (MARKET_INDICATOR_CHART) | 시장 화면과 같은 `marketThrottle` |
 *
 * 과거 페이지는 바뀌지 않으므로 오래 캐시한다. `before` 가 없는 최신 페이지는 진행 중인 봉이 있어 짧게 둔다.
 */

export interface HistoryCandle {
  time: string;
  open: string;
  high: string;
  low: string;
  close: string;
  volume: string;
}

export type HistoryInterval = "1m" | "1d";

export interface HistoryPage {
  symbol: string;
  interval: HistoryInterval;
  /** 오래된 것부터 */
  candles: HistoryCandle[];
  /** 더 과거 페이지의 `before`. 없으면 null */
  nextBefore: string | null;
}

/** 종목 1분봉 호출 간격 — 초당 20회 한도의 1/3 (테스트는 0) */
export const historyThrottle = { intervalMs: 150 };

const pastCache = new TtlCache<HistoryPage>(60 * 60_000);
const latestCache = new TtlCache<HistoryPage>(20_000);
let nextSlot = 0;

export function resetHistoryCache(): void {
  pastCache.clear();
  latestCache.clear();
  nextSlot = 0;
}

async function throttled<T>(call: () => Promise<T>): Promise<T> {
  const now = Date.now();
  const wait = Math.max(0, nextSlot - now);
  nextSlot = Math.max(now, nextSlot) + historyThrottle.intervalMs;
  if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
  return call();
}

const ISO_WITH_ZONE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:\d{2})$/;

/** `before` — 오프셋(또는 Z)이 있는 ISO 시각만. 없으면 최신 페이지 */
export function parseBefore(raw: unknown): string | undefined {
  if (raw == null || raw === "") return undefined;
  if (typeof raw !== "string" || !ISO_WITH_ZONE.test(raw) || Number.isNaN(Date.parse(raw))) {
    throw HttpError.badRequest("before 는 오프셋이 있는 ISO 시각이어야 합니다 (예: 2026-11-27T09:00:00+09:00).", "INVALID_PARAM");
  }
  return raw;
}

/** `interval` — 1m(기본)·1d 만 */
export function parseInterval(raw: unknown): HistoryInterval {
  if (raw == null || raw === "") return "1m";
  if (raw === "1m" || raw === "1d") return raw;
  throw HttpError.badRequest("interval 은 1m 또는 1d 입니다.", "INVALID_PARAM");
}

const STOCK_SYMBOL = /^[A-Z0-9]{1,12}$/;

export function parseStockSymbol(raw: string): string {
  const symbol = raw.trim().toUpperCase();
  if (!STOCK_SYMBOL.test(symbol)) throw HttpError.badRequest("종목 코드 형식이 아닙니다.", "INVALID_SYMBOL");
  return symbol;
}

function toPage(
  symbol: string,
  interval: HistoryInterval,
  candles: Omit<TossCandle, "currency">[],
  nextBefore: string | null
): HistoryPage {
  return {
    symbol,
    interval,
    candles: candles
      .map((c) => ({
        time: c.timestamp,
        open: c.openPrice,
        high: c.highPrice,
        low: c.lowPrice,
        close: c.closePrice,
        volume: c.volume,
      }))
      .sort((a, b) => Date.parse(a.time) - Date.parse(b.time)),
    nextBefore: candles.length > 0 ? nextBefore : null,
  };
}

function cached(key: string, before: string | undefined, load: () => Promise<HistoryPage>): Promise<HistoryPage> {
  return (before ? pastCache : latestCache).get(key, load);
}

/** 종목 1분봉·일봉 한 페이지 */
export function getStockHistory(rawSymbol: string, rawBefore: unknown, rawInterval?: unknown): Promise<HistoryPage> {
  const symbol = parseStockSymbol(rawSymbol);
  const before = parseBefore(rawBefore);
  const interval = parseInterval(rawInterval);
  return cached(`stock:${interval}:${symbol}:${before ?? ""}`, before, async () => {
    const page = await throttled(() => getTossClient().getCandles(symbol, interval, CANDLE_PAGE, before));
    return toPage(symbol, interval, page.candles, page.nextBefore);
  });
}

/** 지수(코스피·코스닥) 1분봉·일봉 한 페이지 */
export function getIndexHistory(rawSymbol: string, rawBefore: unknown, rawInterval?: unknown): Promise<HistoryPage> {
  const symbol = parseIndexSymbol(rawSymbol);
  const before = parseBefore(rawBefore);
  const interval = parseInterval(rawInterval);
  return cached(`index:${interval}:${symbol}:${before ?? ""}`, before, async () => {
    const page = await getIndexCandlePage(symbol, interval, CANDLE_PAGE, before);
    return toPage(symbol, interval, page.candles, page.nextBefore);
  });
}
