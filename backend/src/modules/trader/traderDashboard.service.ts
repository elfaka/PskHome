import { TtlCache } from "../../lib/ttlCache.js";
import { traderQuery, utcIso } from "./traderDb.js";
import type {
  PerformanceDays,
  TraderCosts,
  TraderDecision,
  TraderFill,
  TraderOrder,
  TraderPerformanceRow,
  TraderSummary,
} from "./trader.types.js";

/**
 * 자동매매 대시보드 — 엔진 DB 를 읽기만 한다.
 * 금액 계산(평가금액·손익)은 SQL DECIMAL 로 한다. JS number 로 바꾸지 않는다.
 */

type Row = Record<string, unknown>;

const str = (v: unknown): string | null => (v == null ? null : String(v));
const reqStr = (v: unknown): string => String(v ?? "");

function json(v: unknown): unknown {
  if (typeof v !== "string") return v ?? null;
  try {
    return JSON.parse(v);
  } catch {
    return v;
  }
}

/**
 * 비율을 SQL DECIMAL 로 나눠 문자열로 받는다 (JS 에서 나누지 않는다).
 * 분모가 없거나 0 이면 null.
 */
export async function ratios(pairs: [string | null, string | null][]): Promise<(string | null)[]> {
  const idx: number[] = [];
  const params: string[] = [];
  pairs.forEach(([a, b], i) => {
    if (a != null && b != null && !/^-?0*(.0*)?$/.test(b)) {
      idx.push(i);
      params.push(a, b);
    }
  });
  const out: (string | null)[] = pairs.map(() => null);
  if (idx.length === 0) return out;
  const cols = idx.map((_, k) => `ROUND(CAST(? AS DECIMAL(30,8)) / CAST(? AS DECIMAL(30,8)), 6) AS r${k}`).join(", ");
  const [row] = await traderQuery<Row>(`SELECT ${cols}`, params);
  idx.forEach((i, k) => {
    out[i] = str(row?.[`r${k}`]);
  });
  return out;
}

export async function effectiveSettings(): Promise<Record<string, string | null>> {
  const [row] = await traderQuery<Row>("SELECT `value` FROM engine_state WHERE `key` = 'settings_effective'");
  const v = json(row?.value) as { effective?: Record<string, string | null> } | null;
  return v?.effective ?? {};
}

export function clampLimit(raw: unknown, fallback = 50): number {
  const n = Number(raw);
  if (!Number.isInteger(n) || n < 1) return fallback;
  return Math.min(n, 200);
}

async function accountId(name: string): Promise<{ id: number; name: string; broker: string; createdAt: string | null } | null> {
  const rows = await traderQuery<Row>("SELECT id, name, broker, created_at FROM accounts WHERE name = ?", [name]);
  const r = rows[0];
  return r ? { id: Number(r.id), name: reqStr(r.name), broker: reqStr(r.broker), createdAt: utcIso(str(r.created_at)) } : null;
}

/** 현금 = 현금 원장 합계 (별칭 c, 파라미터: 계좌 id) */
const CASH_FROM = "(SELECT COALESCE(SUM(amount), 0) AS cash FROM cash_ledger WHERE account_id = ?) c";
/** 보유 평가금액 = 종목별 마지막 시세 × 수량, missing = 시세가 없는 종목 수 (별칭 m, 파라미터: 계좌 id) */
const MARKET_VALUE_FROM = `(
         SELECT COALESCE(SUM(p.qty * q.price), 0) AS mv,
                COALESCE(SUM(CASE WHEN q.price IS NULL THEN 1 ELSE 0 END), 0) AS missing
           FROM positions p
           LEFT JOIN quotes q ON q.id = (SELECT id FROM quotes WHERE symbol = p.symbol ORDER BY ts DESC, id DESC LIMIT 1)
          WHERE p.account_id = ? AND p.qty <> 0
       ) m`;
/** 총자산 — 시세가 빠진 보유 종목이 있으면 NULL */
const EQUITY_EXPR = "CASE WHEN m.missing = 0 THEN c.cash + m.mv END";

/**
 * 지금 총자산만 (평가금액 추이 `/trader/equity` 용). getSummary 의 equity 와 같은 SQL 이다.
 * 계좌가 아직 없으면 null.
 */
export async function getCurrentEquity(accountName: string): Promise<string | null> {
  const acc = await accountId(accountName);
  if (!acc) return null;
  const [row] = await traderQuery<Row>(
    `SELECT ${EQUITY_EXPR} AS equity FROM ${CASH_FROM} CROSS JOIN ${MARKET_VALUE_FROM}`,
    [acc.id, acc.id]
  );
  return str(row?.equity);
}

export async function getSummary(accountName: string): Promise<TraderSummary> {
  // 서로 의존하지 않는 조회는 한 번에 보낸다 (풀 3개 — 넘치는 것은 풀에서 기다린다)
  const [[killRow], [lastQuote], [lastDecision], acc] = await Promise.all([
    traderQuery<Row>("SELECT `value`, updated_at FROM engine_state WHERE `key` = 'killswitch'"),
    traderQuery<Row>("SELECT MAX(ts) AS t FROM quotes"),
    traderQuery<Row>("SELECT MAX(ts) AS t FROM strategy_decisions"),
    accountId(accountName),
  ]);
  const kill = (json(killRow?.value) ?? {}) as { halted?: boolean; reason?: string };
  const base = {
    killswitch: {
      halted: Boolean(kill.halted),
      reason: kill.reason ?? null,
      updatedAt: utcIso(str(killRow?.updated_at)),
    },
    lastQuoteAt: utcIso(str(lastQuote?.t)),
    lastDecisionAt: utcIso(str(lastDecision?.t)),
  };

  if (!acc) {
    return {
      account: null, cash: null, marketValue: null, equity: null, dayStartEquity: null, dayPnl: null,
      initialCash: null, cumReturn: null, dailyLossLimit: null, lossUsage: null, maxPositionValue: null,
      positions: [], openOrders: 0, ...base,
    };
  }

  const [positions, [totals], [open], eff] = await Promise.all([
    // 종목별 마지막 시세로 평가 (시세가 없으면 평가금액 null)
    traderQuery<Row>(
      `SELECT p.symbol, p.qty, p.avg_price, p.realized_pnl,
              q.price AS last_price, q.ts AS last_ts,
              p.qty * q.price AS market_value,
              (q.price - p.avg_price) * p.qty AS unrealized
         FROM positions p
         LEFT JOIN quotes q ON q.id = (SELECT id FROM quotes WHERE symbol = p.symbol ORDER BY ts DESC, id DESC LIMIT 1)
        WHERE p.account_id = ? AND p.qty <> 0
        ORDER BY p.symbol`,
      [acc.id]
    ),
    traderQuery<Row>(
      `SELECT c.cash,
              dep.initial AS initial_cash,
              m.mv AS market_value,
              ${EQUITY_EXPR} AS equity,
              d.start_equity,
              CASE WHEN m.missing = 0 AND d.start_equity IS NOT NULL THEN c.cash + m.mv - d.start_equity END AS day_pnl
         FROM ${CASH_FROM}
         CROSS JOIN (SELECT COALESCE(SUM(amount), 0) AS initial FROM cash_ledger WHERE account_id = ? AND kind = 'DEPOSIT') dep
         CROSS JOIN ${MARKET_VALUE_FROM}
         LEFT JOIN daily_equity d
           ON d.account_id = ? AND d.trade_date = DATE(CONVERT_TZ(UTC_TIMESTAMP(), '+00:00', '+09:00'))`,
      [acc.id, acc.id, acc.id, acc.id]
    ),
    traderQuery<Row>(
      "SELECT COUNT(*) AS n FROM orders WHERE account_id = ? AND status IN ('PENDING_NEW','NEW','PARTIALLY_FILLED','PENDING_CANCEL')",
      [acc.id]
    ),
    effectiveSettings(),
  ]);

  const equityStr = str(totals?.equity);
  const initial = str(totals?.initial_cash);
  const dayPnl = str(totals?.day_pnl);
  const lossLimit = eff.risk_daily_loss_limit ?? null;
  const maxPos = eff.risk_max_position_value ?? null;
  const loss = dayPnl != null && dayPnl.startsWith("-") ? dayPnl.slice(1) : dayPnl != null ? "0" : null;
  const gain = equityStr != null && initial != null ? await diff(equityStr, initial) : null;
  const [cumReturn, lossUsage, ...posRatios] = await ratios([
    [gain, initial],
    [loss, lossLimit],
    ...positions.flatMap((p): [string | null, string | null][] => [
      [str(p.market_value), equityStr],
      [str(p.market_value), maxPos],
    ]),
  ]);

  return {
    account: { name: acc.name, broker: acc.broker, createdAt: acc.createdAt },
    cash: str(totals?.cash),
    marketValue: str(totals?.market_value),
    equity: str(totals?.equity),
    dayStartEquity: str(totals?.start_equity),
    dayPnl,
    initialCash: initial,
    cumReturn,
    dailyLossLimit: lossLimit,
    lossUsage,
    maxPositionValue: maxPos,
    positions: positions.map((p, i) => ({
      symbol: reqStr(p.symbol),
      qty: reqStr(p.qty),
      avgPrice: reqStr(p.avg_price),
      lastPrice: str(p.last_price),
      lastPriceAt: utcIso(str(p.last_ts)),
      marketValue: str(p.market_value),
      unrealizedPnl: str(p.unrealized),
      realizedPnl: reqStr(p.realized_pnl),
      weight: posRatios[i * 2] ?? null,
      limitUsage: posRatios[i * 2 + 1] ?? null,
    })),
    openOrders: Number(open?.n ?? 0),
    ...base,
  };
}

/** a - b (SQL DECIMAL) */
async function diff(a: string, b: string): Promise<string | null> {
  const [row] = await traderQuery<Row>("SELECT CAST(? AS DECIMAL(24,4)) - CAST(? AS DECIMAL(24,4)) AS d", [a, b]);
  return str(row?.d);
}

export async function listOrders(accountName: string, limit: number): Promise<TraderOrder[]> {
  const rows = await traderQuery<Row>(
    `SELECT o.* FROM orders o JOIN accounts a ON a.id = o.account_id
      WHERE a.name = ? ORDER BY o.id DESC LIMIT ?`,
    [accountName, limit]
  );
  return rows.map((r) => ({
    clientOrderId: reqStr(r.client_order_id),
    symbol: reqStr(r.symbol),
    side: reqStr(r.side),
    orderType: reqStr(r.order_type),
    qty: reqStr(r.qty),
    limitPrice: str(r.limit_price),
    status: reqStr(r.status),
    filledQty: reqStr(r.filled_qty),
    avgFillPrice: str(r.avg_fill_price),
    strategyId: str(r.strategy_id),
    rejectReason: str(r.reject_reason),
    createdAt: utcIso(str(r.created_at)),
    updatedAt: utcIso(str(r.updated_at)),
  }));
}

export async function listFills(accountName: string, limit: number): Promise<TraderFill[]> {
  const rows = await traderQuery<Row>(
    `SELECT f.*, o.client_order_id FROM fills f
       JOIN orders o ON o.id = f.order_id JOIN accounts a ON a.id = o.account_id
      WHERE a.name = ? ORDER BY f.id DESC LIMIT ?`,
    [accountName, limit]
  );
  return rows.map((r) => ({
    execId: reqStr(r.exec_id),
    clientOrderId: reqStr(r.client_order_id),
    symbol: reqStr(r.symbol),
    side: reqStr(r.side),
    qty: reqStr(r.qty),
    price: reqStr(r.price),
    commission: reqStr(r.commission),
    tax: reqStr(r.tax),
    slippage: reqStr(r.slippage),
    ts: utcIso(str(r.ts)),
  }));
}

export async function listDecisions(
  limit: number,
  opts: { strategy?: string; signalsOnly?: boolean } = {}
): Promise<TraderDecision[]> {
  const where: string[] = [];
  const params: unknown[] = [];
  if (opts.strategy) {
    where.push("strategy_id = ?");
    params.push(opts.strategy);
  }
  if (opts.signalsOnly) where.push("action IN ('BUY','SELL','EXIT')");
  const rows = await traderQuery<Row>(
    `SELECT * FROM strategy_decisions ${where.length ? `WHERE ${where.join(" AND ")}` : ""} ORDER BY id DESC LIMIT ?`,
    [...params, limit]
  );
  return rows.map((r) => {
    const inputs = json(r.inputs) as {
      components?: Record<string, unknown>;
      parts?: Record<string, Record<string, unknown>>;
      fast_ma?: unknown;
      slow_ma?: unknown;
      diff?: unknown;
    } | null;
    const parts = inputs?.parts && typeof inputs.parts === "object"
      ? Object.fromEntries(
          Object.entries(inputs.parts).map(([k, p]) => [
            k,
            { points: str(p?.points), max: str(p?.max), note: reqStr(p?.note), available: Boolean(p?.available) },
          ])
        )
      : null;
    const ma = inputs && ("fast_ma" in inputs || "slow_ma" in inputs)
      ? { fast: str(inputs.fast_ma), slow: str(inputs.slow_ma), diff: str(inputs.diff) }
      : null;
    const invalidation = json(r.invalidation);
    return {
      id: Number(r.id),
      ts: utcIso(str(r.ts)),
      barTs: utcIso(str(r.bar_ts)),
      strategyId: reqStr(r.strategy_id),
      symbol: reqStr(r.symbol),
      action: reqStr(r.action),
      reason: reqStr(r.reason),
      shadow: Boolean(Number(r.shadow ?? 0)),
      score: str(r.score),
      confidence: str(r.confidence),
      riskResult: str(r.risk_result),
      riskReason: str(r.risk_reason),
      clientOrderId: str(r.client_order_id),
      entryPrice: str(r.entry_price),
      stopLoss: str(r.stop_loss),
      takeProfit: str(r.take_profit),
      riskReward: str(r.risk_reward),
      reasons: (json(r.reasons) as string[] | null) ?? null,
      components: inputs?.components ?? null,
      parts,
      ma,
      invalidation: Array.isArray(invalidation) ? invalidation.map(String) : null,
      validUntil: utcIso(str(r.valid_until)),
    };
  });
}

// ── 신호 성과 ────────────────────────────────────────────────────────────────

/** 기준선을 분 단위로 구하는 기간 (장마감은 그날 마지막 봉, rule 은 기준선 없음) */
const BASELINE_MINUTES: [string, number][] = [
  ["5m", 5],
  ["15m", 15],
  ["30m", 30],
];

/** ?days= → 5 · 20 · 전체("all", 값 없음). 그 밖은 null (400) */
export function parsePerformanceDays(v: unknown): PerformanceDays | null {
  if (v == null || v === "") return "all";
  if (v === "5") return 5;
  if (v === "20") return 20;
  return null;
}

const DECIMAL_TEXT = /^\d+(\.\d+)?$/;
/** settings_effective 값 → SQL 파라미터 (숫자 형식이 아니면 null → 비용 null) */
const rate = (v: string | null | undefined): string | null => (v != null && DECIMAL_TEXT.test(v.trim()) ? v.trim() : null);

/**
 * 1분봉 기준선 CTE — 그 전략이 매수 신호를 낸 종목·KST 거래일(`sig_days`)의 1분봉마다 "여기서 샀다면"의 수익률.
 * b0 = 그날 아무 1분봉, b1 = 같은 날 b0 + N분 봉(없으면 빠진다) / 장마감은 그날 마지막 봉(b0 가 마지막 봉이면 빠진다).
 * 수익률 = b1 종가 / b0 종가 − 1. 봉은 start_ts 범위로 거른다 (PK(symbol, interval_s, start_ts) 를 탄다).
 */
const BASELINE_CTES = `
  bd AS (SELECT DISTINCT symbol, kd FROM sig_days),
  b AS (
    SELECT x.symbol, x.kd, bars.start_ts, bars.close
      FROM bd x
      JOIN bars ON bars.symbol = x.symbol AND bars.interval_s = 60
               AND bars.start_ts >= x.kd - INTERVAL 9 HOUR AND bars.start_ts < x.kd + INTERVAL 15 HOUR
     WHERE bars.close > 0
  ),
  last_bar AS (SELECT symbol, kd, MAX(start_ts) AS last_ts FROM b GROUP BY symbol, kd),
  r AS (
${BASELINE_MINUTES.map(
  ([h, m]) => `    SELECT '${h}' AS horizon, b0.symbol, b0.kd, b1.close / b0.close - 1 AS ret
      FROM b b0 JOIN b b1 ON b1.symbol = b0.symbol AND b1.kd = b0.kd AND b1.start_ts = b0.start_ts + INTERVAL ${m} MINUTE`
).join("\n    UNION ALL\n")}
    UNION ALL
    SELECT 'close' AS horizon, b0.symbol, b0.kd, l.close / b0.close - 1 AS ret
      FROM b b0
      JOIN last_bar m ON m.symbol = b0.symbol AND m.kd = b0.kd AND b0.start_ts < m.last_ts
      JOIN b l ON l.symbol = m.symbol AND l.kd = m.kd AND l.start_ts = m.last_ts
  ),
  base AS (
    SELECT s.strategy_id, r.horizon, AVG(r.ret) AS baseline, COUNT(*) AS cnt
      FROM sig_days s JOIN r ON r.symbol = s.symbol AND r.kd = s.kd
     GROUP BY s.strategy_id, r.horizon
  )`;

/** 엔진이 비용을 이미 뺀 "규칙대로" 행 — rule(1분봉 ATR) · rule15m(15분봉 ATR, 측정만) */
const RULE_HORIZONS = "('rule', 'rule15m')";

/** 매수 = 비용 뒤 평균 (규칙대로 행은 엔진이 이미 비용을 뺐다), 매도·청산 = null */
const NET_AVG = `CASE WHEN g.action = 'BUY' THEN CASE WHEN g.horizon IN ${RULE_HORIZONS} THEN g.avg_ret ELSE g.avg_ret - c.cost END END`;

/** 대시보드가 60초마다 부른다 — 기간별로 60초 캐시 (기준선이 1분봉을 훑는다) */
const performanceCache = new TtlCache<TraderPerformanceRow[]>(60_000);

/** 테스트용 */
export function clearPerformanceCache(): void {
  performanceCache.clear();
  costsCache.clear();
}

/**
 * 신호 성과 — 전략 × 신호 × 기간(5m·15m·30m·close·rule·rule15m)별.
 * - 매수 5분~장마감: 왕복 비용(settings_effective: 매수·매도 수수료 + 매도 세금 + 슬리피지 × 2)을 뺀 평균·승률, 1분봉 기준선 대비
 * - 매수 rule·rule15m(규칙대로, 1분봉·15분봉 ATR): 엔진이 이미 비용을 뺀 순수익 → 다시 빼지 않는다
 * - 매도·청산: "판 뒤 피한 손실"이라 비용을 빼지 않는다 (net = null, t값은 그대로 평균으로)
 * 기간: 신호의 KST 거래일이 signal_performance 에 있는 최근 N 거래일 안. 모든 계산은 SQL DECIMAL
 * (표준편차·t값의 제곱근만 DOUBLE 이라 DECIMAL 로 되돌린다).
 */
export async function getPerformance(days: PerformanceDays = "all"): Promise<TraderPerformanceRow[]> {
  return performanceCache.get(String(days), () => loadPerformance(days));
}

async function loadPerformance(days: PerformanceDays): Promise<TraderPerformanceRow[]> {
  const eff = await effectiveSettings();
  const costParams = [eff.commission_rate_buy, eff.commission_rate_sell, eff.sell_tax_rate, eff.slippage_bps].map(rate);
  const period =
    days === "all"
      ? ""
      : `
  recent AS (
    SELECT MIN(kd) AS since
      FROM (SELECT DISTINCT DATE(signal_ts + INTERVAL 9 HOUR) AS kd FROM signal_performance ORDER BY kd DESC LIMIT ?) t
  ),`;
  const periodWhere = days === "all" ? "" : "WHERE DATE(p.signal_ts + INTERVAL 9 HOUR) >= (SELECT since FROM recent)";
  const rows = await traderQuery<Row>(
    `WITH
  c AS (
    SELECT CAST(? AS DECIMAL(20,10)) + CAST(? AS DECIMAL(20,10)) + CAST(? AS DECIMAL(20,10))
           + 2 * CAST(? AS DECIMAL(20,10)) / 10000 AS cost
  ),${period}
  sig AS (
    SELECT d.strategy_id, d.action, p.symbol, p.horizon, p.status, p.return_pct, p.mfe_pct, p.mae_pct,
           DATE(p.signal_ts + INTERVAL 9 HOUR) AS kd
      FROM signal_performance p JOIN strategy_decisions d ON d.id = p.decision_id
     ${periodWhere}
  ),
  g AS (
    SELECT s.strategy_id, s.action, s.horizon,
           SUM(s.status = 'DONE') AS n,
           AVG(CASE WHEN s.status = 'DONE' THEN s.return_pct END) AS avg_ret,
           AVG(CASE WHEN s.status = 'DONE' THEN (s.return_pct > 0) END) AS win_rate,
           AVG(CASE WHEN s.status = 'DONE' THEN (s.return_pct > c.cost) END) AS win_after_cost,
           AVG(CASE WHEN s.status = 'DONE' THEN s.mfe_pct END) AS avg_mfe,
           AVG(CASE WHEN s.status = 'DONE' THEN s.mae_pct END) AS avg_mae,
           CAST(STDDEV_SAMP(CASE WHEN s.status = 'DONE' THEN s.return_pct END) AS DECIMAL(20,8)) AS sd,
           MIN(CASE WHEN s.status = 'DONE' THEN s.return_pct END) AS worst,
           SUM(s.status = 'PENDING') AS pending
      FROM sig s CROSS JOIN c
     GROUP BY s.strategy_id, s.action, s.horizon
  ),
  dd AS (
    SELECT s.strategy_id, s.action, s.horizon, s.kd,
           AVG(CASE WHEN s.action = 'BUY' AND s.horizon NOT IN ${RULE_HORIZONS} THEN s.return_pct - c.cost ELSE s.return_pct END) AS r
      FROM sig s CROSS JOIN c
     WHERE s.status = 'DONE'
     GROUP BY s.strategy_id, s.action, s.horizon, s.kd
  ),
  dg AS (
    SELECT strategy_id, action, horizon, COUNT(*) AS days, AVG(r) AS m,
           CAST(STDDEV_SAMP(r) AS DECIMAL(20,8)) AS dsd
      FROM dd GROUP BY strategy_id, action, horizon
  ),
  sig_days AS (
    SELECT DISTINCT strategy_id, symbol, kd FROM sig
     WHERE action = 'BUY' AND horizon IN ('5m', '15m', '30m', 'close')
  ),${BASELINE_CTES}
SELECT g.strategy_id, g.action, g.horizon, g.n, g.avg_ret, g.win_rate, g.avg_mfe, g.avg_mae, g.pending, g.sd, g.worst,
       CASE WHEN g.action = 'BUY' AND g.horizon NOT IN ${RULE_HORIZONS} THEN c.cost END AS cost_pct,
       ${NET_AVG} AS net_avg,
       CASE WHEN g.action = 'BUY' THEN CASE WHEN g.horizon IN ${RULE_HORIZONS} THEN g.win_rate ELSE g.win_after_cost END END AS net_win,
       CASE WHEN g.n >= 2 AND g.sd > 0
            THEN CAST((CASE WHEN g.action = 'BUY' THEN ${NET_AVG} ELSE g.avg_ret END) / (g.sd / SQRT(g.n)) AS DECIMAL(12,4))
       END AS t_stat,
       COALESCE(dg.days, 0) AS days,
       CASE WHEN dg.days >= 2 AND dg.dsd > 0 THEN CAST(dg.m / (dg.dsd / SQRT(dg.days)) AS DECIMAL(12,4)) END AS day_t,
       base.baseline, base.cnt AS baseline_n,
       g.avg_ret - base.baseline AS edge
  FROM g
  CROSS JOIN c
  LEFT JOIN dg ON dg.strategy_id = g.strategy_id AND dg.action = g.action AND dg.horizon = g.horizon
  LEFT JOIN base ON g.action = 'BUY' AND base.strategy_id = g.strategy_id AND base.horizon = g.horizon
 ORDER BY g.strategy_id, g.action, FIELD(g.horizon, '5m', '15m', '30m', 'close', 'rule', 'rule15m')`,
    days === "all" ? costParams : [...costParams, days]
  );
  return rows.map((r) => ({
    strategyId: reqStr(r.strategy_id),
    action: reqStr(r.action),
    horizon: reqStr(r.horizon),
    count: Number(r.n ?? 0),
    avgReturnPct: str(r.avg_ret),
    winRate: str(r.win_rate),
    avgMfePct: str(r.avg_mfe),
    avgMaePct: str(r.avg_mae),
    pending: Number(r.pending ?? 0),
    costPct: str(r.cost_pct),
    netAvgReturnPct: str(r.net_avg),
    netWinRate: str(r.net_win),
    stdevPct: str(r.sd),
    worstPct: str(r.worst),
    tStat: str(r.t_stat),
    days: Number(r.days ?? 0),
    dayTStat: str(r.day_t),
    baselinePct: str(r.baseline),
    baselineCount: str(r.baseline_n),
    edgePct: str(r.edge),
  }));
}

/** inputs.book 의 값 (엔진이 Decimal 을 문자열로, 없음은 JSON null 로 남긴다) */
const bookDec = (key: string, scale = 4) =>
  `CAST(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.inputs, '$.book.${key}')), 'null') AS DECIMAL(20,${scale}))`;
const bookFlag = (key: string) => `JSON_UNQUOTE(JSON_EXTRACT(d.inputs, '$.book.${key}'))`;

// 호가 비용 평균은 분 단위로 거의 바뀌지 않는다 — quotes 를 읽는 무거운 조회라 5분 캐시
const costsCache = new TtlCache<TraderCosts>(5 * 60_000);

/**
 * 비용 실측 — 전략별 매수 신호(그림자 포함)의 실제 호가 비용과 설정 슬리피지 비교. 기간은 신호 성과와 같은 최근 N 거래일(매수 판단 기준).
 * 호가 기록(inputs.book)이 없는 신호는 그 봉 안 마지막 quotes 의 최우선 호가로 반 스프레드만 계산한다 (봉 = bar_ts ~ +60초).
 * 모든 계산은 SQL DECIMAL.
 */
export async function getCosts(days: PerformanceDays = "all"): Promise<TraderCosts> {
  return costsCache.get(String(days), () => loadCosts(days));
}

async function loadCosts(days: PerformanceDays): Promise<TraderCosts> {
  const eff = await effectiveSettings();
  const slip = rate(eff.slippage_bps);
  const period =
    days === "all"
      ? ""
      : `
  recent AS (
    SELECT MIN(kd) AS since
      FROM (SELECT DISTINCT DATE(bar_ts + INTERVAL 9 HOUR) AS kd FROM strategy_decisions WHERE action = 'BUY' ORDER BY kd DESC LIMIT ?) t
  ),`;
  const periodWhere = days === "all" ? "" : "AND DATE(d.bar_ts + INTERVAL 9 HOUR) >= (SELECT since FROM recent)";
  const rows = await traderQuery<Row>(
    `WITH${period}
  b AS (
    SELECT d.id, d.strategy_id, d.symbol, d.bar_ts,
           ${bookDec("half_spread_bp")} AS hs,
           ${bookDec("sweep_bp")} AS sw,
           ${bookFlag("full")} AS full_flag,
           ${bookFlag("level1")} AS level1_flag,
           ${bookDec("age_s", 3)} AS age
      FROM strategy_decisions d
     WHERE d.action = 'BUY' ${periodWhere}
  ),
  -- 호가 기록 없는 신호의 그 봉 안 quotes. 신호마다 (symbol, ts) 범위만 읽게 하려고:
  -- · 종목 조건을 등호가 아닌 범위로 쓴다 — 등호면 MySQL 이 symbol 만으로 찾고 ts 는 그 종목 전체 행을 걸러 낸다
  --   (운영 규모에서 신호당 40ms, 5초 한도 초과). 범위면 신호마다 (symbol, ts) 범위 스캔을 다시 계획한다
  -- · 힌트로 b 를 먼저 만들고(NO_MERGE) b → q 순서·해시 조인 금지(NO_BNL) — 없으면 해시 조인을 골라 수십 초 걸렸다
  qb AS (
    SELECT /*+ NO_MERGE(b) JOIN_ORDER(b, q) NO_BNL(q) */
           b.id AS did, (q.ask - q.bid) / (q.ask + q.bid) * 10000 AS q_hs,
           ROW_NUMBER() OVER (PARTITION BY b.id ORDER BY q.ts DESC, q.id DESC) AS rn
      FROM b
      JOIN quotes q
        ON q.symbol >= b.symbol AND q.symbol <= b.symbol
       AND q.ts >= b.bar_ts AND q.ts < b.bar_ts + INTERVAL 60 SECOND
     WHERE b.hs IS NULL AND q.bid IS NOT NULL AND q.ask IS NOT NULL AND q.ask >= q.bid AND q.bid > 0
  ),
  s AS (
    SELECT b.*, qb.q_hs FROM b LEFT JOIN qb ON qb.did = b.id AND qb.rn = 1
  )
SELECT strategy_id, COUNT(*) AS n,
       SUM(hs IS NOT NULL) AS n_book,
       SUM(hs IS NULL AND q_hs IS NOT NULL) AS n_quote,
       ROUND(AVG(COALESCE(hs, q_hs)), 4) AS half_spread,
       ROUND(AVG(sw), 4) AS sweep,
       MAX(sw) AS worst_sweep,
       ROUND(AVG(CASE WHEN sw IS NOT NULL THEN sw > CAST(? AS DECIMAL(20,4)) END), 4) AS over_rate,
       ROUND(AVG(CASE WHEN full_flag IN ('true', 'false') THEN full_flag = 'true' END), 4) AS full_rate,
       ROUND(AVG(CASE WHEN level1_flag IN ('true', 'false') THEN level1_flag = 'true' END), 4) AS level1_rate,
       ROUND(AVG(age), 3) AS age
  FROM s
 GROUP BY strategy_id
 ORDER BY strategy_id`,
    days === "all" ? [slip] : [days, slip]
  );
  return {
    slippageBps: slip,
    rows: rows.map((r) => ({
      strategyId: reqStr(r.strategy_id),
      signals: Number(r.n ?? 0),
      withBook: Number(r.n_book ?? 0),
      quoteOnly: Number(r.n_quote ?? 0),
      halfSpreadBp: str(r.half_spread),
      sweepBp: str(r.sweep),
      worstSweepBp: str(r.worst_sweep),
      overSlippageRate: str(r.over_rate),
      fullRate: str(r.full_rate),
      level1Rate: str(r.level1_rate),
      avgAgeS: str(r.age),
    })),
  };
}
