import { beforeEach, describe, expect, it, vi } from "vitest";
import request from "supertest";

import type { UpbitCandle, UpbitClient, UpbitOrderbook, UpbitTradeTick } from "./upbit/upbitClient.js";

/** `/api/crypto/:market/{trades,orderbook,candles}` — 엔진이 읽는 업비트 실시세 (KRW-BTC·KRW-ETH 만) */
const holder = vi.hoisted(() => ({ client: null as unknown }));
vi.mock("./upbit/upbitClient.js", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./upbit/upbitClient.js")>()),
  getUpbitClient: () => holder.client,
}));
vi.mock("../stocksim/dart/dartClient.js", () => ({ getDartClient: () => null }));

const { createApp } = await import("../../app.js");
const { resetCryptoMarketCache } = await import("./cryptoMarket.service.js");
const { upbitThrottle } = await import("./throttle.js");

const app = createApp();

const T = Date.UTC(2026, 11, 1, 6, 0, 0);

function fake() {
  const calls: string[] = [];
  const ticks: UpbitTradeTick[] = [
    { market: "KRW-BTC", timestamp: T + 2000, trade_price: 100_002_000, trade_volume: 0.0001, ask_bid: "BID", sequential_id: "17961069606410003" },
    { market: "KRW-BTC", timestamp: T + 1000, trade_price: 100_001_000, trade_volume: 0.00012345, ask_bid: "ASK", sequential_id: "17961069606410002" },
    { market: "KRW-BTC", timestamp: T + 1000, trade_price: 100_001_000, trade_volume: 0.5, ask_bid: "BID", sequential_id: "17961069606410001" },
  ];
  const book: UpbitOrderbook = {
    market: "KRW-BTC",
    timestamp: T,
    orderbook_units: [
      { ask_price: 100_002_000, bid_price: 100_001_000, ask_size: 0.3, bid_size: 0.2 },
      { ask_price: 100_003_000, bid_price: 100_000_000, ask_size: 1.5, bid_size: 2 },
    ],
  };
  const minute = (i: number): UpbitCandle => {
    const d = new Date(T - i * 60_000);
    return {
      candle_date_time_utc: d.toISOString().slice(0, 19),
      candle_date_time_kst: new Date(d.getTime() + 9 * 3600_000).toISOString().slice(0, 19),
      opening_price: 100_000_000,
      high_price: 100_010_000,
      low_price: 99_990_000,
      trade_price: 100_005_000,
      candle_acc_trade_volume: 1.25,
    };
  };
  const fourHour = (i: number): UpbitCandle => {
    const d = new Date(Date.UTC(2026, 11, 1, 4) - i * 4 * 3600_000);
    return {
      candle_date_time_utc: d.toISOString().slice(0, 19),
      candle_date_time_kst: new Date(d.getTime() + 9 * 3600_000).toISOString().slice(0, 19),
      opening_price: 100_000_000 + i,
      high_price: 101_000_000,
      low_price: 99_000_000,
      trade_price: 100_500_000,
      candle_acc_trade_volume: 52.5,
    };
  };
  const client: UpbitClient = {
    async getDayCandles() {
      calls.push("days");
      return [];
    },
    async getMinuteCandles(market, count, to, unit = 1) {
      calls.push(`minutes${unit}:${market}:${count}:${to ?? ""}`);
      if (unit === 240) return to ? [] : [fourHour(0), fourHour(1)];
      return to ? [] : [minute(0), minute(1), minute(2)];
    },
    async getTradeTicks(market, count) {
      calls.push(`ticks:${market}:${count}`);
      return ticks;
    },
    async getOrderbook(markets) {
      calls.push(`book:${markets.join(",")}`);
      return [book];
    },
  };
  return { client, calls };
}

describe("crypto live market data", () => {
  let f: ReturnType<typeof fake>;

  beforeEach(() => {
    f = fake();
    holder.client = f.client;
    upbitThrottle.intervalMs = 0;
    resetCryptoMarketCache();
  });

  it("returns trades oldest-first as strings with id, side and UTC time", async () => {
    const res = await request(app).get("/api/crypto/krw-btc/trades").expect(200);
    expect(res.body.market).toBe("KRW-BTC");
    expect(res.body.trades).toEqual([
      { id: "17961069606410001", time: "2026-12-01T06:00:01.000Z", price: "100001000", volume: "0.5", side: "BUY" },
      { id: "17961069606410002", time: "2026-12-01T06:00:01.000Z", price: "100001000", volume: "0.00012345", side: "SELL" },
      { id: "17961069606410003", time: "2026-12-01T06:00:02.000Z", price: "100002000", volume: "0.0001", side: "BUY" },
    ]);
    expect(f.calls).toEqual(["ticks:KRW-BTC:50"]);
  });

  it("returns the order book best-first on both sides", async () => {
    const res = await request(app).get("/api/crypto/KRW-BTC/orderbook").expect(200);
    expect(res.body).toEqual({
      market: "KRW-BTC",
      time: "2026-12-01T06:00:00.000Z",
      bids: [
        { price: "100001000", size: "0.2" },
        { price: "100000000", size: "2" },
      ],
      asks: [
        { price: "100002000", size: "0.3" },
        { price: "100003000", size: "1.5" },
      ],
    });
  });

  it("caches trades and order book for a second (one Upbit call for many readers)", async () => {
    await Promise.all([
      request(app).get("/api/crypto/KRW-BTC/trades").expect(200),
      request(app).get("/api/crypto/KRW-BTC/trades").expect(200),
      request(app).get("/api/crypto/KRW-BTC/orderbook").expect(200),
      request(app).get("/api/crypto/KRW-BTC/orderbook").expect(200),
    ]);
    expect(f.calls.sort()).toEqual(["book:KRW-BTC", "ticks:KRW-BTC:50"]);
  });

  it("returns 1-minute candles oldest-first with a cursor", async () => {
    const res = await request(app).get("/api/crypto/KRW-ETH/candles").expect(200);
    expect(res.body.interval).toBe("1m");
    const times: string[] = res.body.candles.map((c: { time: string }) => c.time);
    expect(times).toEqual(["2026-12-01T14:58:00+09:00", "2026-12-01T14:59:00+09:00", "2026-12-01T15:00:00+09:00"]);
    expect(res.body.candles[0]).toMatchObject({ open: "100000000", close: "100005000", volume: "1.25" });
    expect(res.body.nextTo).toBe("2026-12-01T05:58:00Z");
    const older = await request(app).get("/api/crypto/KRW-ETH/candles").query({ to: res.body.nextTo }).expect(200);
    expect(older.body).toEqual({ market: "KRW-ETH", interval: "1m", candles: [], nextTo: null });
  });

  it("returns 4-hour candles with unit=240 and keeps 1-minute as the default", async () => {
    const res = await request(app).get("/api/crypto/KRW-BTC/candles").query({ unit: "240" }).expect(200);
    expect(res.body.interval).toBe("240m");
    expect(res.body.candles.map((c: { time: string }) => c.time)).toEqual([
      "2026-12-01T09:00:00+09:00",
      "2026-12-01T13:00:00+09:00",
    ]);
    expect(res.body.nextTo).toBe("2026-12-01T00:00:00Z");
    const one = await request(app).get("/api/crypto/KRW-BTC/candles").expect(200);
    expect(one.body.interval).toBe("1m");
    expect(f.calls).toEqual(["minutes240:KRW-BTC:200:", "minutes1:KRW-BTC:200:"]);
  });

  it("refuses unknown candle units without calling Upbit", async () => {
    for (const unit of ["5", "60", "abc"]) {
      const res = await request(app).get("/api/crypto/KRW-BTC/candles").query({ unit }).expect(400);
      expect(res.body.error.code).toBe("INVALID_PARAM");
    }
    expect(f.calls).toEqual([]);
  });

  it("refuses other markets without calling Upbit", async () => {
    for (const path of ["/api/crypto/KRW-DOGE/trades", "/api/crypto/BTC/orderbook", "/api/crypto/KRW-XRP/candles"]) {
      const res = await request(app).get(path).expect(400);
      expect(res.body.error.code).toBe("INVALID_SYMBOL");
    }
    expect(f.calls).toEqual([]);
  });
});
