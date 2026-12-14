import { beforeEach, describe, expect, it, vi } from "vitest";

/** 서비스 → SQL 매핑. DB 는 가짜 query 로 바꾼다. */

const db = vi.hoisted(() => ({
  queries: [] as { sql: string; params: unknown[] }[],
  answer: (_sql: string): unknown[] => [],
}));

vi.mock("./traderDb.js", async () => {
  const real = await vi.importActual<typeof import("./traderDb.js")>("./traderDb.js");
  return {
    ...real,
    traderQuery: async (sql: string, params: unknown[] = []) => {
      db.queries.push({ sql, params });
      return db.answer(sql);
    },
  };
});

const svc = await import("./traderDashboard.service.js");
const { utcIso } = await import("./traderDb.js");

beforeEach(() => {
  db.queries = [];
  db.answer = () => [];
  svc.clearPerformanceCache();
});

describe("trader dashboard service", () => {
  it("only reads (every statement is a SELECT or WITH … SELECT)", async () => {
    db.answer = (sql) => (sql.includes("FROM accounts") ? [{ id: 1, name: "paper-default", broker: "paper" }] : []);
    await svc.getSummary("paper-default");
    await svc.getCurrentEquity("paper-default");
    await svc.listOrders("paper-default", 10);
    await svc.listFills("paper-default", 10);
    await svc.listDecisions(10, { strategy: "ma_cross", signalsOnly: true });
    await svc.getPerformance();
    await svc.getPerformance(5);
    await svc.getCosts();
    await svc.getCosts(20);
    for (const q of db.queries) {
      expect(q.sql.trimStart().toUpperCase()).toMatch(/^(SELECT|WITH)\b/);
      expect(q.sql).not.toMatch(/\b(INSERT|UPDATE|DELETE|REPLACE|CREATE|DROP|ALTER|TRUNCATE)\b/i);
    }
  });

  it("maps summary with decimal strings and UTC ISO times", async () => {
    db.answer = (sql) => {
      if (sql.includes("engine_state")) return [{ value: '{"halted": true, "reason": "manual"}', updated_at: "2026-11-26 01:00:00.000000" }];
      if (sql.includes("MAX(ts) AS t FROM quotes")) return [{ t: "2026-11-26 06:19:50.000000" }];
      if (sql.includes("FROM accounts")) return [{ id: 7, name: "paper-default", broker: "paper", created_at: "2026-11-26 00:00:00" }];
      if (sql.includes("cash_ledger"))
        return [{ cash: "9124526.0000", market_value: "981400.0000", equity: "10105926.0000", start_equity: "10000000.0000", day_pnl: "105926.0000" }];
      if (sql.includes("COUNT(*) AS n")) return [{ n: 2 }];
      if (sql.includes("FROM positions p")) return [];
      return [];
    };
    const s = await svc.getSummary("paper-default");
    expect(s.cash).toBe("9124526.0000");
    expect(s.dayPnl).toBe("105926.0000");
    expect(s.openOrders).toBe(2);
    expect(s.killswitch).toEqual({ halted: true, reason: "manual", updatedAt: "2026-11-26T01:00:00.000Z" });
    expect(s.lastQuoteAt).toBe("2026-11-26T06:19:50.000Z");
    // 계좌 id 는 사용자 입력이 아니라 조회 결과로만 쓴다
    expect(db.queries.find((q) => q.sql.includes("cash_ledger"))?.params).toEqual([7, 7, 7, 7]);
  });

  it("reads only the current equity for the equity chart, with the same SQL as the summary", async () => {
    db.answer = (sql) => {
      if (sql.includes("FROM accounts")) return [{ id: 7, name: "paper-default", broker: "paper" }];
      if (sql.includes("cash_ledger")) return [{ equity: "10105926.0000" }];
      return [];
    };
    expect(await svc.getCurrentEquity("paper-default")).toBe("10105926.0000");
    const sqls = db.queries.map((q) => q.sql);
    expect(sqls).toHaveLength(2);
    expect(sqls.some((s) => /engine_state|FROM orders|daily_equity|MAX\(ts\)/.test(s))).toBe(false);
    expect(db.queries[1].params).toEqual([7, 7]);

    // 요약의 총자산 계산식과 같은 식이다
    db.queries = [];
    await svc.getSummary("paper-default");
    const summaryTotals = db.queries.find((q) => q.sql.includes("initial_cash"))!.sql;
    expect(summaryTotals).toContain("CASE WHEN m.missing = 0 THEN c.cash + m.mv END AS equity");
    expect(sqls[1]).toContain("CASE WHEN m.missing = 0 THEN c.cash + m.mv END AS equity");
  });

  it("returns null equity when the account does not exist yet", async () => {
    expect(await svc.getCurrentEquity("missing")).toBeNull();
    expect(db.queries).toHaveLength(1);
  });

  it("returns an empty summary when the account does not exist yet", async () => {
    const s = await svc.getSummary("missing");
    expect(s.account).toBeNull();
    expect(s.positions).toEqual([]);
  });

  it("passes filters as parameters, never as SQL text", async () => {
    await svc.listDecisions(5, { strategy: "intraday_score", signalsOnly: true });
    const q = db.queries[0];
    expect(q.sql).not.toContain("intraday_score");
    expect(q.params).toEqual(["intraday_score", 5]);
  });

  it("parses decision JSON columns and components", async () => {
    db.answer = () => [
      {
        id: 3, ts: "2026-11-26 00:31:00.123456", bar_ts: "2026-11-26 00:30:00", strategy_id: "intraday_score",
        symbol: "005930", action: "WAIT", reason: "합계 30", shadow: 1, score: "30.00", reasons: '["technical: 30/30"]',
        inputs: '{"components": {"issue": {"status": "NOT_CONFIGURED"}}}',
      },
    ];
    const [d] = await svc.listDecisions(1);
    expect(d.shadow).toBe(true);
    expect(d.ts).toBe("2026-11-26T00:31:00.123Z");
    expect(d.reasons).toEqual(["technical: 30/30"]);
    expect(d.components).toEqual({ issue: { status: "NOT_CONFIGURED" } });
    expect(d.parts).toBeNull();
    expect(d.ma).toBeNull();
  });

  it("returns the full reasoning: score items, moving averages and invalidation", async () => {
    db.answer = () => [
      {
        id: 4, ts: "2026-11-26 00:31:00", bar_ts: "2026-11-26 00:30:00", strategy_id: "intraday_score", symbol: "005930",
        action: "BUY", reason: "합계 82 ≥ 80", shadow: 1, score: "82.00",
        inputs: JSON.stringify({ parts: { technical: { points: "27", max: "30", note: "VWAP 위", available: true }, global: { points: "0", max: "15", note: "VIX 데이터 없음", available: false } } }),
        invalidation: '["VWAP 하회", "거래량 감소"]',
        valid_until: "2026-11-26 00:36:00",
      },
      {
        id: 3, ts: "2026-11-26 00:31:00", bar_ts: "2026-11-26 00:30:00", strategy_id: "ma_cross", symbol: "005930",
        action: "BUY", reason: "golden cross", shadow: 0,
        inputs: JSON.stringify({ fast_ma: "70120", slow_ma: "70050.5", diff: "69.5", close: "70200" }),
      },
    ];
    const [score, ma] = await svc.listDecisions(2);
    expect(score.parts).toEqual({
      technical: { points: "27", max: "30", note: "VWAP 위", available: true },
      global: { points: "0", max: "15", note: "VIX 데이터 없음", available: false },
    });
    expect(score.invalidation).toEqual(["VWAP 하회", "거래량 감소"]);
    expect(score.validUntil).toBe("2026-11-26T00:36:00.000Z");
    expect(ma.ma).toEqual({ fast: "70120", slow: "70050.5", diff: "69.5" });
  });

  describe("signal performance", () => {
    const SETTINGS = JSON.stringify({
      effective: { commission_rate_buy: "0.00015", commission_rate_sell: "0.00015", sell_tax_rate: "0.0018", slippage_bps: "5" },
    });
    const perfSql = () => db.queries.find((q) => q.sql.includes("signal_performance"))!;

    it("passes the round-trip cost from settings_effective as parameters and computes it in SQL", async () => {
      db.answer = (sql) => (sql.includes("settings_effective") ? [{ value: SETTINGS }] : []);
      await svc.getPerformance();
      const q = perfSql();
      expect(q.params).toEqual(["0.00015", "0.00015", "0.0018", "5"]);
      // 수수료 + 수수료 + 세금 + 슬리피지(bps) × 2 / 10000 — DECIMAL 로
      expect(q.sql).toMatch(/CAST\(\? AS DECIMAL\(20,10\)\) \+ CAST\(\? AS DECIMAL\(20,10\)\) \+ CAST\(\? AS DECIMAL\(20,10\)\)\s+\+ 2 \* CAST\(\? AS DECIMAL\(20,10\)\) \/ 10000 AS cost/);
    });

    it("leaves the cost null when settings are missing or malformed", async () => {
      db.answer = (sql) =>
        sql.includes("settings_effective")
          ? [{ value: JSON.stringify({ effective: { commission_rate_buy: "0.00015", commission_rate_sell: "1e-4", sell_tax_rate: "0.0018; DROP" } }) }]
          : [];
      await svc.getPerformance();
      expect(perfSql().params).toEqual(["0.00015", null, null, null]);
    });

    it("subtracts the cost only from BUY 5m~close rows — rule rows are already net, SELL/EXIT have no net", async () => {
      await svc.getPerformance();
      const { sql } = perfSql();
      // 순수익: 매수만, rule 은 그대로, 그 밖(매수 5분~장마감)은 − 비용. 매도·청산은 CASE 밖이라 NULL
      const netAvg =
        "CASE WHEN g.action = 'BUY' THEN CASE WHEN g.horizon IN ('rule', 'rule15m') THEN g.avg_ret ELSE g.avg_ret - c.cost END END";
      expect(sql).toContain(`${netAvg} AS net_avg`);
      expect(sql).toContain(
        "CASE WHEN g.action = 'BUY' THEN CASE WHEN g.horizon IN ('rule', 'rule15m') THEN g.win_rate ELSE g.win_after_cost END END AS net_win"
      );
      expect(sql).toContain("AVG(CASE WHEN s.status = 'DONE' THEN (s.return_pct > c.cost) END) AS win_after_cost");
      expect(sql).toContain("CASE WHEN g.action = 'BUY' AND g.horizon NOT IN ('rule', 'rule15m') THEN c.cost END AS cost_pct");
      // t값: 매수는 비용 뒤 평균, 매도·청산은 그대로 평균. 2건 이상·표준편차 > 0
      expect(sql).toContain(`CASE WHEN g.n >= 2 AND g.sd > 0`);
      expect(sql).toContain(`(CASE WHEN g.action = 'BUY' THEN ${netAvg} ELSE g.avg_ret END) / (g.sd / SQRT(g.n))`);
      expect(sql).toContain("STDDEV_SAMP(CASE WHEN s.status = 'DONE' THEN s.return_pct END)");
      expect(sql).toContain("MIN(CASE WHEN s.status = 'DONE' THEN s.return_pct END) AS worst");
      // rule 은 장마감 뒤
      expect(sql).toContain("FIELD(g.horizon, '5m', '15m', '30m', 'close', 'rule', 'rule15m')");
      // 날짜 묶음 t값: 거래일별 순수익 평균(매수 5분~장마감만 − 비용) → 그 평균 / (표준편차 / √거래일), 2일 이상·표준편차 > 0
      expect(sql).toContain(
        "AVG(CASE WHEN s.action = 'BUY' AND s.horizon NOT IN ('rule', 'rule15m') THEN s.return_pct - c.cost ELSE s.return_pct END) AS r"
      );
      expect(sql).toContain("GROUP BY s.strategy_id, s.action, s.horizon, s.kd");
      expect(sql).toContain("CASE WHEN dg.days >= 2 AND dg.dsd > 0 THEN CAST(dg.m / (dg.dsd / SQRT(dg.days)) AS DECIMAL(12,4)) END AS day_t");
      expect(sql).toContain("LEFT JOIN dg ON dg.strategy_id = g.strategy_id AND dg.action = g.action AND dg.horizon = g.horizon");
    });

    it("maps the new fields as decimal strings (SELL rows keep null net)", async () => {
      db.answer = (sql) =>
        sql.includes("signal_performance")
          ? [
              {
                strategy_id: "intraday_score", action: "BUY", horizon: "30m", n: 18, avg_ret: "0.0012000000", win_rate: "0.5556",
                avg_mfe: "0.004", avg_mae: "-0.003", pending: 2, sd: "0.00800000", worst: "-0.021000",
                cost_pct: "0.0031000000", net_avg: "-0.0019000000", net_win: "0.3333", t_stat: "-1.0076", days: 7, day_t: "-0.5123",
                baseline: "0.000300000000", baseline_n: 4321, edge: "0.000900000000",
              },
              {
                strategy_id: "intraday_score", action: "BUY", horizon: "rule", n: 12, avg_ret: "-0.0021000000", win_rate: "0.4167",
                avg_mfe: null, avg_mae: null, pending: 0, sd: "0.01000000", worst: "-0.015000",
                cost_pct: null, net_avg: "-0.0021000000", net_win: "0.4167", t_stat: "-0.7275", baseline: null, baseline_n: null, edge: null,
              },
              {
                strategy_id: "intraday_score", action: "SELL", horizon: "5m", n: 3, avg_ret: "0.0005", win_rate: "0.6667",
                avg_mfe: null, avg_mae: null, pending: 0, sd: "0.00100000", worst: "-0.0004",
                cost_pct: null, net_avg: null, net_win: null, t_stat: "0.8660", baseline: null, baseline_n: null, edge: null,
              },
            ]
          : [];
      const [buy, rule, sell] = await svc.getPerformance();
      expect(buy).toMatchObject({
        horizon: "30m", count: 18, costPct: "0.0031000000", netAvgReturnPct: "-0.0019000000", netWinRate: "0.3333",
        stdevPct: "0.00800000", worstPct: "-0.021000", tStat: "-1.0076", days: 7, dayTStat: "-0.5123", baselinePct: "0.000300000000", baselineCount: "4321",
        edgePct: "0.000900000000",
      });
      expect(rule).toMatchObject({ horizon: "rule", costPct: null, netAvgReturnPct: "-0.0021000000", baselinePct: null, edgePct: null });
      expect(sell).toMatchObject({ action: "SELL", netAvgReturnPct: null, netWinRate: null, costPct: null, tStat: "0.8660" });
    });

    it("builds the 1-minute baseline from the strategy's BUY symbol-days, per horizon", async () => {
      await svc.getPerformance();
      const { sql } = perfSql();
      expect(sql).toContain("WHERE action = 'BUY' AND horizon IN ('5m', '15m', '30m', 'close')");
      expect(sql).toContain("bars.interval_s = 60");
      // KST 거래일 범위 (UTC naive start_ts) — 인덱스를 타는 범위 조건
      expect(sql).toContain("bars.start_ts >= x.kd - INTERVAL 9 HOUR AND bars.start_ts < x.kd + INTERVAL 15 HOUR");
      for (const m of [5, 15, 30]) expect(sql).toContain(`b1.start_ts = b0.start_ts + INTERVAL ${m} MINUTE`);
      expect(sql.match(/b1\.close \/ b0\.close - 1/g)).toHaveLength(3);
      // 장마감 = 그날 마지막 봉
      expect(sql).toContain("MAX(start_ts) AS last_ts");
      expect(sql).toContain("SELECT 'close' AS horizon, b0.symbol, b0.kd, l.close / b0.close - 1 AS ret");
      // 기준선은 전략별 평균, 매수 행에만 붙는다. edge = 평균(비용 전) − 기준선
      expect(sql).toContain("GROUP BY s.strategy_id, r.horizon");
      expect(sql).toContain("LEFT JOIN base ON g.action = 'BUY' AND base.strategy_id = g.strategy_id AND base.horizon = g.horizon");
      expect(sql).toContain("g.avg_ret - base.baseline AS edge");
      expect(sql).toContain("DATE(p.signal_ts + INTERVAL 9 HOUR) AS kd");
    });

    it("limits to the N most recent KST trade dates only when days is given", async () => {
      await svc.getPerformance();
      expect(perfSql().sql).not.toContain("recent AS");
      expect(perfSql().params).toHaveLength(4);

      db.queries = [];
      await svc.getPerformance(20);
      const q = perfSql();
      expect(q.sql).toContain(
        "SELECT DISTINCT DATE(signal_ts + INTERVAL 9 HOUR) AS kd FROM signal_performance ORDER BY kd DESC LIMIT ?"
      );
      expect(q.sql).toContain("WHERE DATE(p.signal_ts + INTERVAL 9 HOUR) >= (SELECT since FROM recent)");
      expect(q.params).toEqual([null, null, null, null, 20]);
    });

    it("parses the days parameter", () => {
      expect(svc.parsePerformanceDays(undefined)).toBe("all");
      expect(svc.parsePerformanceDays("")).toBe("all");
      expect(svc.parsePerformanceDays("5")).toBe(5);
      expect(svc.parsePerformanceDays("20")).toBe(20);
      for (const bad of ["7", "05", "5.0", "abc", ["5"], 5]) expect(svc.parsePerformanceDays(bad)).toBeNull();
    });

    it("caches each period for 60 seconds so the dashboard poll does not recompute", async () => {
      await svc.getPerformance();
      await svc.getPerformance();
      await svc.getPerformance("all");
      const perfCount = () => db.queries.filter((q) => q.sql.includes("signal_performance")).length;
      expect(perfCount()).toBe(1);
      await svc.getPerformance(5);
      await svc.getPerformance(5);
      expect(perfCount()).toBe(2);
    });
  });

  it("clamps limits", () => {
    expect(svc.clampLimit("10")).toBe(10);
    expect(svc.clampLimit("0")).toBe(50);
    expect(svc.clampLimit("x", 30)).toBe(30);
    expect(svc.clampLimit("100000")).toBe(200);
  });

  it("converts UTC DATETIME strings to ISO", () => {
    expect(utcIso("2026-11-26 00:30:00")).toBe("2026-11-26T00:30:00.000Z");
    expect(utcIso("2026-11-26 00:30:00.5")).toBe("2026-11-26T00:30:00.500Z");
    expect(utcIso(null)).toBeNull();
  });
});

describe("cost reality (비용 실측)", () => {
  it("reads inputs.book for BUY signals and falls back to quote spreads", async () => {
    db.answer = (sql) => {
      if (sql.includes("settings_effective")) return [{ value: JSON.stringify({ effective: { slippage_bps: "10" } }) }];
      if (sql.includes("$.book.half_spread_bp"))
        return [
          {
            strategy_id: "ma_cross",
            n: 12,
            n_book: 4,
            n_quote: 7,
            half_spread: "6.1234",
            sweep: "8.5000",
            worst_sweep: "21.0000",
            over_rate: "0.2500",
            full_rate: "1.0000",
            level1_rate: "0.7500",
            age: "0.812",
          },
        ];
      return [];
    };
    const got = await svc.getCosts(5);
    expect(got).toEqual({
      slippageBps: "10",
      rows: [
        {
          strategyId: "ma_cross",
          signals: 12,
          withBook: 4,
          quoteOnly: 7,
          halfSpreadBp: "6.1234",
          sweepBp: "8.5000",
          worstSweepBp: "21.0000",
          overSlippageRate: "0.2500",
          fullRate: "1.0000",
          level1Rate: "0.7500",
          avgAgeS: "0.812",
        },
      ],
    });
    const q = db.queries.find((x) => x.sql.includes("$.book.half_spread_bp"))!;
    expect(q.sql).toContain("d.action = 'BUY'");
    // 호가 기록 전 신호는 그 봉 안 마지막 최우선 호가로 반 스프레드만
    expect(q.sql).toContain("(q.ask - q.bid) / (q.ask + q.bid) * 10000");
    expect(q.sql).toContain("q.ts < b.bar_ts + INTERVAL 60 SECOND");
    // 그 봉의 마지막 호가 (같은 시각이면 나중 id)
    expect(q.sql).toContain("ORDER BY q.ts DESC, q.id DESC");
    // 운영 규모에서 5초 한도를 넘지 않는 계획: 종목은 범위 조건 + 조인 순서·해시 조인 금지 힌트 (로컬 117만 행에서 14.6초 → 0.09초)
    expect(q.sql).toContain("q.symbol >= b.symbol AND q.symbol <= b.symbol");
    expect(q.sql).not.toContain("q.symbol = b.symbol");
    expect(q.sql).toContain("/*+ NO_MERGE(b) JOIN_ORDER(b, q) NO_BNL(q) */");
    expect(q.sql).toContain("sw > CAST(? AS DECIMAL(20,4))");
    expect(q.params).toEqual([5, "10"]);
  });

  it("passes a null slippage when the setting is missing or malformed", async () => {
    db.answer = (sql) => (sql.includes("settings_effective") ? [{ value: JSON.stringify({ effective: { slippage_bps: "abc" } }) }] : []);
    const got = await svc.getCosts();
    expect(got).toEqual({ slippageBps: null, rows: [] });
    expect(db.queries.at(-1)!.params).toEqual([null]);
  });
});

describe("trader DB not configured", () => {
  it("fails with 503 instead of touching any database", async () => {
    const real = await vi.importActual<typeof import("./traderDb.js")>("./traderDb.js");
    await expect(real.traderQuery("SELECT 1")).rejects.toMatchObject({ status: 503, code: "TRADER_DB_NOT_CONFIGURED" });
  });
});
