import { beforeEach, describe, expect, it, vi } from "vitest";

/**
 * 그래프·지표 서비스 — SQL 은 로컬 MySQL 에서 확인했고, 여기서는 응답 형태·파라미터·읽기 전용을 본다.
 * DB 는 가짜 traderQuery 로 바꾼다.
 */

const db = vi.hoisted(() => ({
  queries: [] as { sql: string; params: unknown[] }[],
  answer: (_sql: string, _params: unknown[]): unknown[] => [],
}));

vi.mock("./traderDb.js", async () => {
  const real = await vi.importActual<typeof import("./traderDb.js")>("./traderDb.js");
  return {
    ...real,
    traderQuery: async (sql: string, params: unknown[] = []) => {
      db.queries.push({ sql, params });
      return db.answer(sql, params);
    },
  };
});

const svc = await import("./traderCharts.service.js");

beforeEach(() => {
  db.queries = [];
  db.answer = () => [];
});

const D0 = "2026-11-27 00:00:00"; // 거래일 2026-11-27 시작 = KST 09:00 = UTC 00:00

describe("trader charts", () => {
  it("validates symbol and interval", () => {
    expect(svc.isSymbol("KRW-BTC")).toBe(true);
    expect(svc.isSymbol("KRW-ETH")).toBe(true);
    expect(svc.isSymbol("005930")).toBe(false); // 주식 코드는 받지 않는다
    expect(svc.isSymbol("krw-btc")).toBe(false);
    expect(svc.isSymbol("KRW-'; DROP")).toBe(false);
    expect(svc.isSymbol("KRW-" + "A".repeat(11))).toBe(false);
    expect(svc.isSymbol(["KRW-BTC"])).toBe(false);
    expect(svc.parseInterval(undefined)).toBe(60);
    expect(svc.parseInterval("300")).toBe(300);
    expect(svc.parseInterval("120")).toBeNull();
    expect(svc.parseInterval("abc")).toBeNull();
  });

  it("builds a chart for the last trading day with markers, levels and latest indicators", async () => {
    db.answer = (sql) => {
      if (sql.includes("FROM engine_state")) return [{ value: JSON.stringify({ info: { symbols: ["KRW-BTC"] } }) }];
      if (sql.includes("SELECT DISTINCT symbol FROM bars")) return [{ symbol: "KRW-ETH" }, { symbol: "KRW-BTC" }, { symbol: "005930" }];
      if (sql.includes("ORDER BY id DESC LIMIT 1") && sql.includes("i_close"))
        return [{ bar_ts: "2026-11-27 02:27:00.000000", i_close: "69000", i_vwap: "68944.6759", i_sma20: null, i_rsi14: "16.9", i_macd_hist: "-438", i_atr14: "520", i_volume_ratio: "2.5" }];
      if (sql.includes("AS d0")) return [{ d0: D0, kst: "2026-11-27" }];
      if (sql.includes("SELECT start_ts, open"))
        return [{ start_ts: "2026-11-27 00:00:00.000000", open: "70000.0000", high: "70300.0000", low: "69800.0000", close: "70100.0000", volume: "2986.000000" }];
      if (sql.includes("ROW_NUMBER()")) return [{ t: "2026-11-27 00:00:00", vwap: "70050.1", sma20: null }];
      if (sql.includes("SELECT id FROM accounts")) return [{ id: 1 }];
      if (sql.includes("FROM fills f"))
        return [{ t: "2026-11-27 00:00:00", ts: "2026-11-27 00:00:30.000000", side: "BUY", qty: "0.00120000", price: "70100.0000", strategy_id: "c2_momentum" }];
      if (sql.includes("action IN ('BUY','SELL','EXIT')"))
        return [{ t: "2026-11-27 00:00:00", ts: "2026-11-27 00:01:00.000000", strategy_id: "c1_trend", action: "BUY", shadow: 1, risk_result: "SHADOW" }];
      if (sql.includes("FROM positions p"))
        return [{ qty: "0.00120000", avg_price: "70100.0000", stop_loss: null, take_profit: null }];
      return [];
    };
    const c = await svc.getChart("paper-default", "KRW-BTC", 300);
    expect(c).toMatchObject({
      symbol: "KRW-BTC",
      interval: 300,
      tradeDate: "2026-11-27",
      symbols: ["KRW-BTC", "KRW-ETH"], // 주식 시절 봉(005930)은 목록에 넣지 않는다
      bars: [{ t: "2026-11-27T00:00:00.000Z", o: "70000.0000", h: "70300.0000", l: "69800.0000", c: "70100.0000", v: "2986.000000" }],
      lines: [{ t: "2026-11-27T00:00:00.000Z", vwap: "70050.1", sma20: null }],
      fills: [{ t: "2026-11-27T00:00:00.000Z", side: "BUY", qty: "0.00120000", price: "70100.0000", strategyId: "c2_momentum" }],
      signals: [{ strategyId: "c1_trend", action: "BUY", shadow: true, riskResult: "SHADOW" }],
      position: { qty: "0.00120000", avgPrice: "70100.0000", stopLoss: null, takeProfit: null },
      indicators: { close: "69000", vwap: "68944.6759", sma20: null, volumeRatio: "2.5" },
    });
    // 봉 구간·날짜 경계는 파라미터로 넘긴다 (문자열 조립 없음)
    const bars = db.queries.find((q) => q.sql.includes("SELECT start_ts, open"));
    expect(bars?.params).toEqual(["KRW-BTC", 300, D0, D0]);
    // 거래일 경계는 UTC 날짜 (KST 09:00) — 자정(KST) 경계를 쓰지 않는다
    const day = db.queries.find((x) => x.sql.includes("AS d0"));
    expect(day?.sql).toContain("CAST(DATE(MAX(start_ts)) AS DATETIME)");
    expect(day?.sql).not.toContain("+09:00");
    const fills = db.queries.find((q) => q.sql.includes("FROM fills f"));
    expect(fills?.params).toEqual([300, 300, 1, "KRW-BTC", D0, D0]);
  });

  it("returns an empty chart when there are no bars yet", async () => {
    db.answer = (sql) => (sql.includes("SELECT DISTINCT symbol FROM bars") ? [{ symbol: "KRW-BTC" }] : []);
    const c = await svc.getChart("paper-default", "KRW-BTC", 60);
    expect(c).toMatchObject({ tradeDate: null, symbols: ["KRW-BTC"], bars: [], lines: [], fills: [], signals: [], position: null, indicators: null });
  });

  it("next weekly decision is the coming Monday 09:00 KST (00:00 UTC)", () => {
    expect(svc.nextWeeklyDecision(new Date("2026-11-30T00:00:00Z"))).toBe("2026-12-07T00:00:00.000Z"); // 월 09:00 KST 정각 → 다음 주
    expect(svc.nextWeeklyDecision(new Date("2026-11-29T23:59:59Z"))).toBe("2026-11-30T00:00:00.000Z"); // 월 08:59 KST
    expect(svc.nextWeeklyDecision(new Date("2026-12-02T10:00:00Z"))).toBe("2026-12-07T00:00:00.000Z"); // 수요일
  });

  it("lists the weekly decisions per strategy and market", async () => {
    db.answer = (sql) =>
      sql.includes("PARTITION BY strategy_id")
        ? [
            {
              id: 7, ts: "2026-11-30 00:01:01.000000", strategy_id: "c2_momentum", symbol: "KRW-BTC", action: "BUY",
              reason: "28일 수익률 +10.00% → 보유; 목표 1 · 지금 0 → 매수", risk_result: "APPROVED", risk_reason: null, shadow: 0,
              target_weight: "1", current_weight: "0.0000", return_28d: "0.100000", late: "false", delay_minutes: "1",
              week: "2026-11-30", decision_day: "2026-11-29",
            },
            {
              id: 8, ts: "2026-11-30 00:01:01.000000", strategy_id: "c1_trend", symbol: "KRW-BTC", action: "HOLD",
              reason: "종가 > 200일선 → 목표 1", risk_result: "SHADOW", risk_reason: "그림자 전략 — 목표 비중만 기록", shadow: 1,
              target_weight: "1", current_weight: null, return_28d: null, late: "true", delay_minutes: "75",
              week: "2026-11-30", decision_day: "2026-11-29",
            },
          ]
        : [];
    const w = await svc.getWeekly(new Date("2026-12-01T03:00:00Z"));
    expect(w.nextDecisionAt).toBe("2026-12-07T00:00:00.000Z");
    expect(w.rows[0]).toEqual({
      id: 7, ts: "2026-11-30T00:01:01.000Z", strategyId: "c2_momentum", symbol: "KRW-BTC", shadow: false, action: "BUY",
      reason: "28일 수익률 +10.00% → 보유; 목표 1 · 지금 0 → 매수", riskResult: "APPROVED", riskReason: null,
      targetWeight: "1", currentWeight: "0.0000", return28d: "0.100000", late: false, delayMinutes: 1,
      week: "2026-11-30", decisionDay: "2026-11-29",
    });
    expect(w.rows[1]).toMatchObject({ strategyId: "c1_trend", shadow: true, late: true, delayMinutes: 75, currentWeight: null });
    const q = db.queries.find((x) => x.sql.includes("PARTITION BY strategy_id"));
    expect(q?.params).toEqual(["c2_momentum", "c1_trend", "c3_vol", 12]);
    expect(w.swing).toEqual({ strategyId: "t2_ema4h", nextDecisionAt: "2026-12-01T04:00:00.000Z", rows: [] });
  });

  it("lists the T2 4-hour shadow decisions per market", async () => {
    db.answer = (sql) =>
      sql.includes("PARTITION BY symbol")
        ? [
            {
              id: 31, ts: "2026-12-02 00:01:05.000000", symbol: "KRW-BTC", action: "HOLD", reason: "4시간 EMA20 > EMA60 → 보유",
              bar_ts: "2026-12-01 20:00:00.000000", target_weight: "1", ema20: "131000000.5", ema60: "129500000.25",
              close_price: "132000000", delay_minutes: "1",
            },
          ]
        : [];
    const w = await svc.getWeekly(new Date("2026-12-02T00:30:00Z"));
    expect(w.swing.nextDecisionAt).toBe("2026-12-02T04:00:00.000Z");
    expect(w.swing.rows).toEqual([
      {
        id: 31, ts: "2026-12-02T00:01:05.000Z", symbol: "KRW-BTC", action: "HOLD", reason: "4시간 EMA20 > EMA60 → 보유",
        targetWeight: "1", ema20: "131000000.5", ema60: "129500000.25", close: "132000000", barTs: "2026-12-01T20:00:00.000Z",
        delayMinutes: 1,
      },
    ]);
    const q = db.queries.find((x) => x.sql.includes("PARTITION BY symbol"));
    expect(q?.params).toEqual(["t2_ema4h", 12]);
  });

  it("next 4-hour decision is the next UTC 4-hour boundary", () => {
    expect(svc.nextSwingDecision(new Date("2026-12-02T00:00:00Z"))).toBe("2026-12-02T04:00:00.000Z");
    expect(svc.nextSwingDecision(new Date("2026-12-02T03:59:59Z"))).toBe("2026-12-02T04:00:00.000Z");
    expect(svc.nextSwingDecision(new Date("2026-12-02T22:10:00Z"))).toBe("2026-12-03T00:00:00.000Z");
  });

  it("summarises today's costs, round trips and rejection reasons", async () => {
    db.answer = (sql) => {
      if (sql.includes("SELECT id FROM accounts")) return [{ id: 1 }];
      if (sql.includes("COUNT(*) AS n, COALESCE(SUM(f.side = 'BUY')"))
        return [{ n: 4, buys: "2", sells: "2", commission: "120.0000", tax: "2800.0000", slippage: "500.0000", costs: "2920.0000" }];
      if (sql.includes("avg_rr")) return [{ avg_rr: "1.2000" }];
      if (sql.includes("WITH f AS"))
        return [
          { scope: "all", n: 10, wins: "5", win_rate: "0.500000", net: "4378.0000", avg_net: "437.8000" },
          { scope: "today", n: 2, wins: "1", win_rate: "0.500000", net: "-100.0000", avg_net: "-50.0000" },
        ];
      if (sql.includes("AS realized")) return [{ realized: "24420.0000", unrealized: "-3300.0000" }];
      if (sql.includes("SUBSTRING_INDEX"))
        return [
          { code: "RISK_REWARD", n: 7, sample: "RISK_REWARD: 손익비 0.9 < 1.5" },
          { code: "SPREAD", n: 1, sample: "SPREAD: 스프레드 40bp" },
        ];
      return [];
    };
    const s = await svc.getStats("paper-default");
    expect(s.today).toEqual({
      fills: 4,
      buys: 2,
      sells: 2,
      commission: "120.0000",
      tax: "2800.0000",
      slippage: "500.0000",
      costs: "2920.0000",
      avgPlannedRiskReward: "1.2000",
    });
    expect(s.trips.all).toEqual({ count: 10, wins: 5, winRate: "0.500000", netPnl: "4378.0000", avgPnl: "437.8000" });
    expect(s.trips.today.netPnl).toBe("-100.0000");
    expect(s.realizedPnl).toBe("24420.0000");
    expect(s.unrealizedPnl).toBe("-3300.0000");
    expect(s.rejections).toEqual([
      { code: "RISK_REWARD", count: 7, sample: "RISK_REWARD: 손익비 0.9 < 1.5" },
      { code: "SPREAD", count: 1, sample: "SPREAD: 스프레드 40bp" },
    ]);
  });

  it("works without an account (no fills, zero costs)", async () => {
    const s = await svc.getStats("paper-default");
    expect(s.today.fills).toBe(0);
    expect(s.today.costs).toBe("0");
    expect(s.trips.today).toEqual({ count: 0, wins: 0, winRate: null, netPnl: null, avgPnl: null });
    expect(s.rejections).toEqual([]);
  });

  it("only reads", async () => {
    db.answer = (sql) => {
      if (sql.includes("SELECT id FROM accounts")) return [{ id: 1 }];
      if (sql.includes("AS d0")) return [{ d0: D0, kst: "2026-11-27" }];
      return [];
    };
    await svc.getChart("paper-default", "KRW-BTC", 60);
    await svc.getWeekly();
    await svc.getStats("paper-default");
    expect(db.queries.length).toBeGreaterThan(5);
    for (const q of db.queries) {
      expect(q.sql.trimStart().toUpperCase()).toMatch(/^(SELECT|WITH)\b/);
      expect(q.sql).not.toMatch(/\b(INSERT|UPDATE|DELETE|REPLACE|ALTER|DROP|CREATE)\b/i);
    }
  });
});
