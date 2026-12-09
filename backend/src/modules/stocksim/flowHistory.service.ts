import { HttpError } from "../../lib/httpError.js";
import { TtlCache } from "../../lib/ttlCache.js";
import { parseStockSymbol } from "./history.service.js";
import { getTossClient } from "./toss/tossClient.js";
import type { TossInvestorVolume } from "./toss/toss.types.js";

/**
 * 종목 투자자 동향·공매도 일별 과거 기록 — 자동매매 팩터 검증(수급·공매도 팩터) 데이터 수집용.
 *
 * 한 번에 토스 한 페이지(최대 100일)만 돌려준다. 더 과거는 응답의 `nextUntil` 을 다음 `until` 로 넘긴다.
 * 기록은 **오래된 날부터**, 값은 **문자열**이다 (엔진은 Decimal 로만 받는다). 수량은 주식 수, 공매도 금액은 원.
 *
 * | 대상 | 토스 한도(초당) | 이 서버 |
 * |---|---|---|
 * | 투자자 동향·공매도 (STOCK_TRADING_TREND) | 10회 — 화면 수급 조회·장중 수집(`samplerThrottle`)과 공유 | 호출 간격 `flowHistoryThrottle`(300ms), 최신 페이지 60초 캐시 |
 *
 * 과거 페이지는 캐시하지 않는다 (같은 요청이 동시에 오면 한 번만 부른다). 수집기는 같은 페이지를 다시 부르지 않고,
 * `TtlCache` 는 만료된 항목을 지우지 않아 전 종목 × 수십 페이지를 담으면 메모리가 계속 는다.
 *
 * 화면용 `/stocks/:symbol/investors`(최근 60일, 최신순)는 그대로 두고 따로 둔다 — 엔진·화면이 그 형태를 쓴다.
 */

export const FLOW_HISTORY_PAGE = 100;

export interface FlowVolume {
  buy: string;
  sell: string;
  net: string;
}

export interface InvestorHistoryRecord {
  /** KST 거래일 YYYY-MM-DD */
  date: string;
  /** 기록 전체의 마지막 갱신 시각. 당일 기록은 장중 잠정치라 계속 바뀐다 */
  updatedAt: string;
  /** 당일 잠정 기록에서는 null */
  individual: FlowVolume | null;
  /** 등록외국인 기준 */
  foreigner: FlowVolume;
  institution: FlowVolume;
  otherCorporation: FlowVolume | null;
  foreignerHolding: { quantity: string; limit: string; rate: string } | null;
}

export interface InvestorHistoryPage {
  symbol: string;
  /** 오래된 것부터 */
  records: InvestorHistoryRecord[];
  /** 더 과거 페이지의 `until`. 없으면 null */
  nextUntil: string | null;
}

export interface ShortSellingHistoryRecord {
  date: string;
  volume: string;
  amount: string;
  /** 그날 전체(정규장 밖 포함) 대비 비중. 분모가 없으면 null */
  volumeRate: string | null;
  amountRate: string | null;
}

export interface ShortSellingHistoryPage {
  symbol: string;
  records: ShortSellingHistoryRecord[];
  nextUntil: string | null;
}

/** 호출 간격 — 매매동향 한도(초당 10회)의 1/3 (테스트는 0) */
export const flowHistoryThrottle = { intervalMs: 300 };

const latestInvestors = new TtlCache<InvestorHistoryPage>(60_000);
const latestShorts = new TtlCache<ShortSellingHistoryPage>(60_000);
/** 과거 페이지 — 같은 요청이 동시에 오면 한 번만 부르고, 끝나면 남기지 않는다 */
const inflight = new Map<string, Promise<unknown>>();
let nextSlot = 0;

function once<T>(key: string, load: () => Promise<T>): Promise<T> {
  let p = inflight.get(key) as Promise<T> | undefined;
  if (!p) {
    p = load().finally(() => inflight.delete(key));
    inflight.set(key, p);
  }
  return p;
}

export function resetFlowHistoryCache(): void {
  latestInvestors.clear();
  inflight.clear();
  latestShorts.clear();
  nextSlot = 0;
}

async function throttled<T>(call: () => Promise<T>): Promise<T> {
  const now = Date.now();
  const wait = Math.max(0, nextSlot - now);
  nextSlot = Math.max(now, nextSlot) + flowHistoryThrottle.intervalMs;
  if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
  return call();
}

const DATE = /^(\d{4})-(\d{2})-(\d{2})$/;

/** `until` — YYYY-MM-DD 만 (그날 포함). 없으면 최신 페이지 */
export function parseUntil(raw: unknown): string | undefined {
  if (raw == null || raw === "") return undefined;
  const m = typeof raw === "string" ? DATE.exec(raw) : null;
  if (m) {
    const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
    if (d.toISOString().slice(0, 10) === raw) return raw;
  }
  throw HttpError.badRequest("until 은 YYYY-MM-DD 날짜여야 합니다 (예: 2026-11-27).", "INVALID_PARAM");
}

function volume(v: TossInvestorVolume | null | undefined): FlowVolume | null {
  return v ? { buy: v.buyVolume, sell: v.sellVolume, net: v.netBuyVolume } : null;
}

const oldestFirst = <T extends { date: string }>(rows: T[]): T[] => [...rows].sort((a, b) => a.date.localeCompare(b.date));

/** 투자자별 매매동향 한 페이지 */
export function getInvestorHistory(rawSymbol: string, rawUntil: unknown): Promise<InvestorHistoryPage> {
  const symbol = parseStockSymbol(rawSymbol);
  const until = parseUntil(rawUntil);
  const load = async (): Promise<InvestorHistoryPage> => {
    const page = await throttled(() => getTossClient().getInvestorTrading(symbol, FLOW_HISTORY_PAGE, until));
    const records = oldestFirst(
      page.records.map((r) => ({
        date: r.date,
        updatedAt: r.updatedAt,
        individual: volume(r.individual),
        foreigner: volume(r.foreigner) ?? { buy: "0", sell: "0", net: "0" },
        institution: volume(r.institution) ?? { buy: "0", sell: "0", net: "0" },
        otherCorporation: volume(r.otherCorporation),
        foreignerHolding: r.foreignerHolding
          ? { quantity: r.foreignerHolding.holdingQuantity, limit: r.foreignerHolding.limitQuantity, rate: r.foreignerHolding.holdingRate }
          : null,
      }))
    );
    return { symbol, records, nextUntil: records.length > 0 ? page.nextUntil : null };
  };
  return until ? once(`investors:${symbol}:${until}`, load) : latestInvestors.get(symbol, load);
}

/** 공매도 동향 한 페이지 */
export function getShortSellingHistory(rawSymbol: string, rawUntil: unknown): Promise<ShortSellingHistoryPage> {
  const symbol = parseStockSymbol(rawSymbol);
  const until = parseUntil(rawUntil);
  const load = async (): Promise<ShortSellingHistoryPage> => {
    const page = await throttled(() => getTossClient().getShortSelling(symbol, FLOW_HISTORY_PAGE, until));
    const records = oldestFirst(
      page.records.map((r) => ({
        date: r.date,
        volume: r.shortSellingVolume,
        amount: r.shortSellingAmount,
        volumeRate: r.shortSellingVolumeRate,
        amountRate: r.shortSellingAmountRate,
      }))
    );
    return { symbol, records, nextUntil: records.length > 0 ? page.nextUntil : null };
  };
  return until ? once(`shorts:${symbol}:${until}`, load) : latestShorts.get(symbol, load);
}
