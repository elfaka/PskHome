import { TtlCache } from "../../lib/ttlCache.js";
import { CRYPTO_PAGE, parseMarket, parseTo, toCandle, type HistoryCandle } from "./cryptoHistory.service.js";
import { resetUpbitThrottle, throttled } from "./throttle.js";
import { HttpError } from "../../lib/httpError.js";
import { getUpbitClient, type MinuteUnit, type UpbitOrderbook, type UpbitTradeTick } from "./upbit/upbitClient.js";

/**
 * 코인 실시세 — 자동매매 엔진이 백엔드를 거쳐 읽는 업비트 공개 시세 (KRW-BTC·KRW-ETH 만, 코인 전환 P2).
 *
 * | 조회 | 응답 | 캐시 |
 * |---|---|---|
 * | `/crypto/:market/trades` | 최근 체결 50건 (오래된 것부터, 체결 번호·시각·가격·수량·방향) | 1초 |
 * | `/crypto/:market/orderbook` | 호가 (최우선부터 최대 15단계, 가격·잔량) | 1초 |
 * | `/crypto/:market/candles?to=` | 1분봉 한 페이지 (최대 200개, 오래된 것부터, nextTo) — 지표 미리 채우기 | 최신만 20초 |
 * | `/crypto/:market/candles?unit=240&to=` | 4시간봉 한 페이지 (KST 01·05·09·13·17·21시 시작) — T2 그림자 판단 | 최신만 20초 |
 *
 * 값은 모두 **문자열**이다 (엔진은 Decimal 로만 받는다). 시각은 UTC ISO (`…Z`).
 * 같은 요청이 동시에 오면 한 번만 부른다 (캐시의 single-flight). 호출 간격은 모든 crypto 조회가 함께 쓴다 (`throttle.ts`).
 */

export const TRADES_COUNT = 50;

export interface CryptoTrade {
  /** 업비트 체결 번호 — 중복 제거용 (순서는 시각으로 본다) */
  id: string;
  time: string;
  price: string;
  volume: string;
  /** BUY = 매수 체결(매도 호가를 산 것), SELL = 매도 체결 */
  side: "BUY" | "SELL";
}

export interface CryptoTrades {
  market: string;
  /** 오래된 것부터 */
  trades: CryptoTrade[];
}

export interface CryptoBookLevel {
  price: string;
  size: string;
}

export interface CryptoOrderbook {
  market: string;
  time: string;
  /** 최우선(가장 높은 매수 호가)부터 */
  bids: CryptoBookLevel[];
  /** 최우선(가장 낮은 매도 호가)부터 */
  asks: CryptoBookLevel[];
}

export interface CryptoCandlePage {
  market: string;
  interval: "1m" | "240m";
  candles: HistoryCandle[];
  nextTo: string | null;
}

const tradesCache = new TtlCache<CryptoTrades>(1_000);
const bookCache = new TtlCache<CryptoOrderbook>(1_000);
const latestCandles = new TtlCache<CryptoCandlePage>(20_000);
const inflight = new Map<string, Promise<CryptoCandlePage>>();

export function resetCryptoMarketCache(): void {
  tradesCache.clear();
  bookCache.clear();
  latestCandles.clear();
  inflight.clear();
  resetUpbitThrottle();
}

const num = (v: unknown): string | null => (typeof v === "number" && Number.isFinite(v) ? String(v) : null);

function toTrade(t: UpbitTradeTick): CryptoTrade | null {
  const price = num(t.trade_price);
  const volume = num(t.trade_volume);
  if (price === null || volume === null || !Number.isFinite(t.timestamp) || t.sequential_id == null) return null;
  return {
    id: String(t.sequential_id),
    time: new Date(t.timestamp).toISOString(),
    price,
    volume,
    side: t.ask_bid === "BID" ? "BUY" : "SELL",
  };
}

export function getCryptoTrades(rawMarket: string): Promise<CryptoTrades> {
  const market = parseMarket(rawMarket);
  return tradesCache.get(market, async () => {
    const raw = await throttled(() => getUpbitClient().getTradeTicks(market, TRADES_COUNT));
    const trades = raw
      .map(toTrade)
      .filter((t): t is CryptoTrade => t !== null)
      .sort((a, b) => Date.parse(a.time) - Date.parse(b.time) || a.id.length - b.id.length || a.id.localeCompare(b.id));
    return { market, trades };
  });
}

function toBook(b: UpbitOrderbook): CryptoOrderbook {
  const units = Array.isArray(b.orderbook_units) ? b.orderbook_units : [];
  const level = (price: unknown, size: unknown): CryptoBookLevel | null => {
    const p = num(price);
    const s = num(size);
    return p !== null && s !== null ? { price: p, size: s } : null;
  };
  return {
    market: b.market,
    time: new Date(b.timestamp).toISOString(),
    bids: units.map((u) => level(u.bid_price, u.bid_size)).filter((x): x is CryptoBookLevel => x !== null),
    asks: units.map((u) => level(u.ask_price, u.ask_size)).filter((x): x is CryptoBookLevel => x !== null),
  };
}

export function getCryptoOrderbook(rawMarket: string): Promise<CryptoOrderbook> {
  const market = parseMarket(rawMarket);
  return bookCache.get(market, async () => {
    const [book] = await throttled(() => getUpbitClient().getOrderbook([market]));
    if (!book) return { market, time: new Date().toISOString(), bids: [], asks: [] };
    return toBook(book);
  });
}

/** unit 쿼리 — 없거나 "1" 이면 1분봉(지금과 같다), "240" 이면 4시간봉. 다른 값은 거부 */
export function parseUnit(raw: unknown): MinuteUnit {
  if (raw == null || raw === "" || raw === "1") return 1;
  if (raw === "240") return 240;
  throw HttpError.badRequest("unit 은 1 또는 240 이어야 합니다.", "INVALID_PARAM");
}

export function getCryptoMinuteCandles(rawMarket: string, rawTo: unknown, rawUnit?: unknown): Promise<CryptoCandlePage> {
  const market = parseMarket(rawMarket);
  const to = parseTo(rawTo);
  const unit = parseUnit(rawUnit);
  const load = async (): Promise<CryptoCandlePage> => {
    const raw = await throttled(() => getUpbitClient().getMinuteCandles(market, CRYPTO_PAGE, to, unit));
    const candles = raw
      .map(toCandle)
      .filter((c): c is HistoryCandle => c !== null)
      .sort((a, b) => Date.parse(a.time) - Date.parse(b.time));
    const oldest = raw.reduce<string | null>(
      (min, c) => (typeof c.candle_date_time_utc === "string" && (min === null || c.candle_date_time_utc < min) ? c.candle_date_time_utc : min),
      null
    );
    return {
      market,
      interval: unit === 1 ? "1m" : "240m",
      candles,
      nextTo: candles.length > 0 && oldest ? `${oldest}Z` : null,
    };
  };
  if (!to) return latestCandles.get(unit === 1 ? market : `${market}:${unit}`, load);
  const key = `${market}:${unit}:${to}`;
  let p = inflight.get(key);
  if (!p) {
    p = load().finally(() => inflight.delete(key));
    inflight.set(key, p);
  }
  return p;
}
