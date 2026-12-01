import { HttpError } from "../../lib/httpError.js";
import { traderQuery, withTraderTx, type TraderTx } from "./traderDb.js";

/**
 * 화면 제어 — 엔진 DB 의 engine_state 에 쓰고, 엔진이 감시 루프(약 5초)에서 읽어 반영한다.
 * 엔진과 직접 통신하지 않는다. 형식은 trader/src/trader/control.py · risk/killswitch.py 와 같아야 한다.
 *
 * 쓰는 곳은 engine_state(INSERT·UPDATE)와 risk_events(INSERT, 조작 기록)뿐이다.
 * 금액·비율은 문자열 그대로 검증·저장한다 (JS number 로 바꾸지 않는다).
 *
 * 운영 설정(수수료·한도·비중 한도 등)의 원본은 engine_state `settings` 다 (trader.env 가 아니다).
 *   settings = { version, values: {키: "문자열" | null}, by, at, previous: { version, values } | null }
 * 엔진이 처음 기동할 때 trader.env 값을 옮겨 version 1 을 만든다. 그 전에는 저장할 수 없다 (409 ENGINE_NOT_READY).
 */

const KILLSWITCH = "killswitch";
const SWITCHES = "strategy_switches";
const SETTINGS = "settings";
const EFFECTIVE = "settings_effective";

type Rule =
  | { kind: "rate" } // 0 이상 1 미만
  | { kind: "fraction" } // 0 초과 1 이하
  | { kind: "nonneg"; max?: string }
  | { kind: "positive"; max?: string }
  | { kind: "enum"; values: string[] }
  | { kind: "int"; min: number; max: number; nullable?: boolean }; // 정수 (nullable 이면 null = 제한 없음)

/** DB 에 두고 화면에서 바꾸는 운영 설정. trader/src/trader/control.py 의 TUNABLE 과 같아야 한다. */
export const TUNABLE_RULES: Record<string, Rule> = {
  commission_rate_buy: { kind: "rate" },
  commission_rate_sell: { kind: "rate" },
  sell_tax_rate: { kind: "rate" },
  fee_rounding: { kind: "enum", values: ["down", "half_up"] },
  slippage_bps: { kind: "nonneg", max: "500" },
  participation_rate: { kind: "fraction" },
  strategy_order_value: { kind: "positive" },
  risk_max_order_value: { kind: "positive" },
  risk_max_position_value: { kind: "positive" },
  risk_daily_loss_limit: { kind: "positive" },
  risk_atr_stop_mult: { kind: "positive", max: "20" },
  risk_atr_take_mult: { kind: "positive", max: "50" },
  risk_min_risk_reward: { kind: "positive", max: "20" },
  risk_max_spread_bps: { kind: "positive", max: "1000" },
  risk_max_open_positions: { kind: "int", min: 1, max: 20, nullable: true },
  // 주간 리밸런싱(목표 비중) 매수의 비중 한도 — 평가금액 대비 (코인 P3)
  risk_max_symbol_weight: { kind: "fraction" },
  risk_max_total_weight: { kind: "fraction" },
};

/** null(빈 값)이 "끔·없음"을 뜻하는 설정 */
function nullable(key: string): boolean {
  const r = TUNABLE_RULES[key];
  return r.kind === "int" && Boolean(r.nullable);
}

export const TUNABLE_KEYS = Object.keys(TUNABLE_RULES);

// ── Decimal 문자열 비교 (음이 아닌 수만) ────────────────────────────────────

const DEC = /^\d{1,14}(\.\d{1,8})?$/;

/** "0010.500" → "10.5" */
export function normalizeDec(v: string): string {
  const [i, f = ""] = v.split(".");
  const int = i.replace(/^0+(?=\d)/, "");
  const frac = f.replace(/0+$/, "");
  return frac ? `${int}.${frac}` : int;
}

/** a < b → -1, a = b → 0, a > b → 1 */
export function cmpDec(a: string, b: string): number {
  const [ai, af = ""] = normalizeDec(a).split(".");
  const [bi, bf = ""] = normalizeDec(b).split(".");
  if (ai.length !== bi.length) return ai.length < bi.length ? -1 : 1;
  if (ai !== bi) return ai < bi ? -1 : 1;
  const n = Math.max(af.length, bf.length);
  const x = af.padEnd(n, "0");
  const y = bf.padEnd(n, "0");
  return x === y ? 0 : x < y ? -1 : 1;
}

function checkValue(key: string, raw: string): string {
  const rule = TUNABLE_RULES[key];
  if (rule.kind === "int") {
    const v = raw.trim();
    if (!/^\d{1,3}$/.test(v)) throw bad(`${key}: 정수로 입력하세요.`);
    const n = Number(v); // 화면용 작은 정수(종목 수)라 number 로 비교해도 된다
    if (n < rule.min || n > rule.max) throw bad(`${key}: ${rule.min}~${rule.max} 사이여야 합니다.`);
    return String(n);
  }
  if (rule.kind === "enum") {
    if (!rule.values.includes(raw)) throw bad(`${key}: ${rule.values.join(" | ")} 중 하나여야 합니다.`);
    return raw;
  }
  const v = raw.trim();
  if (!DEC.test(v)) throw bad(`${key}: 숫자(소수점 8자리까지)로 입력하세요.`);
  const n = normalizeDec(v);
  if (rule.kind === "rate" && cmpDec(n, "1") >= 0) throw bad(`${key}: 0 이상 1 미만이어야 합니다. (0.015% → 0.00015)`);
  if (rule.kind === "fraction" && (cmpDec(n, "0") <= 0 || cmpDec(n, "1") > 0))
    throw bad(`${key}: 0 초과 1 이하여야 합니다.`);
  if (rule.kind === "positive" && cmpDec(n, "0") <= 0) throw bad(`${key}: 0 보다 커야 합니다.`);
  if ((rule.kind === "positive" || rule.kind === "nonneg") && rule.max && cmpDec(n, rule.max) > 0)
    throw bad(`${key}: ${rule.max} 이하여야 합니다.`);
  return n;
}

function bad(message: string) {
  return new HttpError(400, "INVALID_SETTINGS", message);
}

export type SettingsValues = Record<string, string | null>;

/**
 * 바꿀 값(changes)을 지금 값(current)에 합쳐 전체를 검증한다. 동시 보유 종목 수는 null 이면 제한 없음.
 * 결과에는 TUNABLE 키만 남는다 — 엔진에서 없어진 예전 키(entry_cutoff·eod_exit·universe_*)는 버린다 (엔진이 모르는 키는 거부한다).
 */
export function validateSettings(changes: Record<string, unknown>, current: SettingsValues): SettingsValues {
  const next: SettingsValues = {};
  for (const k of TUNABLE_KEYS) next[k] = current[k] ?? null;
  for (const [k, v] of Object.entries(changes)) {
    if (!(k in TUNABLE_RULES)) throw bad(`바꿀 수 없는 설정입니다: ${k}`);
    const rule = TUNABLE_RULES[k];
    if (v == null || v === "") {
      if (!nullable(k) && rule) throw bad(`${k}: 값이 필요합니다.`);
      next[k] = null;
      continue;
    }
    if (typeof v !== "string") throw bad(`${k}: 문자열로 보내야 합니다.`);
    next[k] = checkValue(k, v);
  }
  for (const k of TUNABLE_KEYS) {
    if (!nullable(k) && next[k] == null) throw bad(`${k}: 값이 없습니다.`);
  }

  const order = next.strategy_order_value!;
  const maxOrder = next.risk_max_order_value!;
  const maxPos = next.risk_max_position_value!;
  if (cmpDec(order, maxOrder) > 0) throw bad("1회 매수 금액은 1회 주문 한도보다 클 수 없습니다.");
  if (cmpDec(maxOrder, maxPos) > 0) throw bad("1회 주문 한도는 종목 보유 한도보다 클 수 없습니다.");

  if (cmpDec(next.risk_max_symbol_weight!, next.risk_max_total_weight!) > 0)
    throw bad("종목별 최대 비중은 전체 최대 비중보다 클 수 없습니다.");
  // 엔진이 하는 종목 칸 검사(종목별 비중 ≥ 1/종목 수)는 종목 수를 아는 엔진이 다시 한다
  return next;
}

function sameValue(k: string, a: string | null | undefined, b: string | null | undefined): boolean {
  if (a == null || b == null) return a == null && b == null;
  const kind = TUNABLE_RULES[k]?.kind;
  if (kind !== "rate" && kind !== "fraction" && kind !== "nonneg" && kind !== "positive") return a === b;
  if (!DEC.test(a) || !DEC.test(b)) return a === b;
  return cmpDec(a, b) === 0;
}

/** 바뀐 항목만 [전, 후] */
export function diffSettings(before: SettingsValues, after: SettingsValues): Record<string, [string | null, string | null]> {
  const out: Record<string, [string | null, string | null]> = {};
  for (const k of TUNABLE_KEYS) {
    if (!sameValue(k, before[k], after[k])) out[k] = [before[k] ?? null, after[k] ?? null];
  }
  return out;
}

// ── engine_state 읽기·쓰기 ──────────────────────────────────────────────────

type Json = Record<string, unknown>;

function parse(v: unknown): Json | null {
  if (v == null) return null;
  if (typeof v === "object") return v as Json;
  try {
    return JSON.parse(String(v)) as Json;
  } catch {
    return null;
  }
}

async function lockState(tx: TraderTx, key: string): Promise<Json | null> {
  const rows = await tx.query<{ value: unknown }>(
    "SELECT `value` FROM engine_state WHERE `key` = ? FOR UPDATE",
    [key]
  );
  return parse(rows[0]?.value);
}

async function putState(tx: TraderTx, key: string, value: Json, by: string): Promise<void> {
  await tx.query(
    "INSERT INTO engine_state (`key`, `value`, updated_at, updated_by) VALUES (?, ?, UTC_TIMESTAMP(6), ?) AS new " +
      "ON DUPLICATE KEY UPDATE `value` = new.`value`, updated_at = new.updated_at, updated_by = new.updated_by",
    [key, JSON.stringify(value), by.slice(0, 64)]
  );
}

async function audit(tx: TraderTx, kind: string, detail: Json): Promise<void> {
  await tx.query("INSERT INTO risk_events (ts, kind, detail) VALUES (UTC_TIMESTAMP(6), ?, ?)", [
    kind,
    JSON.stringify(detail),
  ]);
}

export async function readState(key: string): Promise<Json | null> {
  const rows = await traderQuery<{ value: unknown }>("SELECT `value` FROM engine_state WHERE `key` = ?", [key]);
  return parse(rows[0]?.value);
}

// ── 조작 ────────────────────────────────────────────────────────────────────

/** 긴급 정지: 신규 주문 차단 + 엔진이 미체결을 일괄 취소한다. 코드 없이 가능 (위험을 줄이는 방향). */
export async function halt(reason: string, by: string): Promise<void> {
  const r = reason.trim().slice(0, 200) || "화면에서 긴급 정지";
  await withTraderTx(async (tx) => {
    await lockState(tx, KILLSWITCH);
    await putState(tx, KILLSWITCH, { halted: true, reason: r, at: new Date().toISOString() }, by);
    await audit(tx, "HALT", { reason: r, by });
  });
}

/** 재개 (킬스위치 해제). 호출하기 전에 2단계 인증을 확인한다. */
export async function resume(by: string, note: string): Promise<void> {
  await withTraderTx(async (tx) => {
    const cur = await lockState(tx, KILLSWITCH);
    if (!cur?.halted) throw new HttpError(409, "NOT_HALTED", "엔진이 중지 상태가 아닙니다.");
    await putState(tx, KILLSWITCH, { halted: false, at: new Date().toISOString() }, by);
    await audit(tx, "RESUME", { by, note: note.trim().slice(0, 200) || null, previous: cur.reason ?? null });
  });
}

async function knownStrategies(): Promise<string[]> {
  const eff = await readState(EFFECTIVE);
  const list = (eff?.info as { strategies?: { id: string }[] } | undefined)?.strategies;
  return Array.isArray(list) ? list.map((s) => String(s.id)) : [];
}

/** 전략 켜기·끄기. 켜기는 호출하기 전에 2단계 인증을 확인한다. */
export async function setStrategy(id: string, enabled: boolean, by: string): Promise<void> {
  const known = await knownStrategies();
  if (!known.includes(id)) throw new HttpError(404, "UNKNOWN_STRATEGY", "엔진에 없는 전략입니다.");
  await withTraderTx(async (tx) => {
    const cur = (await lockState(tx, SWITCHES)) ?? {};
    const values = { ...((cur.values as Record<string, boolean>) ?? {}), [id]: enabled };
    const version = Number(cur.version ?? 0) + 1;
    await putState(tx, SWITCHES, { version, values, by, at: new Date().toISOString() }, by);
    await audit(tx, enabled ? "STRATEGY_ON" : "STRATEGY_OFF", { strategy: id, by });
  });
}

/** 엔진 적용값 (DB 설정에 아직 없는 새 키는 적용값으로 채운다) */
async function engineInfo(): Promise<{ effective: SettingsValues }> {
  const eff = await readState(EFFECTIVE);
  return { effective: (eff?.effective as SettingsValues) ?? {} };
}

function pick(values: SettingsValues): SettingsValues {
  return Object.fromEntries(TUNABLE_KEYS.filter((k) => k in values).map((k) => [k, values[k]]));
}

function notReady() {
  return new HttpError(
    409,
    "ENGINE_NOT_READY",
    "엔진이 아직 운영 설정을 DB 로 옮기지 않았습니다. 새 엔진이 한 번 기동하면(trader.env 값을 옮긴 뒤) 바꿀 수 있습니다."
  );
}

/**
 * 운영 설정을 바꾼다. 보낸 항목만 바꾸고 나머지는 지금 값을 유지한 채 전체를 검증해 새 버전으로 저장한다.
 * 엔진이 다시 검증하고, 통과하면 다음 판단부터 적용한다. 호출하기 전에 2단계 인증을 확인한다.
 */
export async function updateSettings(
  changes: Record<string, unknown>,
  by: string
): Promise<{ version: number; values: SettingsValues }> {
  const { effective } = await engineInfo();
  return withTraderTx(async (tx) => {
    const cur = await lockState(tx, SETTINGS);
    if (!cur) throw notReady();
    // 새로 생긴 키(옛 엔진이 옮긴 설정에 없는 값)는 엔진 적용값으로 채운다
    const before: SettingsValues = { ...pick(effective), ...((cur.values as SettingsValues) ?? {}) };
    const next = validateSettings(changes, before);
    const diff = diffSettings(before, next);
    if (Object.keys(diff).length === 0) throw new HttpError(400, "NO_CHANGE", "바뀐 값이 없습니다.");
    const version = Number(cur.version ?? 0) + 1;
    await putState(
      tx,
      SETTINGS,
      { version, values: next, by, at: new Date().toISOString(), previous: { version: Number(cur.version ?? 0), values: before } },
      by
    );
    await audit(tx, "SETTINGS_CHANGE", { version, by, diff });
    return { version, values: next };
  });
}

/** 직전 설정으로 되돌린다 (그 값을 새 버전으로 저장). 호출하기 전에 2단계 인증을 확인한다. */
export async function revertSettings(by: string): Promise<{ version: number; values: SettingsValues; restored: number }> {
  const { effective } = await engineInfo();
  return withTraderTx(async (tx) => {
    const cur = await lockState(tx, SETTINGS);
    if (!cur) throw notReady();
    const prev = cur.previous as { version?: number; values?: SettingsValues } | null | undefined;
    if (!prev?.values) throw new HttpError(409, "NO_PREVIOUS", "되돌릴 직전 설정이 없습니다.");
    // 새로 생긴 키(옛 엔진이 옮긴 설정에 없는 값)는 엔진 적용값으로 채운다
    const before: SettingsValues = { ...pick(effective), ...((cur.values as SettingsValues) ?? {}) };
    // 직전 값에 엔진에서 없어진 예전 키가 있으면 버린다
    const next = validateSettings(pick(prev.values), before);
    const version = Number(cur.version ?? 0) + 1;
    const restored = Number(prev.version ?? 0);
    await putState(
      tx,
      SETTINGS,
      { version, values: next, by, at: new Date().toISOString(), previous: { version: Number(cur.version ?? 0), values: before } },
      by
    );
    await audit(tx, "SETTINGS_REVERT", { version, by, restored, diff: diffSettings(before, next) });
    return { version, values: next, restored };
  });
}
