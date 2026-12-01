import { beforeEach, describe, expect, it, vi } from "vitest";
import request from "supertest";

import { createFakeTossClient, type FakeTossClient } from "../../testing/fakeTossClient.js";

/** `/api/stocksim/shares` — 자동매매 근사 시가총액용 발행주식수·시장 구분 */
const holder = vi.hoisted(() => ({ client: null as unknown }));
vi.mock("./toss/tossClient.js", () => ({ getTossClient: () => holder.client }));
vi.mock("./dart/dartClient.js", () => ({ getDartClient: () => null }));

const { createApp } = await import("../../app.js");
const { resetMarketDataCache } = await import("./marketData.service.js");

const app = createApp();

describe("shares lookup", () => {
  let toss: FakeTossClient;

  beforeEach(() => {
    toss = createFakeTossClient();
    holder.client = toss;
    resetMarketDataCache();
  });

  it("returns shares as strings with market, and lists symbols Toss did not return", async () => {
    const res = await request(app).get("/api/stocksim/shares").query({ symbols: "000660, 005930,999999" }).expect(200);
    expect(res.body.stocks).toEqual([
      { symbol: "000660", name: "SK하이닉스", market: "KOSPI", securityType: "STOCK", status: "ACTIVE", sharesOutstanding: "1000000" },
      { symbol: "005930", name: "삼성전자", market: "KOSPI", securityType: "STOCK", status: "ACTIVE", sharesOutstanding: "1000000" },
    ]);
    expect(res.body.missing).toEqual(["999999"]);
    // 한 번에 받는다
    expect(toss.calls.filter((c) => c.method === "getStocks").map((c) => c.args[0])).toEqual([["000660", "005930", "999999"]]);
  });

  it("caches the same batch for a day (order does not matter)", async () => {
    await request(app).get("/api/stocksim/shares").query({ symbols: "005930,000660" }).expect(200);
    await request(app).get("/api/stocksim/shares").query({ symbols: "000660,005930" }).expect(200);
    expect(toss.calls.filter((c) => c.method === "getStocks")).toHaveLength(1);
  });

  it("rejects empty, too many, or malformed symbols", async () => {
    await request(app).get("/api/stocksim/shares").expect(400);
    const many = Array.from({ length: 201 }, (_, i) => String(i).padStart(6, "0")).join(",");
    await request(app).get("/api/stocksim/shares").query({ symbols: many }).expect(400);
    await request(app).get("/api/stocksim/shares").query({ symbols: "00593$" }).expect(400);
    expect(toss.calls.filter((c) => c.method === "getStocks")).toHaveLength(0);
  });
});
