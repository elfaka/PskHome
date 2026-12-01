import { env } from "../../../config/env.js";
import { HttpError } from "../../../lib/httpError.js";

/**
 * 업비트 공개 시세 클라이언트 — 일봉만 (자동매매 코인 시험용, 2026-12-01).
 *
 * 키가 필요 없는 시세 조회(Quotation) API 만 쓴다. 주문·자산 API 는 만들지 않는다.
 * `GET /candles/days?market=KRW-BTC&count=200&to=…` — `to` 보다 이전 일봉을 최신순으로 최대 200개.
 * 일봉 경계는 KST 09:00 (UTC 00:00) 이다.
 */

export interface UpbitDayCandle {
  candle_date_time_utc: string;
  candle_date_time_kst: string;
  opening_price: number;
  high_price: number;
  low_price: number;
  trade_price: number;
  candle_acc_trade_volume: number;
}

export interface UpbitClient {
  /** 최신순. `to` 는 오프셋이 있는 ISO 시각 (그 시각 이전 봉만) */
  getDayCandles(market: string, count: number, to?: string): Promise<UpbitDayCandle[]>;
}

export interface UpbitClientOptions {
  baseUrl: string;
  fetch?: typeof fetch;
}

const TIMEOUT_MS = 15_000;

export function createUpbitClient(options: UpbitClientOptions): UpbitClient {
  const baseUrl = options.baseUrl.replace(/\/$/, "");
  const doFetch = options.fetch ?? fetch;

  return {
    async getDayCandles(market, count, to) {
      const qs = new URLSearchParams({ market, count: String(count), ...(to ? { to } : {}) });
      let res: Response;
      try {
        res = await doFetch(`${baseUrl}/candles/days?${qs}`, {
          headers: { Accept: "application/json" },
          signal: AbortSignal.timeout(TIMEOUT_MS),
        });
      } catch (e) {
        throw new HttpError(503, "UPBIT_UNREACHABLE", `업비트 시세에 연결하지 못했습니다: ${(e as Error).name}`);
      }
      if (res.status === 429) {
        console.warn("[upbit] 429 rate limited: /candles/days");
        throw new HttpError(503, "UPBIT_RATE_LIMITED", "업비트 시세 요청 한도를 넘었습니다. 잠시 후 다시 시도하세요.");
      }
      if (!res.ok) {
        throw new HttpError(503, "UPBIT_ERROR", `업비트 시세 응답 오류 (HTTP ${res.status})`);
      }
      const body = (await res.json()) as unknown;
      if (!Array.isArray(body)) {
        throw new HttpError(503, "UPBIT_ERROR", "업비트 시세 응답 형식이 예상과 다릅니다.");
      }
      return body as UpbitDayCandle[];
    },
  };
}

let singleton: UpbitClient | null = null;

export function getUpbitClient(): UpbitClient {
  singleton ??= createUpbitClient({ baseUrl: env.UPBIT_API_BASE_URL });
  return singleton;
}
