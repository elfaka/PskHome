import { beforeEach, describe, expect, it, vi } from "vitest";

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

const svc = await import("./traderStatus.service.js");

beforeEach(() => {
  db.queries = [];
  db.answer = () => [];
});

// 2026-11-27 (금) 10:00 KST = 01:00 UTC
const NOW = new Date("2026-11-27T01:00:00Z");

function stateRows(values: Record<string, unknown>) {
  return Object.entries(values).map(([key, value]) => ({
    key,
    value: JSON.stringify(value),
    updated_at: "2026-11-27 00:59:00.000000",
    updated_by: "web:owner",
  }));
}

describe("trader status", () => {
  it("trade date changes at 09:00 KST (UTC midnight), not at KST midnight", () => {
    expect(svc.tradeDate(new Date("2026-11-27T23:59:59Z"))).toBe("2026-11-27"); // 11-28 08:59:59 KST
    expect(svc.tradeDate(new Date("2026-11-28T00:00:00Z"))).toBe("2026-11-28"); // 11-28 09:00 KST
    expect(svc.tradeDate(new Date("2026-11-27T15:30:00Z"))).toBe("2026-11-27"); // 11-28 00:30 KST — 아직 전날 거래일
  });

  it("warns about missing quotes at any hour (24h market) while the engine runs", async () => {
    const at = (iso: string, lastQuote: string) => {
      db.answer = (sql) =>
        sql.includes("FROM engine_state")
          ? stateRows({
              heartbeat: { at: new Date(new Date(iso).getTime() - 2_000).toISOString(), db_ok: true, last_quote_at: { "KRW-BTC": lastQuote } },
              killswitch: { halted: false },
            })
          : [];
      return svc.getStatus(new Date(iso));
    };
    // 토요일 새벽 3시 KST — 주식이면 장 외지만 코인은 24시간
    const night = await at("2026-11-27T18:00:00Z", "2026-11-27T17:58:00Z");
    expect(night.alerts.map((a) => a.code)).toContain("QUOTE_STALE");
    expect(night.alerts.find((a) => a.code === "QUOTE_STALE")?.message).toContain("업비트");
    const fresh = await at("2026-11-27T18:00:00Z", "2026-11-27T17:59:50Z");
    expect(fresh.alerts.map((a) => a.code)).not.toContain("QUOTE_STALE");
  });

  it("reports a running engine and pending settings", async () => {
    db.answer = (sql) => {
      if (sql.includes("FROM engine_state"))
        return stateRows({
          heartbeat: { at: "2026-11-27T09:59:58+09:00", mode: "paper", feed: "upbit", db_ok: true, data_issues: {}, last_quote_at: { "KRW-BTC": "2026-11-27T09:59:57+09:00" } },
          killswitch: { halted: false },
          strategy_switches: { version: 2, values: { c2_momentum: false } },
          settings: {
            version: 3,
            values: { slippage_bps: "7" },
            by: "web:owner",
            at: "2026-11-27T00:59:00+00:00",
            previous: { version: 2, values: { slippage_bps: "5" } },
          },
          settings_effective: { effective: { slippage_bps: "5" }, applied_version: 2, rejected: null, env_ignored: ["slippage_bps"], info: { mode: "paper", symbols: ["KRW-BTC", "KRW-ETH"] } },
        });
      if (sql.includes("MAX(ts) AS t FROM quotes")) return [{ t: "2026-11-27 00:59:57.000000" }];
      return [];
    };
    const s = await svc.getStatus(NOW);
    expect(s.engine).toMatchObject({ state: "running", mode: "paper", feed: "upbit", dbOk: true, heartbeatAt: "2026-11-27T00:59:58.000Z" });
    expect(s.switches).toEqual({ c2_momentum: false });
    expect(s.settings).toMatchObject({
      ready: true,
      values: { slippage_bps: "7" },
      effective: { slippage_bps: "5" },
      savedVersion: 3,
      savedBy: "web:owner",
      appliedVersion: 2,
      pending: { version: 3, at: "2026-11-27T00:59:00.000Z" },
      previousVersion: 2,
      envIgnored: ["slippage_bps"],
    });
    expect(s.lastQuoteBySymbol).toEqual({ "KRW-BTC": "2026-11-27T00:59:57.000Z" });
    expect(s.alerts).toEqual([]);
    expect(s.tradeDate).toBe("2026-11-27");
    expect(s.symbols).toEqual(["KRW-BTC", "KRW-ETH"]);
  });

  it("raises alerts for halt, stale engine, stale quotes and rejected settings", async () => {
    db.answer = (sql) => {
      if (sql.includes("FROM engine_state"))
        return stateRows({
          heartbeat: { at: "2026-11-27T00:58:00Z", db_ok: false, data_issues: { "KRW-ETH": "봉 누락 3개" } },
          killswitch: { halted: true, reason: "manual" },
          settings_effective: { effective: {}, applied_version: 1, rejected: { version: 2, reason: "범위 밖" } },
        });
      return [];
    };
    const s = await svc.getStatus(NOW);
    expect(s.engine.state).toBe("stale");
    expect(s.killswitch).toMatchObject({ halted: true, reason: "manual", updatedBy: "web:owner" });
    expect(s.alerts.map((a) => a.code)).toEqual(["HALTED", "ENGINE_STALE", "ENGINE_DB", "DATA_ISSUE", "SETTINGS_REJECTED"]);
  });

  it("says unknown when the engine never sent a heartbeat", async () => {
    const s = await svc.getStatus(NOW);
    expect(s.engine.state).toBe("unknown");
    expect(s.settings).toBeNull();
    expect(s.alerts.map((a) => a.code)).toEqual(["ENGINE_UNKNOWN"]);
  });

  it("computes MDD in SQL with the current equity as the last point", async () => {
    db.answer = (sql) => {
      if (sql.includes("FROM daily_equity"))
        return [
          { trade_date: "2026-11-27", start_equity: "10100000.0000" },
          { trade_date: "2026-11-26", start_equity: "10000000.0000" },
        ];
      if (sql.includes("MIN((e - peak) / peak)")) return [{ mdd: "-0.019802" }];
      if (sql.includes("AS dd FROM"))
        return [
          { i: 0, dd: "0.000000" },
          { i: 1, dd: "0.000000" },
          { i: 2, dd: "-0.019802" },
        ];
      return [];
    };
    const e = await svc.getEquity("paper-default", "9900000.0000");
    expect(e.points).toEqual([
      { date: "2026-11-26", equity: "10000000.0000", drawdown: "0.000000" },
      { date: "2026-11-27", equity: "10100000.0000", drawdown: "0.000000" },
    ]);
    expect(e.current).toEqual({ equity: "9900000.0000", drawdown: "-0.019802" });
    expect(e.mdd).toBe("-0.019802");
    const q = db.queries.find((x) => x.sql.includes("MIN((e - peak)"));
    expect(q?.params).toEqual(["10000000.0000", "10100000.0000", "9900000.0000"]);
  });

  it("merges fills, failed orders and events newest first with levels", async () => {
    db.answer = (sql) => {
      if (sql.includes("FROM fills f"))
        return [{ id: 1, ts: "2026-11-27 00:10:00.000000", symbol: "KRW-BTC", side: "BUY", qty: "0.00120000", price: "130200000.0000", strategy_id: "c2_momentum" }];
      if (sql.includes("FROM orders o"))
        return [{ id: 9, updated_at: "2026-11-27 00:20:00.000000", symbol: "KRW-BTC", side: "BUY", qty: "0.0451", status: "REJECTED", reject_reason: "cash" }];
      if (sql.includes("FROM risk_events"))
        return [
          { id: 5, ts: "2026-11-27 00:30:00.000000", kind: "HALT", symbol: null, detail: '{"reason":"manual","by":"web:owner"}' },
          { id: 4, ts: "2026-11-27 00:05:00.000000", kind: "SETTINGS_APPLIED", symbol: null, detail: '{"diff":{"slippage_bps":["5","7"]}}' },
        ];
      return [];
    };
    const a = await svc.listActivity("paper-default", 10);
    expect(a.map((x) => [x.source, x.level])).toEqual([
      ["event", "error"],
      ["order", "warn"],
      ["fill", "info"],
      ["event", "info"],
    ]);
    expect(a[0]).toMatchObject({ category: "control", title: "긴급 정지", detail: "사유: manual", by: "web:owner" });
    expect(a[1]).toMatchObject({ category: "order", title: "주문 거부 (매수)", detail: "수량 0.0451 · cash" });
    expect(a[2]).toMatchObject({
      category: "trade",
      title: "매수 체결",
      detail: "0.0012 × 130,200,000원",
      strategyId: "c2_momentum",
      message: "매수 체결 · 0.0012 × 130,200,000원",
    });
    expect(a[3]).toMatchObject({
      category: "settings",
      title: "엔진이 설정 적용",
      diff: [{ key: "slippage_bps", before: "5", after: "7" }],
    });
  });

  it("describes risk events in Korean and groups repeated rejections", async () => {
    db.answer = (sql) =>
      sql.includes("FROM risk_events")
        ? [
            { id: 8, ts: "2026-11-27 00:32:00.000000", kind: "ORDER_REJECTED", symbol: "KRW-BTC", detail: JSON.stringify({ code: "LOW_RISK_REWARD", reason: "비용 차감 손익비 0.92 < 1.5" }) },
            { id: 7, ts: "2026-11-27 00:31:00.000000", kind: "ORDER_REJECTED", symbol: "KRW-BTC", detail: JSON.stringify({ code: "LOW_RISK_REWARD", reason: "비용 차감 손익비 0.95 < 1.5" }) },
            { id: 6, ts: "2026-11-27 00:20:00.000000", kind: "SETTINGS_CHANGE", symbol: null, detail: JSON.stringify({ version: 3, by: "web:owner", before: { slippage_bps: "5" }, after: { slippage_bps: "7" } }) },
            { id: 5, ts: "2026-11-27 00:10:00.000000", kind: "RECOVERED", symbol: null, detail: JSON.stringify({ cash: "9124526.0000", positions: { "KRW-BTC": "0.0012" }, open_orders: [] }) },
            { id: 4, ts: "2026-11-27 00:05:00.000000", kind: "STRATEGY_OFF", symbol: null, detail: JSON.stringify({ strategy: "c2_momentum", by: "web:owner" }) },
          ]
        : [];
    const a = await svc.listActivity("paper-default", 10);
    expect(a[0]).toMatchObject({ category: "risk", title: "위험 관리가 주문을 막음", code: "LOW_RISK_REWARD", detail: "비용 차감 손익비 0.92 < 1.5", level: "warn" });
    expect(a[0].groupKey).toBe(a[1].groupKey);
    expect(a[2]).toMatchObject({ title: "설정 저장 (v3)", by: "web:owner", diff: [{ key: "slippage_bps", before: "5", after: "7" }] });
    expect(a[3]).toMatchObject({ title: "엔진 시작 · 상태 복구", detail: "현금 9,124,526원 · 보유 1종목 · 미체결 0건", level: "info" });
    expect(a[4]).toMatchObject({ category: "control", title: "전략 끔", strategyId: "c2_momentum" });
    expect(a[2].groupKey).not.toBe(a[3].groupKey);
    expect(svc.groupNum("1234567.5000")).toBe("1,234,567.5");
  });

  it("trims trailing zeros for display", () => {
    expect(svc.plain("13.000000")).toBe("13");
    expect(svc.plain("74062.5000")).toBe("74062.5");
    expect(svc.plain("100")).toBe("100");
    expect(svc.plain("1000.0000")).toBe("1000");
  });

  it("only reads", async () => {
    await svc.getStatus(NOW);
    await svc.getStrategies();
    await svc.listActivity("paper-default", 10);
    for (const q of db.queries) expect(q.sql.trimStart().toUpperCase().startsWith("SELECT")).toBe(true);
  });
});

describe("coin engine events", () => {
  it("falls back to the markets that sent quotes when the engine has not saved its info yet", async () => {
    db.answer = (sql) =>
      sql.includes("FROM engine_state")
        ? stateRows({ heartbeat: { at: "2026-11-27T00:59:58Z", db_ok: true, last_quote_at: { "KRW-ETH": "2026-11-27T00:59:50Z", "KRW-BTC": "2026-11-27T00:59:55Z" } } })
        : [];
    const s = await svc.getStatus(NOW);
    expect(s.symbols).toEqual(["KRW-BTC", "KRW-ETH"]);
    expect(s).not.toHaveProperty("universe");
    expect(s).not.toHaveProperty("marketPhase");
  });

  it("explains a weekly daily-candle gap and a 1-minute bar gap differently", async () => {
    db.answer = (sql) =>
      sql.includes("FROM risk_events")
        ? [
            {
              id: 6,
              ts: "2026-11-30 00:01:00.000000",
              kind: "DATA_GAP",
              symbol: "KRW-BTC",
              detail: JSON.stringify({ daily: "판단일 일봉(2026-11-29)이 없다", week: "2026-11-30" }),
            },
            { id: 5, ts: "2026-11-30 00:00:30.000000", kind: "DATA_GAP", symbol: "KRW-ETH", detail: JSON.stringify({ missing: 3, bar: "2026-11-30T00:00:00Z" }) },
          ]
        : [];
    const items = await svc.listActivity("paper-default", 10);
    expect(items[0]).toMatchObject({ category: "data", level: "warn", title: "주간 판단 보류 — 일봉 문제 (2026-11-30 주)" });
    expect(items[0].detail).toContain("판단일 일봉(2026-11-29)이 없다");
    expect(items[1]).toMatchObject({ category: "data", title: "봉 누락 3개" });
  });

  it("counts today from 09:00 KST (UTC midnight)", async () => {
    await svc.getStrategies();
    const q = db.queries.find((x) => x.sql.includes("FROM strategy_decisions WHERE ts >="));
    expect(q?.sql).toContain("CAST(UTC_DATE() AS DATETIME)");
    expect(q?.sql).not.toContain("+09:00");
  });
});

describe("weekly decisions in the activity log", () => {
  it("shows each C2 weekly decision with the trade outcome and the shadow targets", async () => {
    db.answer = (sql) =>
      sql.includes("FROM strategy_decisions WHERE strategy_id IN")
        ? [
            // 최신부터 (C2·C1·C3 × BTC, C2 × ETH)
            { id: 6, ts: "2026-12-01 08:50:01.000000", strategy_id: "c3_vol", symbol: "KRW-BTC", action: "HOLD", reason: "", risk_result: "SHADOW", risk_reason: null, late: "true", week: "2026-11-30", target_pct: "97", ret_pct: null },
            { id: 5, ts: "2026-12-01 08:50:01.000000", strategy_id: "c1_trend", symbol: "KRW-BTC", action: "HOLD", reason: "", risk_result: "SHADOW", risk_reason: null, late: "true", week: "2026-11-30", target_pct: "0", ret_pct: null },
            { id: 4, ts: "2026-12-01 08:50:01.000000", strategy_id: "c2_momentum", symbol: "KRW-ETH", action: "BUY", reason: "", risk_result: "REJECTED", risk_reason: "DAILY_LOSS_LIMIT: 하루 손실 한도 도달", late: "false", week: "2026-11-30", target_pct: "100", ret_pct: "6.10" },
            { id: 3, ts: "2026-12-01 08:50:00.000000", strategy_id: "c2_momentum", symbol: "KRW-BTC", action: "HOLD", reason: "", risk_result: null, risk_reason: null, late: "true", week: "2026-11-30", target_pct: "0", ret_pct: "-22.31" },
          ]
        : [];
    const items = await svc.listActivity("paper-default", 10);
    expect(items.map((a) => a.id)).toEqual(["decision-4", "decision-3"]); // 그림자는 따로 줄을 만들지 않는다
    const btc = items[1];
    expect(btc).toMatchObject({
      source: "decision",
      category: "decision",
      level: "info",
      symbol: "KRW-BTC",
      strategyId: "c2_momentum",
      title: "주간 판단 — 현금 (2026-11-30 주)",
    });
    expect(btc.detail).toBe(
      "28일 수익률 −22.31% · 거래 없음 (목표와 지금 비중이 같거나 차이가 작음) · 그림자 C1 0% · C3 97% · 늦은 판단 (엔진이 월요일 09:00 에 꺼져 있었음)"
    );
    expect(items[0]).toMatchObject({ level: "warn", title: "주간 판단 — 보유 (2026-11-30 주)" });
    expect(items[0].detail).toContain("+6.10% · 매수 시도 — 위험 관리가 막음 (DAILY_LOSS_LIMIT: 하루 손실 한도 도달) · 5분 뒤 다시");
    const q = db.queries.find((x) => x.sql.includes("FROM strategy_decisions WHERE strategy_id IN"));
    expect(q?.params).toEqual(["c2_momentum", "c1_trend", "c3_vol", 30]);
  });

  it("adds a T2 shadow line only when its 4-hour target changes", async () => {
    db.answer = (sql) =>
      sql.includes("FROM strategy_decisions WHERE strategy_id = ?")
        ? [
            // SQL 이 목표가 바뀐 판단만 돌려준다 (LAG) — 최신부터
            { id: 41, ts: "2026-12-02 04:01:00.000000", symbol: "KRW-BTC", reason: "4시간 EMA20 <= EMA60 → 현금", tw: "0", prev_tw: "1" },
            { id: 30, ts: "2026-12-01 20:01:00.000000", symbol: "KRW-BTC", reason: "4시간 EMA20 > EMA60 → 보유", tw: "1", prev_tw: null },
          ]
        : [];
    const items = await svc.listActivity("paper-default", 10);
    expect(items.map((a) => [a.id, a.title])).toEqual([
      ["swing-41", "T2 그림자 — 현금으로 전환"],
      ["swing-30", "T2 그림자 첫 판단 — 보유"],
    ]);
    expect(items[0]).toMatchObject({ source: "decision", category: "decision", kind: "SWING_DECISION", strategyId: "t2_ema4h", level: "info" });
    expect(items[0].detail).toContain("주문하지 않음");
    const q = db.queries.find((x) => x.sql.includes("FROM strategy_decisions WHERE strategy_id = ?"));
    expect(q?.sql).toContain("LAG(tw)");
    expect(q?.params).toEqual(["t2_ema4h", 10]);
  });
});
