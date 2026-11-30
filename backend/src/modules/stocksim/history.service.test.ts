import { beforeEach, describe, expect, it, vi } from "vitest";
import request from "supertest";

import { createFakeTossClient, type FakeTossClient } from "../../testing/fakeTossClient.js";

/** `/api/stocksim/history/:symbol`, `/api/stocksim/market/:symbol/history` — 학습 데이터 수집용 1분봉·일봉 과거 기록 */
const holder = vi.hoisted(() => ({ client: null as unknown }));
vi.mock("./toss/tossClient.js", () => ({ getTossClient: () => holder.client }));
vi.mock("./dart/dartClient.js", () => ({ getDartClient: () => null }));

const { createApp } = await import("../../app.js");
const { historyThrottle, resetHistoryCache } = await import("./history.service.js");
const { marketThrottle, resetMarketCache } = await import("./market.service.js");

const app = createApp();

describe("1-minute history pages", () => {
  let toss: FakeTossClient;

  beforeEach(() => {
    toss = createFakeTossClient();
    toss.minuteCount = 450;
    holder.client = toss;
    historyThrottle.intervalMs = 0;
    marketThrottle.intervalMs = 0;
    resetHistoryCache();
    resetMarketCache();
  });

  it("returns one page oldest-first with string values and walks back with nextBefore", async () => {
    const first = await request(app).get("/api/stocksim/history/005930").expect(200);
    expect(first.body.symbol).toBe("005930");
    expect(first.body.interval).toBe("1m");
    expect(first.body.candles).toHaveLength(200);
    const times: string[] = first.body.candles.map((c: { time: string }) => c.time);
    expect([...times].sort()).toEqual(times); // 오래된 것부터
    expect(times.at(-1)).toBe("2026-10-30T06:30:00.000Z");
    // 값은 문자열 (엔진이 Decimal 로 받는다)
    expect(first.body.candles[0]).toEqual({
      time: times[0],
      open: expect.any(String),
      high: expect.any(String),
      low: expect.any(String),
      close: expect.any(String),
      volume: "1000",
    });

    const second = await request(app).get("/api/stocksim/history/005930").query({ before: first.body.nextBefore }).expect(200);
    expect(second.body.candles).toHaveLength(200);
    expect(second.body.candles.at(-1).time < times[0]).toBe(true);

    const third = await request(app).get("/api/stocksim/history/005930").query({ before: second.body.nextBefore }).expect(200);
    expect(third.body.candles).toHaveLength(50);
    expect(third.body.nextBefore).toBeNull(); // 더 과거가 없다

    const calls = toss.calls.filter((c) => c.method === "getCandles");
    expect(calls.map((c) => c.args.slice(1, 3))).toEqual([["1m", 200], ["1m", 200], ["1m", 200]]);
  });

  it("caches past pages — the same before does not call Toss again", async () => {
    const first = await request(app).get("/api/stocksim/history/005930").expect(200);
    for (let i = 0; i < 3; i++) {
      await request(app).get("/api/stocksim/history/005930").query({ before: first.body.nextBefore }).expect(200);
    }
    expect(toss.calls.filter((c) => c.method === "getCandles")).toHaveLength(2);
  });

  it("rejects a bad before or symbol without calling Toss", async () => {
    for (const before of ["2026-10-30", "2026-10-30T09:00:00", "yesterday"]) {
      const res = await request(app).get("/api/stocksim/history/005930").query({ before }).expect(400);
      expect(res.body.error.code).toBe("INVALID_PARAM");
    }
    const bad = await request(app).get("/api/stocksim/history/" + encodeURIComponent("../x")).expect(400);
    expect(bad.body.error.code).toBe("INVALID_SYMBOL");
    expect(toss.calls.filter((c) => c.method === "getCandles")).toHaveLength(0);
  });

  it("accepts an offset with a plus sign (KST)", async () => {
    await request(app).get("/api/stocksim/history/005930").query({ before: "2026-10-30T15:00:00+09:00" }).expect(200);
    const [call] = toss.calls.filter((c) => c.method === "getCandles");
    expect(call.args[3]).toBe("2026-10-30T15:00:00+09:00");
  });

  it("returns index minutes for KOSPI·KOSDAQ only, with decimal strings", async () => {
    const res = await request(app).get("/api/stocksim/market/kosdaq/history").expect(200);
    expect(res.body.symbol).toBe("KOSDAQ");
    expect(res.body.candles).toHaveLength(200);
    expect(res.body.candles.at(-1).close).toMatch(/^\d+(\.\d+)?$/);
    expect(res.body.candles.some((c: { close: string }) => c.close.includes("."))).toBe(true);
    await request(app).get("/api/stocksim/market/KR_BOND_10Y/history").expect(400);
    await request(app).get("/api/stocksim/market/VIX/history").expect(400);
  });

  it("returns daily pages with interval=1d for stocks and indexes, cached apart from minutes", async () => {
    toss.dailyCount = 250;
    const day = await request(app).get("/api/stocksim/history/005930").query({ interval: "1d" }).expect(200);
    expect(day.body.interval).toBe("1d");
    expect(day.body.candles).toHaveLength(200);
    expect(day.body.nextBefore).not.toBeNull();
    const older = await request(app)
      .get("/api/stocksim/history/005930")
      .query({ interval: "1d", before: day.body.nextBefore })
      .expect(200);
    expect(older.body.candles).toHaveLength(50);
    expect(older.body.candles.at(-1).time < day.body.candles[0].time).toBe(true);

    // 같은 종목 1분봉은 일봉 캐시를 쓰지 않는다
    const minute = await request(app).get("/api/stocksim/history/005930").expect(200);
    expect(minute.body.interval).toBe("1m");
    expect(toss.calls.filter((c) => c.method === "getCandles").map((c) => c.args[1])).toEqual(["1d", "1d", "1m"]);

    const index = await request(app).get("/api/stocksim/market/KOSPI/history").query({ interval: "1d" }).expect(200);
    expect(index.body.interval).toBe("1d");
    const [call] = toss.calls.filter((c) => c.method === "getIndicatorCandles");
    expect(call.args.slice(0, 3)).toEqual(["KOSPI", "1d", 200]);
  });

  it("rejects any other interval without calling Toss", async () => {
    for (const interval of ["1w", "5m", "1D"]) {
      const res = await request(app).get("/api/stocksim/history/005930").query({ interval }).expect(400);
      expect(res.body.error.code).toBe("INVALID_PARAM");
      await request(app).get("/api/stocksim/market/KOSPI/history").query({ interval }).expect(400);
    }
    expect(toss.calls.filter((c) => c.method === "getCandles" || c.method === "getIndicatorCandles")).toHaveLength(0);
  });
});
