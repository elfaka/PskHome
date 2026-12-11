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
  it("knows KST market hours", () => {
    expect(svc.isMarketHours(NOW)).toBe(true);
    expect(svc.isMarketHours(new Date("2026-11-27T07:00:00Z"))).toBe(false); // 16:00 KST
    expect(svc.isMarketHours(new Date("2026-11-28T01:00:00Z"))).toBe(false); // 토요일
    expect(svc.marketPhase(NOW)).toBe("continuous");
    expect(svc.marketPhase(new Date("2026-11-27T06:19:59Z"))).toBe("continuous"); // 15:19:59 KST
    expect(svc.marketPhase(new Date("2026-11-27T06:20:00Z"))).toBe("closing_auction"); // 15:20 KST
    expect(svc.marketPhase(new Date("2026-11-27T06:29:59Z"))).toBe("closing_auction");
    expect(svc.marketPhase(new Date("2026-11-27T06:30:00Z"))).toBe("closed"); // 15:30 KST
    expect(svc.marketPhase(new Date("2026-11-26T23:59:00Z"))).toBe("closed"); // 08:59 KST
  });

  it("does not warn about missing quotes during the closing auction (15:20~15:30, no trades)", async () => {
    const at = (iso: string) => {
      db.answer = (sql) => {
        if (sql.includes("FROM engine_state"))
          return stateRows({
            heartbeat: { at: new Date(new Date(iso).getTime() - 2_000).toISOString(), db_ok: true, last_quote_at: { "005930": "2026-11-27T06:19:59Z" } },
            killswitch: { halted: false },
          });
        return [];
      };
      return svc.getStatus(new Date(iso));
    };
    const auction = await at("2026-11-27T06:25:00Z"); // 15:25 KST, 마지막 체결 15:19:59
    expect(auction.marketPhase).toBe("closing_auction");
    expect(auction.marketOpen).toBe(true);
    expect(auction.alerts.map((a) => a.code)).not.toContain("QUOTE_STALE");
    // 정규장 중에 1분 넘게 없으면 경고
    const regular = await at("2026-11-27T06:19:30Z");
    db.answer = (sql) =>
      sql.includes("FROM engine_state")
        ? stateRows({ heartbeat: { at: "2026-11-27T06:19:28Z", db_ok: true, last_quote_at: { "005930": "2026-11-27T06:18:00Z" } }, killswitch: { halted: false } })
        : [];
    const stale = await svc.getStatus(new Date("2026-11-27T06:19:30Z"));
    expect(regular.alerts.map((a) => a.code)).not.toContain("QUOTE_STALE");
    expect(stale.alerts.map((a) => a.code)).toContain("QUOTE_STALE");
  });

  it("reports a running engine and pending settings", async () => {
    db.answer = (sql) => {
      if (sql.includes("FROM engine_state"))
        return stateRows({
          heartbeat: { at: "2026-11-27T09:59:58+09:00", mode: "paper", feed: "stocksim", db_ok: true, data_issues: {}, last_quote_at: { "005930": "2026-11-27T09:59:57+09:00" } },
          killswitch: { halted: false },
          strategy_switches: { version: 2, values: { ma_cross: false } },
          settings: {
            version: 3,
            values: { slippage_bps: "7" },
            by: "web:owner",
            at: "2026-11-27T00:59:00+00:00",
            previous: { version: 2, values: { slippage_bps: "5" } },
          },
          settings_effective: { effective: { slippage_bps: "5" }, applied_version: 2, rejected: null, env_ignored: ["slippage_bps"], info: { mode: "paper" } },
        });
      if (sql.includes("MAX(ts) AS t FROM quotes")) return [{ t: "2026-11-27 00:59:57.000000" }];
      return [];
    };
    const s = await svc.getStatus(NOW);
    expect(s.engine).toMatchObject({ state: "running", mode: "paper", feed: "stocksim", dbOk: true, heartbeatAt: "2026-11-27T00:59:58.000Z" });
    expect(s.switches).toEqual({ ma_cross: false });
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
    expect(s.lastQuoteBySymbol).toEqual({ "005930": "2026-11-27T00:59:57.000Z" });
    expect(s.alerts).toEqual([]);
    expect(s.marketOpen).toBe(true);
  });

  it("raises alerts for halt, stale engine, stale quotes and rejected settings", async () => {
    db.answer = (sql) => {
      if (sql.includes("FROM engine_state"))
        return stateRows({
          heartbeat: { at: "2026-11-27T00:58:00Z", db_ok: false, data_issues: { "000660": "봉 누락 3개" } },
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
      if (sql.includes("MIN(dd) OVER ()"))
        return [
          { i: 0, dd: "0.000000", mdd: "-0.019802" },
          { i: 1, dd: "0.000000", mdd: "-0.019802" },
          { i: 2, dd: "-0.019802", mdd: "-0.019802" },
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
    // 하락폭과 MDD 를 같은 창 함수 쿼리 하나로 구한다
    const windowQueries = db.queries.filter((x) => x.sql.includes("OVER ("));
    expect(windowQueries).toHaveLength(1);
    expect(windowQueries[0]?.params).toEqual(["10000000.0000", "10100000.0000", "9900000.0000"]);
  });

  it("merges fills, failed orders and events newest first with levels", async () => {
    db.answer = (sql) => {
      if (sql.includes("FROM fills f"))
        return [{ id: 1, ts: "2026-11-27 00:10:00.000000", symbol: "005930", side: "BUY", qty: "11.000000", price: "170200.0000", strategy_id: "ma_cross" }];
      if (sql.includes("FROM orders o"))
        return [{ id: 9, updated_at: "2026-11-27 00:20:00.000000", symbol: "005930", side: "BUY", qty: "11", status: "REJECTED", reject_reason: "cash" }];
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
    expect(a[1]).toMatchObject({ category: "order", title: "주문 거부 (매수)", detail: "11주 · cash" });
    expect(a[2]).toMatchObject({
      category: "trade",
      title: "매수 체결",
      detail: "11주 × 170,200원",
      strategyId: "ma_cross",
      message: "매수 체결 · 11주 × 170,200원",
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
            { id: 8, ts: "2026-11-27 00:32:00.000000", kind: "ORDER_REJECTED", symbol: "005930", detail: JSON.stringify({ code: "LOW_RISK_REWARD", reason: "비용 차감 손익비 0.92 < 1.5" }) },
            { id: 7, ts: "2026-11-27 00:31:00.000000", kind: "ORDER_REJECTED", symbol: "005930", detail: JSON.stringify({ code: "LOW_RISK_REWARD", reason: "비용 차감 손익비 0.95 < 1.5" }) },
            { id: 6, ts: "2026-11-27 00:20:00.000000", kind: "SETTINGS_CHANGE", symbol: null, detail: JSON.stringify({ version: 3, by: "web:owner", before: { slippage_bps: "5" }, after: { slippage_bps: "7" } }) },
            { id: 5, ts: "2026-11-27 00:10:00.000000", kind: "RECOVERED", symbol: null, detail: JSON.stringify({ cash: "9124526.0000", positions: { "005930": "11" }, open_orders: [] }) },
            { id: 4, ts: "2026-11-27 00:05:00.000000", kind: "STRATEGY_OFF", symbol: null, detail: JSON.stringify({ strategy: "ma_cross", by: "web:owner" }) },
          ]
        : [];
    const a = await svc.listActivity("paper-default", 10);
    expect(a[0]).toMatchObject({ category: "risk", title: "위험 관리가 주문을 막음", code: "LOW_RISK_REWARD", detail: "비용 차감 손익비 0.92 < 1.5", level: "warn" });
    expect(a[0].groupKey).toBe(a[1].groupKey);
    expect(a[2]).toMatchObject({ title: "설정 저장 (v3)", by: "web:owner", diff: [{ key: "slippage_bps", before: "5", after: "7" }] });
    expect(a[3]).toMatchObject({ title: "엔진 시작 · 상태 복구", detail: "현금 9,124,526원 · 보유 1종목 · 미체결 0건", level: "info" });
    expect(a[4]).toMatchObject({ category: "control", title: "전략 끔", strategyId: "ma_cross" });
    expect(a[2].groupKey).not.toBe(a[3].groupKey);
    expect(svc.groupNum("1234567.5000")).toBe("1,234,567.5");
  });

  it("trims trailing zeros for display", () => {
    expect(svc.plain("13.000000")).toBe("13");
    expect(svc.plain("74062.5000")).toBe("74062.5");
    expect(svc.plain("100")).toBe("100");
    expect(svc.plain("1000.0000")).toBe("1000");
  });

  it("lists strategies with today's counts and recent decisions from a bounded time window", async () => {
    db.answer = (sql) => {
      if (sql.includes("FROM engine_state"))
        return stateRows({
          settings_effective: { effective: {}, info: { strategies: [{ id: "intraday_score", shadow: true }, { id: "ma_cross", shadow: false }] } },
          strategy_switches: { values: { ma_cross: false } },
        });
      if (sql.includes("GROUP BY strategy_id"))
        return [{ strategy_id: "intraday_score", decisions: 12, signals: "2", orders: "0", rejected: "1", last_ts: "2026-11-27 00:59:00.000000" }];
      if (sql.includes("GROUP BY o.strategy_id")) return [{ strategy_id: "ma_cross", n: 3 }];
      if (sql.includes("ROW_NUMBER()"))
        return [{ strategy_id: "intraday_score", ts: "2026-11-27 00:58:00.000000", symbol: "005930", action: "WAIT", risk_result: null }];
      return [];
    };
    const list = await svc.getStrategies();
    expect(list).toEqual([
      {
        id: "intraday_score",
        shadow: true,
        enabled: true,
        today: { decisions: 12, signals: 2, orders: 0, rejected: 1, fills: 0 },
        lastDecisionAt: "2026-11-27T00:59:00.000Z",
        recent: [{ ts: "2026-11-27T00:58:00.000Z", symbol: "005930", action: "WAIT", riskResult: null }],
      },
      {
        id: "ma_cross",
        shadow: false,
        enabled: false,
        today: { decisions: 0, signals: 0, orders: 0, rejected: 0, fills: 3 },
        lastDecisionAt: null,
        recent: [],
      },
    ]);
    // 최근 판단은 판단 기록 전체가 아니라 최근 기간만 본다 (전략 id·개수는 파라미터)
    const recent = db.queries.find((q) => q.sql.includes("ROW_NUMBER()"))!;
    expect(recent.sql).toContain(`ts >= UTC_TIMESTAMP() - INTERVAL ${svc.RECENT_DAYS} DAY`);
    expect(recent.params).toEqual(["intraday_score", "ma_cross", 40]);
  });

  it("only reads", async () => {
    await svc.getStatus(NOW);
    await svc.getStrategies();
    await svc.listActivity("paper-default", 10);
    for (const q of db.queries) expect(q.sql.trimStart().toUpperCase().startsWith("SELECT")).toBe(true);
  });
});

describe("today's symbols", () => {
  it("reports the engine's selection and what it is watching (incl. held symbols outside the list)", async () => {
    db.answer = (sql) => {
      if (sql.includes("FROM engine_state"))
        return stateRows({
          heartbeat: { at: "2026-11-27T00:59:58Z", db_ok: true },
          killswitch: { halted: false },
          settings_effective: { effective: {}, applied_version: 1, info: { symbols: ["005930", "036930", "035420"] } },
          universe: {
            date: "2026-11-27",
            mode: "auto",
            source: "rankings",
            at: "2026-11-26T23:50:00+00:00",
            symbols: [
              { symbol: "005930", name: "삼성전자", score: "350000000", foreigner: "400000000", institution: "-50000000", pinned: false },
              { symbol: "036930", name: "주성엔지니어링", score: "250000000", foreigner: "100000000", institution: "150000000", pinned: false },
            ],
            excluded: [{ symbol: "069500", name: "KODEX 200", reason: "주식 아님 (ETF)" }],
          },
        });
      return [];
    };
    const s = await svc.getStatus(NOW);
    expect(s.universe).toEqual({
      date: "2026-11-27",
      mode: "auto",
      source: "rankings",
      at: "2026-11-26T23:50:00.000Z",
      symbols: [
        { symbol: "005930", name: "삼성전자", score: "350000000", foreigner: "400000000", institution: "-50000000", pinned: false },
        { symbol: "036930", name: "주성엔지니어링", score: "250000000", foreigner: "100000000", institution: "150000000", pinned: false },
      ],
      excluded: [{ symbol: "069500", name: "KODEX 200", reason: "주식 아님 (ETF)" }],
      watching: ["005930", "036930", "035420"],
    });
  });

  it("labels the daily selection in the activity log", async () => {
    db.answer = (sql) =>
      sql.includes("FROM risk_events")
        ? [{ id: 3, ts: "2026-11-26 23:50:00.000000", kind: "UNIVERSE_SELECTED", symbol: null, detail: JSON.stringify({ symbols: ["005930", "036930"] }) }]
        : [];
    const items = await svc.listActivity("paper-default", 10);
    expect(items[0]).toMatchObject({ level: "info", category: "universe", title: "오늘의 종목 선정 (2개)", detail: "005930, 036930" });
  });

  it("shows the market breadth shadow signal as an info event", async () => {
    db.answer = (sql) =>
      sql.includes("FROM risk_events")
        ? [
            {
              id: 4,
              ts: "2026-12-01 11:31:00.000000",
              kind: "BREADTH_SIGNAL",
              symbol: null,
              detail: JSON.stringify({ date: "2026-12-01", oversold: 102, total: 298, ratio: "0.3423", threshold: "0.30" }),
            },
          ]
        : [];
    const items = await svc.listActivity("paper-default", 10);
    expect(items[0]).toMatchObject({ level: "info", category: "system", title: "시장 폭 신호 — 과매도 비율 34.2%" });
    expect(items[0].detail).toContain("298종목 중 RSI14 < 30 이 102종목");
  });
});

// 엔진 trader/src/trader/voltarget.py build_doc 과 같은 형태
const VOLTARGET_DOC = {
  symbol: "069500",
  checked: "2026-12-04",
  at: "2026-12-04T20:31:00+09:00",
  started: "2026-12-02",
  data_through: "2026-12-04",
  rule: { vol_days: 20, target_days: 252, min_weight: "0.50", max_weight: "1.00", band: "0.10", buy_cost: "0.00065000", sell_cost: "0.00065000" },
  latest: { date: "2026-12-04", vol20: "0.183421", vol_star: "0.151234", target: "0.8245", weight: "0.9810", week_end: true },
  pending: { decided: "2026-12-04", before: "0.9810", target: "0.8245" },
  rebalances: [
    { decided: "2026-06-05", applied: "2026-06-08", before: "1.0000", target: "0.7000" },
    { decided: "2026-12-04", applied: null, before: "0.9810", target: "0.8245" },
    { decided: "엉뚱한 값", applied: null, before: "1", target: "0.5" },
  ],
  series: [
    { date: "2026-12-01", weight: "1.0000", value: "1.000000", hold: "1.000000" },
    { date: "2026-12-02", weight: "0.9900", value: "0.990000", hold: "0.989000" },
    { date: "2026-12-03", weight: "0.9810", value: "nan", hold: "0.979000" },
    { date: "2026-12-04", weight: null, value: "1.001000", hold: "1.002000" },
  ],
  stats: {
    reference: { from: "2025-12-05", to: "2026-12-02", return: "0.081234", hold_return: "0.101234", mdd: "-0.091000", hold_mdd: "-0.150000", avg_weight: "0.8123", trades: 7 },
    live: null,
  },
};

describe("volatility target shadow record", () => {
  const withDoc = (doc: unknown) => {
    db.answer = (sql) => (sql.includes("FROM engine_state") ? stateRows({ killswitch: { halted: false }, ...(doc === undefined ? {} : { voltarget: doc }) }) : []);
  };

  it("reads the voltarget engine_state key and keeps values as strings", async () => {
    withDoc(VOLTARGET_DOC);
    const s = await svc.getStatus(NOW);
    expect(db.queries[0].sql).toContain("'voltarget'");
    const v = s.voltarget!;
    expect(v).toMatchObject({
      symbol: "069500",
      started: "2026-12-02",
      dataThrough: "2026-12-04",
      at: "2026-12-04T11:31:00.000Z",
      rule: { volDays: 20, targetDays: 252, minWeight: "0.50", maxWeight: "1.00", band: "0.10", buyCost: "0.00065000" },
      latest: { date: "2026-12-04", vol20: "0.183421", volStar: "0.151234", target: "0.8245", weight: "0.9810", weekEnd: true },
      pending: { decided: "2026-12-04", before: "0.9810", target: "0.8245" },
    });
    // 날짜가 틀린 조정·가치가 깨진 점은 뺀다
    expect(v.rebalances.map((r) => r.decided)).toEqual(["2026-06-05", "2026-12-04"]);
    expect(v.series.map((p) => p.date)).toEqual(["2026-12-01", "2026-12-02", "2026-12-04"]);
    expect(v.series[2]).toEqual({ date: "2026-12-04", weight: null, value: "1.001000", hold: "1.002000" });
    expect(v.stats.reference).toEqual({
      from: "2025-12-05",
      to: "2026-12-02",
      return: "0.081234",
      holdReturn: "0.101234",
      mdd: "-0.091000",
      holdMdd: "-0.150000",
      avgWeight: "0.8123",
      trades: 7,
    });
    expect(v.stats.live).toBeNull();
  });

  it("is null when the engine has not written it yet or the document is garbled", async () => {
    withDoc(undefined);
    expect((await svc.getStatus(NOW)).voltarget).toBeNull();
    for (const bad of [[1, 2], "문자열", { ...VOLTARGET_DOC, started: "어제" }, { ...VOLTARGET_DOC, latest: null }]) {
      withDoc(bad);
      expect((await svc.getStatus(NOW)).voltarget).toBeNull();
    }
    // 값 칸만 틀리면 그 칸만 null
    withDoc({ ...VOLTARGET_DOC, latest: { ...VOLTARGET_DOC.latest, vol20: "abc", vol_star: null }, pending: { before: "1" }, series: "x", stats: 3 });
    const v = (await svc.getStatus(NOW)).voltarget!;
    expect(v.latest.vol20).toBeNull();
    expect(v.latest.volStar).toBeNull();
    expect(v.pending).toBeNull();
    expect(v.series).toEqual([]);
    expect(v.stats).toEqual({ reference: null, live: null });
  });

  it("caps the daily series to the most recent points", () => {
    const series = Array.from({ length: svc.VOLTARGET_SERIES_MAX + 10 }, (_, i) => ({
      date: `2026-01-${String((i % 28) + 1).padStart(2, "0")}`,
      weight: "1",
      value: "1",
      hold: "1",
    }));
    expect(svc.volTargetState({ ...VOLTARGET_DOC, series })!.series).toHaveLength(svc.VOLTARGET_SERIES_MAX);
  });

  it("formats percentages from decimal strings without float drift", () => {
    expect(svc.pctOf("0.183421")).toBe("18.3");
    expect(svc.pctOf("0.15")).toBe("15.0");
    expect(svc.pctOf("0.8000", 1, true)).toBe("80");
    expect(svc.pctOf("0.6523", 1, true)).toBe("65.2");
    expect(svc.pctOf("1.0000", 1, true)).toBe("100");
    expect(svc.pctOf("0.00145", 1)).toBe("0.1"); // 0.145% → 반올림
    expect(svc.pctOf("0.0005", 2)).toBe("0.05");
    expect(svc.pctOf("-0.091000", 1)).toBe("-9.1");
    expect(svc.pctOf("-0.0001", 1)).toBe("0.0");
    expect(svc.pctOf("abc")).toBeNull();
    expect(svc.pctOf(null)).toBeNull();
  });

  it("describes the rebalance decision in the activity log", async () => {
    db.answer = (sql) =>
      sql.includes("FROM risk_events")
        ? [
            {
              id: 9,
              ts: "2026-12-04 11:31:00.000000",
              kind: "VOLTARGET_REBALANCE",
              symbol: "069500",
              detail: JSON.stringify({ decided: "2026-12-04", before: "0.8000", target: "0.6000", vol20: "0.183421", vol_star: "0.151234" }),
            },
          ]
        : [];
    const items = await svc.listActivity("paper-default", 10);
    expect(items[0]).toMatchObject({
      level: "info",
      category: "system",
      symbol: "069500",
      by: "engine",
      title: "변동성 타깃 비중 조정 결정",
      detail: "80% → 60% (다음 거래일 시가, 20일 변동성 18.3% · 1년 평균 15.1%)",
    });
    // 1년 평균이 아직 없으면 —
    expect(svc.describeEvent("VOLTARGET_REBALANCE", { before: "1.0000", target: "0.8245", vol20: "0.2", vol_star: null }).detail).toBe(
      "100% → 82.5% (다음 거래일 시가, 20일 변동성 20.0% · 1년 평균 —)"
    );
  });
});

describe("breadthState / universePerfState (측정 보강 B·C)", () => {
  it("maps breadth signal outcomes per hold and keeps the baseline", () => {
    const b = svc.breadthState({
      checked: "2026-12-10",
      at: "2026-12-10T11:31:00+00:00",
      threshold: "0.3",
      holds: [5, 40],
      latest: { date: "2026-12-10", ratio: "0.3125", oversold: 90, total: 288, signal: true },
      history: [{ date: "2026-12-10", ratio: "0.3125" }],
      outcomes: [
        { date: "2026-11-02", ratio: "0.3300", entry_date: "2026-11-03", r5: { status: "DONE", exit_date: "2026-11-09", ret: "0.021000" }, r40: { status: "PENDING" } },
        { date: "2026-12-10", ratio: "0.3125", r5: { status: "PENDING" }, r40: { status: "PENDING" } },
        { date: "bad" },
        { date: "2026-12-11", ratio: "0.31", status: "NO_DATA" },
      ],
      baseline: { r5: { avg: "0.003000", n: 12 }, r40: { avg: null, n: 0 } },
    })!;
    expect(b.latest).toEqual({ date: "2026-12-10", ratio: "0.3125", oversold: 90, total: 288, signal: true });
    expect(b.holds).toEqual([5, 40]);
    expect(b.outcomes).toHaveLength(3);
    expect(b.outcomes[0]).toEqual({
      date: "2026-11-02",
      ratio: "0.3300",
      entryDate: "2026-11-03",
      status: "OK",
      trades: { "5": { status: "DONE", exitDate: "2026-11-09", ret: "0.021000" }, "40": { status: "PENDING", exitDate: null, ret: null } },
    });
    expect(b.outcomes[2]).toMatchObject({ status: "NO_DATA", trades: { "5": null, "40": null } });
    expect(b.baseline).toEqual({ "5": { avg: "0.003000", n: 12 }, "40": { avg: null, n: 0 } });
    expect(b).not.toHaveProperty("history");
    expect(svc.breadthState(null)).toBeNull();
  });

  it("maps universe selection effect and caps the days", () => {
    const days = Array.from({ length: svc.UNIVERSE_PERF_DAYS_MAX + 5 }, (_, i) => ({
      date: `2026-11-${String(i + 1).padStart(2, "0")}`,
      status: "OK",
      n: 2,
      avg: "0.010000",
      bench: "0.004000",
      excess: "0.006000",
      symbols: [{ symbol: "005930", ret: "0.02" }, { symbol: "000660", ret: null }, { bad: 1 }],
    }));
    const u = svc.universePerfState({
      checked: "2026-12-10",
      bench: "069500",
      stats: { days: 25, avg_excess: "0.006000", sd: "0.01", t: "3.0000", win_rate: "0.6000", avg: "0.01", bench: "0.004" },
      days: [...days, { date: "2026-12-10", status: "NO_DATA", reason: "시세가 있는 종목이 절반 미만", symbols: [] }],
    })!;
    expect(u.stats).toEqual({ days: 25, avgExcess: "0.006000", sd: "0.01", t: "3.0000", winRate: "0.6000", avg: "0.01", bench: "0.004" });
    expect(u.days).toHaveLength(svc.UNIVERSE_PERF_DAYS_MAX);
    expect(u.days.at(-1)).toMatchObject({ date: "2026-12-10", status: "NO_DATA", reason: "시세가 있는 종목이 절반 미만", excess: null });
    expect(u.days[0].symbols).toEqual([{ symbol: "005930", ret: "0.02" }, { symbol: "000660", ret: null }]);
    expect(svc.universePerfState("x" as never)).toBeNull();
  });
});
