import { beforeEach, describe, expect, it, vi } from "vitest";
import request from "supertest";

import type { UpbitClient, UpbitDayCandle } from "./upbit/upbitClient.js";

/** `/api/crypto/:market/history` — 코인 시험용 원화 일봉 (업비트 공개 시세) */
const holder = vi.hoisted(() => ({ client: null as unknown }));
vi.mock("./upbit/upbitClient.js", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./upbit/upbitClient.js")>()),
  getUpbitClient: () => holder.client,
}));
vi.mock("../stocksim/dart/dartClient.js", () => ({ getDartClient: () => null }));

const { createApp } = await import("../../app.js");
const { cryptoThrottle, resetCryptoHistoryCache } = await import("./cryptoHistory.service.js");
const { createUpbitClient } = await import("./upbit/upbitClient.js");

const app = createApp();

/** 2026-01-01 부터 n 일 (오래된 것부터), 업비트처럼 to 이전 최신순 count 개 */
function fakeUpbit(n: number) {
  const days = Array.from({ length: n }, (_, i) => new Date(Date.UTC(2026, 0, 1 + i)));
  const calls: { market: string; count: number; to?: string }[] = [];
  const candle = (d: Date, i: number): UpbitDayCandle => {
    const utc = d.toISOString().slice(0, 19);
    const kst = new Date(d.getTime() + 9 * 3600_000).toISOString().slice(0, 19);
    return {
      candle_date_time_utc: utc,
      candle_date_time_kst: kst,
      opening_price: 100_000_000 + i,
      high_price: 101_000_000 + i,
      low_price: 99_000_000 + i,
      trade_price: 100_500_000 + i,
      candle_acc_trade_volume: 123.456789,
    };
  };
  const client: UpbitClient = {
    async getDayCandles(market, count, to) {
      calls.push({ market, count, to });
      const all = days.map(candle).filter((c) => !to || Date.parse(`${c.candle_date_time_utc}Z`) < Date.parse(to));
      return all.reverse().slice(0, count);
    },
  };
  return { client, calls };
}

describe("crypto daily history", () => {
  let fake: ReturnType<typeof fakeUpbit>;

  beforeEach(() => {
    fake = fakeUpbit(450);
    holder.client = fake.client;
    cryptoThrottle.intervalMs = 0;
    resetCryptoHistoryCache();
  });

  it("returns pages oldest-first with KST times and string values, walking back with nextTo", async () => {
    const first = await request(app).get("/api/crypto/krw-btc/history").expect(200);
    expect(first.body.market).toBe("KRW-BTC");
    expect(first.body.candles).toHaveLength(200);
    const times: string[] = first.body.candles.map((c: { time: string }) => c.time);
    expect([...times].sort()).toEqual(times);
    expect(first.body.candles.at(-1)).toEqual({
      time: "2027-03-26T09:00:00+09:00",
      open: "100000449",
      high: "101000449",
      low: "99000449",
      close: "100500449",
      volume: "123.456789",
    });
    const second = await request(app).get("/api/crypto/KRW-BTC/history").query({ to: first.body.nextTo }).expect(200);
    expect(second.body.candles).toHaveLength(200);
    expect(second.body.candles.at(-1).time < times[0]).toBe(true);
    const third = await request(app).get("/api/crypto/KRW-BTC/history").query({ to: second.body.nextTo }).expect(200);
    expect(third.body.candles).toHaveLength(50);
    expect(third.body.candles[0].time).toBe("2026-01-01T09:00:00+09:00");
    const fourth = await request(app).get("/api/crypto/KRW-BTC/history").query({ to: third.body.nextTo }).expect(200);
    expect(fourth.body).toEqual({ market: "KRW-BTC", candles: [], nextTo: null });
  });

  it("caches only the latest page", async () => {
    await request(app).get("/api/crypto/KRW-ETH/history").expect(200);
    await request(app).get("/api/crypto/KRW-ETH/history").expect(200);
    await request(app).get("/api/crypto/KRW-ETH/history").query({ to: "2026-06-01T00:00:00Z" }).expect(200);
    await request(app).get("/api/crypto/KRW-ETH/history").query({ to: "2026-06-01T00:00:00Z" }).expect(200);
    expect(fake.calls).toHaveLength(3);
  });

  it("rejects other markets and bad cursors without calling Upbit", async () => {
    const res = await request(app).get("/api/crypto/KRW-DOGE/history").expect(400);
    expect(res.body.error.code).toBe("INVALID_SYMBOL");
    await request(app).get("/api/crypto/KRW-BTC/history").query({ to: "2026-06-01" }).expect(400);
    expect(fake.calls).toHaveLength(0);
  });
});

describe("upbit client", () => {
  it("reads 17-digit trade ids as exact strings (beyond the 2^53 precision of JS numbers)", async () => {
    const raw = '[{"market":"KRW-BTC","timestamp":1,"trade_price":1,"trade_volume":1,"ask_bid":"BID","sequential_id":17961069606410001},{"market":"KRW-BTC","timestamp":1,"trade_price":1,"trade_volume":1,"ask_bid":"BID","sequential_id":17961069606410002}]';
    const c = createUpbitClient({
      baseUrl: "https://upbit.test/v1",
      fetch: (async () => new Response(raw, { status: 200 })) as unknown as typeof fetch,
    });
    const ticks = await c.getTradeTicks("KRW-BTC", 2);
    expect(ticks.map((t) => t.sequential_id)).toEqual(["17961069606410001", "17961069606410002"]);
    expect(String(Number("17961069606410001"))).not.toBe("17961069606410001"); // 숫자로 읽었다면 끝자리가 바뀌었다
  });

  it("calls only the public day-candle endpoint and maps failures to 503", async () => {
    const urls: string[] = [];
    const ok = createUpbitClient({
      baseUrl: "https://upbit.test/v1/",
      fetch: (async (url: string) => {
        urls.push(url);
        return new Response("[]", { status: 200 });
      }) as unknown as typeof fetch,
    });
    await ok.getDayCandles("KRW-BTC", 200, "2026-06-01T00:00:00Z");
    expect(urls).toEqual(["https://upbit.test/v1/candles/days?market=KRW-BTC&count=200&to=2026-06-01T00%3A00%3A00Z"]);
    // 시세 조회만 있다 (주문·자산 API 없음)
    expect(Object.keys(ok).sort()).toEqual(["getDayCandles", "getMinuteCandles", "getOrderbook", "getTradeTicks"]);

    const limited = createUpbitClient({
      baseUrl: "https://upbit.test/v1",
      fetch: (async () => new Response("{}", { status: 429 })) as unknown as typeof fetch,
    });
    await expect(limited.getDayCandles("KRW-BTC", 1)).rejects.toMatchObject({ status: 503, code: "UPBIT_RATE_LIMITED" });
    const broken = createUpbitClient({
      baseUrl: "https://upbit.test/v1",
      fetch: (async () => new Response('{"error":1}', { status: 200 })) as unknown as typeof fetch,
    });
    await expect(broken.getDayCandles("KRW-BTC", 1)).rejects.toMatchObject({ code: "UPBIT_ERROR" });
  });
});
