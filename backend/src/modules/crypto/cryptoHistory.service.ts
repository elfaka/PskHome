import { HttpError } from "../../lib/httpError.js";
import { TtlCache } from "../../lib/ttlCache.js";
import { getUpbitClient, type UpbitDayCandle } from "./upbit/upbitClient.js";

/**
 * 코인 원화 일봉 과거 기록 — 자동매매 코인 시험(C1~C3)용. KRW-BTC·KRW-ETH 만.
 *
 * 한 번에 업비트 한 페이지(최대 200일)만 돌려준다. 더 과거는 응답의 `nextTo` 를 다음 `to` 로 넘긴다.
 * 봉 시각은 KST 09:00 시작(`…T09:00:00+09:00`), 값은 **문자열**이다 (엔진은 Decimal 로만 받는다).
 *
 * 업비트 시세 조회 한도(초당 10회)는 이 서버의 공인 IP 기준이다 → 호출 간격 `cryptoThrottle`(200ms).
 * 최신 페이지만 60초 캐시하고 과거 페이지는 남기지 않는다 (`TtlCache` 는 만료 항목을 지우지 않는다).
 */

export interface HistoryCandle {
  time: string;
  open: string;
  high: string;
  low: string;
  close: string;
  volume: string;
}

const ISO_WITH_ZONE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:\d{2})$/;

/** `to` — 오프셋(또는 Z)이 있는 ISO 시각만. 없으면 최신 페이지 */
export function parseTo(raw: unknown): string | undefined {
  if (raw == null || raw === "") return undefined;
  if (typeof raw !== "string" || !ISO_WITH_ZONE.test(raw) || Number.isNaN(Date.parse(raw))) {
    throw HttpError.badRequest("to 는 오프셋이 있는 ISO 시각이어야 합니다 (예: 2026-11-27T00:00:00Z).", "INVALID_PARAM");
  }
  return raw;
}

export const CRYPTO_MARKETS = ["KRW-BTC", "KRW-ETH"] as const;
export const CRYPTO_PAGE = 200;

export interface CryptoHistoryPage {
  market: string;
  /** 오래된 것부터 */
  candles: HistoryCandle[];
  /** 더 과거 페이지의 `to`. 없으면 null */
  nextTo: string | null;
}

export const cryptoThrottle = { intervalMs: 200 };

const latest = new TtlCache<CryptoHistoryPage>(60_000);
const inflight = new Map<string, Promise<CryptoHistoryPage>>();
let nextSlot = 0;

export function resetCryptoHistoryCache(): void {
  latest.clear();
  inflight.clear();
  nextSlot = 0;
}

async function throttled<T>(call: () => Promise<T>): Promise<T> {
  const now = Date.now();
  const wait = Math.max(0, nextSlot - now);
  nextSlot = Math.max(now, nextSlot) + cryptoThrottle.intervalMs;
  if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
  return call();
}

export function parseMarket(raw: string): string {
  const market = raw.trim().toUpperCase();
  if (!(CRYPTO_MARKETS as readonly string[]).includes(market)) {
    throw HttpError.badRequest(`지원하는 마켓은 ${CRYPTO_MARKETS.join(", ")} 입니다.`, "INVALID_SYMBOL");
  }
  return market;
}

const str = (v: unknown): string => (typeof v === "number" && Number.isFinite(v) ? String(v) : "");

function toCandle(c: UpbitDayCandle): HistoryCandle | null {
  const kst = typeof c.candle_date_time_kst === "string" ? c.candle_date_time_kst : "";
  const candle = {
    time: `${kst}+09:00`,
    open: str(c.opening_price),
    high: str(c.high_price),
    low: str(c.low_price),
    close: str(c.trade_price),
    volume: str(c.candle_acc_trade_volume),
  };
  const ok = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$/.test(kst) && Object.values(candle).every((v) => v !== "");
  return ok ? candle : null;
}

/** 코인 원화 일봉 한 페이지 */
export function getCryptoHistory(rawMarket: string, rawTo: unknown): Promise<CryptoHistoryPage> {
  const market = parseMarket(rawMarket);
  const to = parseTo(rawTo);
  const load = async (): Promise<CryptoHistoryPage> => {
    const raw = await throttled(() => getUpbitClient().getDayCandles(market, CRYPTO_PAGE, to));
    const candles = raw
      .map(toCandle)
      .filter((c): c is HistoryCandle => c !== null)
      .sort((a, b) => Date.parse(a.time) - Date.parse(b.time));
    const oldest = raw.reduce<string | null>(
      (min, c) => (typeof c.candle_date_time_utc === "string" && (min === null || c.candle_date_time_utc < min) ? c.candle_date_time_utc : min),
      null
    );
    return { market, candles, nextTo: candles.length > 0 && oldest ? `${oldest}Z` : null };
  };
  if (!to) return latest.get(market, load);
  const key = `${market}:${to}`;
  let p = inflight.get(key);
  if (!p) {
    p = load().finally(() => inflight.delete(key));
    inflight.set(key, p);
  }
  return p;
}
