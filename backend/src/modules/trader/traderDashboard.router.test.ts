import { describe, expect, it, vi } from "vitest";
import request from "supertest";

/**
 * 대시보드 API 인증 경계와 응답 계약.
 * DB 는 쓰지 않는다 — 서비스 모듈을 가짜로 바꾼다.
 */

const PASSWORD = "test-only password 123";

const accountReady = vi.hoisted(async () => {
  const { randomBytes, scryptSync } = await import("node:crypto");
  const salt = randomBytes(16);
  const key = scryptSync("test-only password 123", salt, 64, { N: 16384, r: 8, p: 1 });
  process.env.TRADER_ADMIN_USERNAME = "owner";
  process.env.TRADER_ADMIN_PASSWORD_HASH = ["scrypt", 16384, 8, 1, salt.toString("base64"), key.toString("base64")].join(":");
});

const calls = vi.hoisted(() => ({ list: [] as unknown[][] }));

vi.mock("./traderDashboard.service.js", async () => ({
  // 기간 검사는 진짜 함수로 (DB 는 부르지 않는다)
  parsePerformanceDays: (await vi.importActual<typeof import("./traderDashboard.service.js")>("./traderDashboard.service.js"))
    .parsePerformanceDays,
  clampLimit: (raw: unknown, fallback = 50) => {
    const n = Number(raw);
    return Number.isInteger(n) && n >= 1 ? Math.min(n, 200) : fallback;
  },
  getSummary: async (name: string) => {
    calls.list.push(["summary", name]);
    return { account: { name }, cash: "9124526.0000", positions: [], killswitch: { halted: false } };
  },
  listOrders: async (name: string, limit: number) => {
    calls.list.push(["orders", name, limit]);
    return [{ clientOrderId: "c1", qty: "13.000000" }];
  },
  listFills: async () => [],
  listDecisions: async (limit: number, opts: unknown) => {
    calls.list.push(["decisions", limit, opts]);
    return [];
  },
  getPerformance: async (days: unknown) => {
    calls.list.push(["performance", days]);
    return [];
  },
  getCosts: async (days: unknown) => {
    calls.list.push(["costs", days]);
    return { slippageBps: "10", rows: [] };
  },
}));

await accountReady;
const { createApp } = await import("../../app.js");

const ROUTES = ["/summary", "/orders", "/fills", "/decisions", "/performance", "/costs"];

async function loggedIn() {
  const agent = request.agent(createApp());
  const res = await agent.post("/api/trader/auth/login").send({ username: "owner", password: PASSWORD });
  expect(res.status).toBe(200);
  return agent;
}

describe("trader dashboard routes", () => {
  it.each(ROUTES)("GET /api/trader%s needs trader login", async (path) => {
    const res = await request(createApp()).get(`/api/trader${path}`);
    expect(res.status).toBe(401);
  });

  it("returns dashboard data after login with no-store / noindex headers", async () => {
    const agent = await loggedIn();
    const res = await agent.get("/api/trader/summary");
    expect(res.status).toBe(200);
    expect(res.body.cash).toBe("9124526.0000"); // 금액은 문자열 그대로
    expect(res.headers["cache-control"]).toBe("no-store");
    expect(res.headers["x-robots-tag"]).toBe("noindex, nofollow");
    for (const path of ROUTES) {
      expect((await agent.get(`/api/trader${path}`)).status).toBe(200);
    }
  });

  it("uses the configured account and clamps limits and filters", async () => {
    calls.list = [];
    const agent = await loggedIn();
    await agent.get("/api/trader/orders?limit=9999");
    await agent.get("/api/trader/decisions?limit=abc&strategy=intraday_score&signals=1");
    await agent.get("/api/trader/decisions?strategy=DROP%20TABLE");
    expect(calls.list).toEqual([
      ["orders", "paper-default", 200],
      ["decisions", 50, { strategy: "intraday_score", signalsOnly: true }],
      ["decisions", 50, { strategy: undefined, signalsOnly: false }],
    ]);
  });

  it("accepts only 5 / 20 / no days for signal performance", async () => {
    calls.list = [];
    const agent = await loggedIn();
    expect((await agent.get("/api/trader/performance")).status).toBe(200);
    expect((await agent.get("/api/trader/performance?days=5")).status).toBe(200);
    expect((await agent.get("/api/trader/performance?days=20")).status).toBe(200);
    for (const bad of ["7", "abc", "5.0", "-5"]) {
      const res = await agent.get(`/api/trader/performance?days=${bad}`);
      expect(res.status).toBe(400);
      expect(res.body.error.code).toBe("BAD_REQUEST");
    }
    expect(calls.list).toEqual([
      ["performance", "all"],
      ["performance", 5],
      ["performance", 20],
    ]);
  });

  it("accepts only 5 / 20 / no days for cost reality", async () => {
    calls.list = [];
    const agent = await loggedIn();
    const ok = await agent.get("/api/trader/costs?days=20");
    expect(ok.status).toBe(200);
    expect(ok.body.slippageBps).toBe("10");
    expect((await agent.get("/api/trader/costs?days=3")).status).toBe(400);
    expect(calls.list).toEqual([["costs", 20]]);
  });

  it("no longer serves the removed endpoints", async () => {
    const agent = await loggedIn();
    for (const path of ["/risk-events", "/ping"]) {
      expect((await agent.get(`/api/trader${path}`)).status).toBe(404);
    }
  });

  it("does not expose any write route", async () => {
    const agent = await loggedIn();
    for (const path of ["/orders", "/killswitch", "/summary"]) {
      expect((await agent.post(`/api/trader${path}`).send({})).status).toBe(404);
    }
  });
});
