import { env } from "../../../config/env.js";
import { HttpError } from "../../../lib/httpError.js";

/**
 * 업비트 공개 시세 클라이언트 — 키가 필요 없는 시세 조회(Quotation) API 만 (자동매매 코인 전환, 2026-12-01).
 *
 * 주문·자산 API 는 만들지 않는다. 키도 없다.
 * - `GET /candles/days` · `/candles/minutes/1` — `to` 보다 이전 봉을 최신순으로 최대 200개. 일봉 경계는 KST 09:00
 * - `GET /trades/ticks` — 최근 체결 (최신순, 최대 500개)
 * - `GET /orderbook` — 호가 (최우선 호가가 첫 번째)
 * 호출 한도는 이 서버의 공인 IP 기준이다 — 간격·캐시는 `cryptoMarket.service.ts` 가 지킨다.
 */

export interface UpbitCandle {
  candle_date_time_utc: string;
  candle_date_time_kst: string;
  opening_price: number;
  high_price: number;
  low_price: number;
  trade_price: number;
  candle_acc_trade_volume: number;
}

/** 예전 이름 (일봉) */
export type UpbitDayCandle = UpbitCandle;

export interface UpbitTradeTick {
  market: string;
  /** 체결 시각 (ms) */
  timestamp: number;
  trade_price: number;
  trade_volume: number;
  /** ASK = 매도 체결, BID = 매수 체결 */
  ask_bid: string;
  /**
   * 체결 번호 — 유일하지만 순서를 보장하지는 않는다.
   * 17자리(예: 17961069606410001)라 JS 숫자로 읽으면 끝자리가 뭉개진다 → 원문 그대로 문자열로 읽는다 (`quoteBigIds`)
   */
  sequential_id: string;
}

/** JSON 원문에서 큰 정수 필드를 따옴표로 감싸 문자열로 읽게 한다 (Number 의 2^53 정밀도를 넘는 값). */
export function quoteBigIds(text: string, field: string): string {
  return text.replace(new RegExp(`"${field}"\\s*:\\s*(-?\\d+)`, "g"), `"${field}":"$1"`);
}

export interface UpbitOrderbookUnit {
  ask_price: number;
  bid_price: number;
  ask_size: number;
  bid_size: number;
}

export interface UpbitOrderbook {
  market: string;
  timestamp: number;
  orderbook_units: UpbitOrderbookUnit[];
}

/** 백엔드가 여는 분봉 단위 — 1분(엔진 지표 미리 채우기·수집), 240분(4시간봉, T2 그림자) */
export type MinuteUnit = 1 | 240;

export interface UpbitClient {
  /** 최신순. `to` 는 오프셋이 있는 ISO 시각 (그 시각 이전 봉만) */
  getDayCandles(market: string, count: number, to?: string): Promise<UpbitCandle[]>;
  /** 분봉 (unit 분, 기본 1 — 240 은 4시간봉), 최신순 */
  getMinuteCandles(market: string, count: number, to?: string, unit?: MinuteUnit): Promise<UpbitCandle[]>;
  /** 최근 체결, 최신순 */
  getTradeTicks(market: string, count: number): Promise<UpbitTradeTick[]>;
  getOrderbook(markets: string[]): Promise<UpbitOrderbook[]>;
}

export interface UpbitClientOptions {
  baseUrl: string;
  fetch?: typeof fetch;
}

const TIMEOUT_MS = 15_000;

export function createUpbitClient(options: UpbitClientOptions): UpbitClient {
  const baseUrl = options.baseUrl.replace(/\/$/, "");
  const doFetch = options.fetch ?? fetch;

  async function getArray<T>(path: string, query: Record<string, string>, bigIdField?: string): Promise<T[]> {
    const qs = new URLSearchParams(query);
    let res: Response;
    try {
      res = await doFetch(`${baseUrl}${path}?${qs}`, {
        headers: { Accept: "application/json" },
        signal: AbortSignal.timeout(TIMEOUT_MS),
      });
    } catch (e) {
      throw new HttpError(503, "UPBIT_UNREACHABLE", `업비트 시세에 연결하지 못했습니다: ${(e as Error).name}`);
    }
    if (res.status === 429) {
      // 어느 묶음(경로)이 넘쳤는지 알아야 고칠 수 있다. 경로만 남긴다
      console.warn(`[upbit] 429 rate limited: ${path}`);
      throw new HttpError(503, "UPBIT_RATE_LIMITED", "업비트 시세 요청 한도를 넘었습니다. 잠시 후 다시 시도하세요.");
    }
    if (!res.ok) {
      throw new HttpError(503, "UPBIT_ERROR", `업비트 시세 응답 오류 (HTTP ${res.status})`);
    }
    let body: unknown;
    try {
      const text = await res.text();
      body = JSON.parse(bigIdField ? quoteBigIds(text, bigIdField) : text);
    } catch {
      throw new HttpError(503, "UPBIT_ERROR", "업비트 시세 응답 형식이 예상과 다릅니다.");
    }
    if (!Array.isArray(body)) {
      throw new HttpError(503, "UPBIT_ERROR", "업비트 시세 응답 형식이 예상과 다릅니다.");
    }
    return body as T[];
  }

  const page = (market: string, count: number, to?: string) => ({ market, count: String(count), ...(to ? { to } : {}) });

  return {
    getDayCandles: (market, count, to) => getArray<UpbitCandle>("/candles/days", page(market, count, to)),
    getMinuteCandles: (market, count, to, unit = 1) =>
      getArray<UpbitCandle>(`/candles/minutes/${unit}`, page(market, count, to)),
    getTradeTicks: (market, count) =>
      getArray<UpbitTradeTick>("/trades/ticks", { market, count: String(count) }, "sequential_id"),
    getOrderbook: (markets) => getArray<UpbitOrderbook>("/orderbook", { markets: markets.join(",") }),
  };
}

let singleton: UpbitClient | null = null;

export function getUpbitClient(): UpbitClient {
  singleton ??= createUpbitClient({ baseUrl: env.UPBIT_API_BASE_URL });
  return singleton;
}
