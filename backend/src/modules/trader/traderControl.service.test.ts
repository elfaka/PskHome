import { beforeEach, describe, expect, it, vi } from "vitest";

/** 화면 제어 → engine_state · risk_events 쓰기. DB 는 가짜로 바꾼다. */

const db = vi.hoisted(() => ({
  writes: [] as { sql: string; params: unknown[] }[],
  reads: [] as { sql: string; params: unknown[] }[],
  state: {} as Record<string, unknown>,
}));

vi.mock("./traderDb.js", async () => {
  const real = await vi.importActual<typeof import("./traderDb.js")>("./traderDb.js");
  const answer = (sql: string, params: unknown[]) => {
    if (sql.includes("FROM engine_state")) {
      const v = db.state[String(params[0])];
      return v === undefined ? [] : [{ value: JSON.stringify(v) }];
    }
    return [];
  };
  return {
    ...real,
    traderQuery: async (sql: string, params: unknown[] = []) => {
      db.reads.push({ sql, params });
      return answer(sql, params);
    },
    withTraderTx: async <R>(fn: (tx: { query: (sql: string, params?: unknown[]) => Promise<unknown[]> }) => Promise<R>) =>
      fn({
        query: async (sql: string, params: unknown[] = []) => {
          if (sql.trimStart().startsWith("SELECT")) return answer(sql, params);
          db.writes.push({ sql, params });
          return [];
        },
      }),
  };
});

const svc = await import("./traderControl.service.js");

const BASE = {
  commission_rate_buy: "0.0005",
  commission_rate_sell: "0.0005",
  sell_tax_rate: "0",
  fee_rounding: "down",
  slippage_bps: "5",
  participation_rate: "0.1",
  strategy_order_value: "2000000",
  risk_max_order_value: "6000000",
  risk_max_position_value: "6000000",
  risk_daily_loss_limit: "300000",
  risk_atr_stop_mult: "1.5",
  risk_atr_take_mult: "3",
  risk_min_risk_reward: "1.5",
  risk_max_spread_bps: "30",
  risk_max_open_positions: null,
  risk_max_symbol_weight: "0.5",
  risk_max_total_weight: "1",
};

/** 엔진 control.TUNABLE (trader/src/trader/control.py) — 순서까지 같게 둔다 */
const ENGINE_TUNABLE = [
  "commission_rate_buy",
  "commission_rate_sell",
  "sell_tax_rate",
  "fee_rounding",
  "slippage_bps",
  "participation_rate",
  "strategy_order_value",
  "risk_max_order_value",
  "risk_max_position_value",
  "risk_daily_loss_limit",
  "risk_atr_stop_mult",
  "risk_atr_take_mult",
  "risk_min_risk_reward",
  "risk_max_spread_bps",
  "risk_max_open_positions",
  "risk_max_symbol_weight",
  "risk_max_total_weight",
];

const INFO = {
  strategies: [
    { id: "c2_momentum", shadow: false },
    { id: "c1_trend", shadow: true },
    { id: "c3_vol", shadow: true },
  ],
  symbols: ["KRW-BTC", "KRW-ETH"],
};

beforeEach(() => {
  db.writes = [];
  db.reads = [];
  db.state = {
    settings_effective: { effective: BASE, applied_version: 1, info: INFO },
    settings: { version: 1, values: BASE, by: "seed:trader.env", previous: null },
  };
});

function writtenState(key: string): Record<string, unknown> {
  const w = db.writes.find((x) => x.sql.startsWith("INSERT INTO engine_state") && x.params[0] === key);
  expect(w, key).toBeDefined();
  return JSON.parse(String(w!.params[1]));
}

function auditKinds(): string[] {
  return db.writes.filter((x) => x.sql.startsWith("INSERT INTO risk_events")).map((x) => String(x.params[0]));
}

describe("decimal helpers", () => {
  it("compares decimal strings without floats", () => {
    expect(svc.cmpDec("0.00015", "0.0002")).toBe(-1);
    expect(svc.cmpDec("10", "9.99999999")).toBe(1);
    expect(svc.cmpDec("1.50", "1.5")).toBe(0);
    expect(svc.cmpDec("0010", "10.0")).toBe(0);
    expect(svc.normalizeDec("002.5000")).toBe("2.5");
  });
});

describe("validateSettings", () => {
  it("keeps the same keys as the engine's TUNABLE", () => {
    expect(svc.TUNABLE_KEYS).toEqual(ENGINE_TUNABLE);
  });

  it("merges changes onto the current values and normalizes", () => {
    const next = svc.validateSettings({ slippage_bps: "05.50", risk_max_symbol_weight: "0.60" }, BASE);
    expect(next).toEqual({ ...BASE, slippage_bps: "5.5", risk_max_symbol_weight: "0.6" });
    expect(svc.diffSettings(BASE, next)).toEqual({
      slippage_bps: ["5", "5.5"],
      risk_max_symbol_weight: ["0.5", "0.6"],
    });
    // 같은 값(표기만 다른 것)은 바뀐 것으로 보지 않는다
    expect(svc.diffSettings(BASE, svc.validateSettings({ slippage_bps: "5.000" }, BASE))).toEqual({});
  });

  it("drops old stock-era keys that the engine no longer knows", () => {
    const old = { ...BASE, entry_cutoff: "15:00:00", eod_exit: "15:15:00", universe_mode: "fixed" };
    const next = svc.validateSettings({}, old);
    expect(Object.keys(next)).toEqual(ENGINE_TUNABLE);
    expect(() => svc.validateSettings({ eod_exit: "15:15" }, BASE)).toThrowError(/바꿀 수 없는/);
  });

  it("checks the rebalance weight limits", () => {
    expect(svc.validateSettings({ risk_max_open_positions: "3" }, BASE)).toMatchObject({ risk_max_open_positions: "3" });
    expect(svc.validateSettings({ risk_max_open_positions: null }, BASE)).toMatchObject({ risk_max_open_positions: null });
    const bad: Record<string, unknown>[] = [
      { risk_max_symbol_weight: "0" },
      { risk_max_symbol_weight: "1.01" },
      { risk_max_symbol_weight: null }, // 필수
      { risk_max_total_weight: "0.4" }, // 종목별(0.5) > 전체
      { risk_max_total_weight: "2" },
      { risk_max_open_positions: "0" },
      { risk_max_open_positions: "2.5" },
    ];
    for (const v of bad) expect(() => svc.validateSettings(v, BASE), JSON.stringify(v)).toThrowError();
  });

  it("rejects unknown keys, bad formats, ranges and broken relations", () => {
    const bad: Record<string, unknown>[] = [
      { paper_initial_cash: "1" },
      { database_url: "x" },
      { commission_rate_buy: "1" },
      { commission_rate_buy: "0.015%" },
      { commission_rate_buy: null }, // 필수 값은 비울 수 없다
      { participation_rate: "0" },
      { risk_daily_loss_limit: "0" },
      { risk_daily_loss_limit: "-1" },
      { fee_rounding: "up" },
      { slippage_bps: "1000" },
      { slippage_bps: 5 },
      { strategy_order_value: "7000000" }, // > 1회 주문 한도 600만
      { risk_max_order_value: "7000000" }, // > 종목 보유 한도 600만
      { risk_max_position_value: "1000000" }, // < 1회 주문 한도
    ];
    for (const v of bad) {
      expect(() => svc.validateSettings(v, BASE), JSON.stringify(v)).toThrowError();
    }
  });
});

describe("control actions", () => {
  it("halt writes the same killswitch shape as the engine CLI and audits", async () => {
    await svc.halt("  테스트 정지  ", "web:owner");
    expect(writtenState("killswitch")).toMatchObject({ halted: true, reason: "테스트 정지" });
    expect(auditKinds()).toEqual(["HALT"]);
  });

  it("resume refuses when not halted, otherwise clears and audits", async () => {
    await expect(svc.resume("web:owner", "")).rejects.toMatchObject({ status: 409, code: "NOT_HALTED" });
    db.state.killswitch = { halted: true, reason: "manual" };
    await svc.resume("web:owner", "확인 완료");
    expect(writtenState("killswitch")).toMatchObject({ halted: false });
    expect(auditKinds()).toEqual(["RESUME"]);
  });

  it("strategy switch bumps the version and keeps other strategies", async () => {
    db.state.strategy_switches = { version: 4, values: { c1_trend: false } };
    await svc.setStrategy("c2_momentum", false, "web:owner");
    expect(writtenState("strategy_switches")).toMatchObject({
      version: 5,
      values: { c1_trend: false, c2_momentum: false },
      by: "web:owner",
    });
    expect(auditKinds()).toEqual(["STRATEGY_OFF"]);
    await expect(svc.setStrategy("unknown", true, "web:owner")).rejects.toMatchObject({ status: 404 });
  });

  it("settings update saves the full values as the next version with the previous kept", async () => {
    const r = await svc.updateSettings({ risk_min_risk_reward: "1.2", risk_max_open_positions: "2" }, "web:owner");
    expect(r.version).toBe(2);
    const doc = writtenState("settings");
    expect(doc).toMatchObject({
      version: 2,
      by: "web:owner",
      values: { ...BASE, risk_min_risk_reward: "1.2", risk_max_open_positions: "2" },
      previous: { version: 1, values: BASE },
    });
    expect(auditKinds()).toEqual(["SETTINGS_CHANGE"]);
    const audit = db.writes.find((w) => w.sql.startsWith("INSERT INTO risk_events"))!;
    expect(JSON.parse(String(audit.params[1])).diff).toEqual({
      risk_min_risk_reward: ["1.5", "1.2"],
      risk_max_open_positions: [null, "2"],
    });
  });

  it("settings update refuses no-op changes and works before the engine moved settings to the DB", async () => {
    await expect(svc.updateSettings({ slippage_bps: "5.0" }, "web:owner")).rejects.toMatchObject({ status: 400, code: "NO_CHANGE" });
    db.state = { settings_effective: { effective: BASE } }; // 옛 엔진 (settings 없음)
    await expect(svc.updateSettings({ slippage_bps: "6" }, "web:owner")).rejects.toMatchObject({ status: 409, code: "ENGINE_NOT_READY" });
    expect(db.writes).toEqual([]);
  });

  it("fills keys missing from an older DB doc with the engine's applied values", async () => {
    // 주식 시절 DB 설정: 비중 한도가 없고 예전 키(eod_exit)가 남아 있다
    const { risk_max_symbol_weight: _s, risk_max_total_weight: _t, ...rest } = BASE;
    db.state.settings = { version: 1, values: { ...rest, eod_exit: "15:15:00" }, previous: null };
    await svc.updateSettings({ risk_max_open_positions: "3" }, "web:owner");
    const doc = writtenState("settings");
    expect(doc).toMatchObject({ version: 2, values: { ...BASE, risk_max_open_positions: "3" } });
    expect(Object.keys(doc.values as object)).not.toContain("eod_exit");
  });

  it("revert drops old keys from the previous values", async () => {
    db.state.settings = {
      version: 3,
      values: { ...BASE, slippage_bps: "9" },
      previous: { version: 2, values: { ...BASE, eod_exit: "15:15:00" } },
    };
    const r = await svc.revertSettings("web:owner");
    expect(r).toMatchObject({ version: 4, restored: 2, values: BASE });
  });

  it("revert restores the previous values as a new version", async () => {
    await expect(svc.revertSettings("web:owner")).rejects.toMatchObject({ status: 409, code: "NO_PREVIOUS" });
    db.state.settings = {
      version: 7,
      values: { ...BASE, slippage_bps: "9" },
      previous: { version: 6, values: BASE },
    };
    const r = await svc.revertSettings("web:owner");
    expect(r).toMatchObject({ version: 8, restored: 6, values: BASE });
    expect(writtenState("settings")).toMatchObject({
      version: 8,
      values: BASE,
      previous: { version: 7, values: { ...BASE, slippage_bps: "9" } },
    });
    expect(auditKinds()).toEqual(["SETTINGS_REVERT"]);
  });

  it("only ever writes engine_state and risk_events", async () => {
    db.state.killswitch = { halted: true };
    await svc.halt("x", "web:owner");
    await svc.resume("web:owner", "");
    await svc.setStrategy("c1_trend", true, "web:owner");
    await svc.updateSettings({ slippage_bps: "6" }, "web:owner");
    for (const w of db.writes) {
      expect(w.sql).toMatch(/^INSERT INTO (engine_state|risk_events) /);
    }
  });
});
