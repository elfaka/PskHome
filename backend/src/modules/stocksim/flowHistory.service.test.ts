import { beforeEach, describe, expect, it, vi } from "vitest";
import request from "supertest";

import { createFakeTossClient, type FakeTossClient } from "../../testing/fakeTossClient.js";
import type { TossInvestorTradingRecord, TossShortSellingRecord } from "./toss/toss.types.js";

/** `/api/stocksim/stocks/:symbol/investors/history`, `/short-selling/history` — 팩터 검증 수집용 일별 과거 기록 */
const holder = vi.hoisted(() => ({ client: null as unknown }));
vi.mock("./toss/tossClient.js", () => ({ getTossClient: () => holder.client }));
vi.mock("./dart/dartClient.js", () => ({ getDartClient: () => null }));

const { createApp } = await import("../../app.js");
const { flowHistoryThrottle, resetFlowHistoryCache, parseUntil } = await import("./flowHistory.service.js");

const app = createApp();

/** 2026-01-01 부터 평일 n 일 (오래된 것부터) */
function weekdays(n: number): string[] {
  const out: string[] = [];
  const d = new Date(Date.UTC(2026, 0, 1));
  while (out.length < n) {
    const wd = d.getUTCDay();
    if (wd !== 0 && wd !== 6) out.push(d.toISOString().slice(0, 10));
    d.setUTCDate(d.getUTCDate() + 1);
  }
  return out;
}

/** 토스처럼: until(그날 포함) 이전 최신순 count 개, 더 있으면 nextUntil = 다음 페이지의 첫 날짜 */
function paged<T>(days: string[], make: (date: string) => T) {
  return (count: number, until?: string) => {
    const upto = days.filter((d) => !until || d <= until).reverse();
    const page = upto.slice(0, count);
    return { records: page.map(make), nextUntil: upto[count] ?? null };
  };
}

const vol = (net: number) => ({ buyVolume: String(1000 + Math.max(net, 0)), sellVolume: String(1000 - Math.min(net, 0)), netBuyVolume: String(net) });

function investorRecord(date: string): TossInvestorTradingRecord {
  return {
    date,
    updatedAt: `${date}T18:00:00+09:00`,
    individual: vol(-30),
    foreigner: vol(20),
    institution: vol(10),
    otherCorporation: null,
    foreignerHolding: { holdingQuantity: "500", limitQuantity: "1000", holdingRate: "50.00" },
  };
}

function shortRecord(date: string): TossShortSellingRecord {
  return { date, shortSellingVolume: "7", shortSellingAmount: "700000", shortSellingVolumeRate: "0.0123", shortSellingAmountRate: null };
}

describe("investor flow / short-selling history pages", () => {
  let toss: FakeTossClient;
  const days = weekdays(230);

  beforeEach(() => {
    toss = createFakeTossClient();
    const inv = paged(days, investorRecord);
    const sh = paged(days, shortRecord);
    toss.getInvestorTrading = async (symbol, count, until) => {
      toss.calls.push({ method: "getInvestorTrading", args: [symbol, count, until] });
      return inv(count, until);
    };
    toss.getShortSelling = async (symbol, count, until) => {
      toss.calls.push({ method: "getShortSelling", args: [symbol, count, until] });
      return sh(count, until);
    };
    holder.client = toss;
    flowHistoryThrottle.intervalMs = 0;
    resetFlowHistoryCache();
  });

  it("returns investor pages oldest-first as strings and walks back with nextUntil", async () => {
    const first = await request(app).get("/api/stocksim/stocks/005930/investors/history").expect(200);
    expect(first.body.symbol).toBe("005930");
    expect(first.body.records).toHaveLength(100);
    const dates: string[] = first.body.records.map((r: { date: string }) => r.date);
    expect([...dates].sort()).toEqual(dates);
    expect(dates.at(-1)).toBe(days.at(-1));
    expect(first.body.records[0]).toEqual({
      date: dates[0],
      updatedAt: `${dates[0]}T18:00:00+09:00`,
      individual: { buy: "1000", sell: "1030", net: "-30" },
      foreigner: { buy: "1020", sell: "1000", net: "20" },
      institution: { buy: "1010", sell: "1000", net: "10" },
      otherCorporation: null,
      foreignerHolding: { quantity: "500", limit: "1000", rate: "50.00" },
    });

    const second = await request(app)
      .get("/api/stocksim/stocks/005930/investors/history")
      .query({ until: first.body.nextUntil })
      .expect(200);
    expect(second.body.records).toHaveLength(100);
    expect(second.body.records.at(-1).date < dates[0]).toBe(true);

    const third = await request(app)
      .get("/api/stocksim/stocks/005930/investors/history")
      .query({ until: second.body.nextUntil })
      .expect(200);
    expect(third.body.records).toHaveLength(30);
    expect(third.body.records[0].date).toBe(days[0]);
    expect(third.body.nextUntil).toBeNull();

    expect(toss.calls.filter((c) => c.method === "getInvestorTrading").map((c) => c.args)).toEqual([
      ["005930", 100, undefined],
      ["005930", 100, first.body.nextUntil],
      ["005930", 100, second.body.nextUntil],
    ]);
  });

  it("returns short-selling pages in the same shape", async () => {
    const res = await request(app).get("/api/stocksim/stocks/005930/short-selling/history").query({ until: days[49] }).expect(200);
    expect(res.body.records).toHaveLength(50);
    expect(res.body.records.at(-1)).toEqual({ date: days[49], volume: "7", amount: "700000", volumeRate: "0.0123", amountRate: null });
    expect(res.body.nextUntil).toBeNull();
  });

  it("an empty page has no nextUntil", async () => {
    toss.getInvestorTrading = async () => ({ records: [], nextUntil: "2000-01-01" });
    const res = await request(app).get("/api/stocksim/stocks/005930/investors/history").query({ until: "2001-01-01" }).expect(200);
    expect(res.body).toEqual({ symbol: "005930", records: [], nextUntil: null });
  });

  it("caches the latest page briefly but does not keep past pages", async () => {
    await request(app).get("/api/stocksim/stocks/005930/investors/history").expect(200);
    await request(app).get("/api/stocksim/stocks/005930/investors/history").expect(200);
    await request(app).get("/api/stocksim/stocks/005930/investors/history").query({ until: days[100] }).expect(200);
    await request(app).get("/api/stocksim/stocks/005930/investors/history").query({ until: days[100] }).expect(200);
    expect(toss.calls.filter((c) => c.method === "getInvestorTrading")).toHaveLength(3);
  });

  it("joins concurrent requests for the same past page", async () => {
    await Promise.all([
      request(app).get("/api/stocksim/stocks/005930/short-selling/history").query({ until: days[100] }).expect(200),
      request(app).get("/api/stocksim/stocks/005930/short-selling/history").query({ until: days[100] }).expect(200),
    ]);
    expect(toss.calls.filter((c) => c.method === "getShortSelling").length).toBeLessThanOrEqual(2);
  });

  it("rejects bad until and symbols", async () => {
    for (const until of ["2026-13-01", "2026-02-30", "20260101", "2026-01-01T00:00:00+09:00"]) {
      const res = await request(app).get("/api/stocksim/stocks/005930/investors/history").query({ until }).expect(400);
      expect(res.body.error.code).toBe("INVALID_PARAM");
    }
    const bad = await request(app).get("/api/stocksim/stocks/../short-selling/history");
    expect(bad.status).toBeGreaterThanOrEqual(400);
    const sym = await request(app).get("/api/stocksim/stocks/%24%24/investors/history").expect(400);
    expect(sym.body.error.code).toBe("INVALID_SYMBOL");
    expect(toss.calls).toHaveLength(0);
  });

  it("parses until", () => {
    expect(parseUntil(undefined)).toBeUndefined();
    expect(parseUntil("")).toBeUndefined();
    expect(parseUntil("2024-02-29")).toBe("2024-02-29");
    expect(() => parseUntil("2023-02-29")).toThrow();
    expect(() => parseUntil(["2024-01-01"])).toThrow();
  });

  it("passes until to Toss only when given", async () => {
    const calls: string[] = [];
    const real = createFakeTossClient();
    holder.client = real;
    await request(app).get("/api/stocksim/stocks/005930/short-selling/history").expect(200);
    await request(app).get("/api/stocksim/stocks/005930/short-selling/history").query({ until: "2026-10-01" }).expect(200);
    for (const c of real.calls) calls.push(JSON.stringify(c.args));
    expect(calls).toEqual(['["005930",100]', '["005930",100,"2026-10-01"]']);
  });
});
