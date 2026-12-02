import { traderQuery, utcIso } from "./traderDb.js";
import type { TraderChart, TraderIndicators, TraderStats, TraderTripStats, TraderWeekly } from "./trader.types.js";

/**
 * 그래프·지표 — 종목 차트, 주간 판단, 오늘 통계. 엔진 DB 를 SELECT 로만 읽는다.
 *
 * - 금액·비율은 SQL DECIMAL 로 계산해 문자열로 내려보낸다 (JS number 로 계산하지 않는다)
 * - "오늘"·거래일은 엔진과 같이 KST 09:00 에 바뀐다. KST 09:00 = UTC 00:00 이라 DB(UTC) 의 날짜가 곧 거래일이다
 * - 봉 구간 계산은 UNIX_TIMESTAMP 대신 TIMESTAMPDIFF 를 쓴다 (세션 시간대의 영향을 받지 않는다)
 */

type Row = Record<string, unknown>;

const str = (v: unknown): string | null => (v == null ? null : String(v));
const reqStr = (v: unknown): string => String(v ?? "");

/** 그릴 수 있는 봉 주기 (엔진이 1분·5분봉을 저장한다) */
export const CHART_INTERVALS = [60, 300] as const;
export type ChartInterval = (typeof CHART_INTERVALS)[number];

/** 업비트 원화 마켓 코드 (엔진 trader.market.SYMBOL_PATTERN 과 같다) */
export const SYMBOL_PATTERN = /^KRW-[A-Z0-9]{2,10}$/;

export function isSymbol(v: unknown): v is string {
  return typeof v === "string" && SYMBOL_PATTERN.test(v);
}

export function parseInterval(v: unknown): ChartInterval | null {
  if (v == null || v === "") return 60;
  const n = Number(v);
  return (CHART_INTERVALS as readonly number[]).includes(n) ? (n as ChartInterval) : null;
}

/** JSON 안의 값을 문자열로 (JSON null → SQL NULL) */
function jsonVal(path: string, col = "inputs"): string {
  return `CASE WHEN JSON_TYPE(JSON_EXTRACT(${col}, '${path}')) IN ('NULL') OR JSON_EXTRACT(${col}, '${path}') IS NULL
               THEN NULL ELSE JSON_UNQUOTE(JSON_EXTRACT(${col}, '${path}')) END`;
}

/** 봉 시작 시각 (UTC DATETIME) 을 interval 초 단위로 내린다 */
function bucket(col: string): string {
  return `DATE_ADD('2000-01-01', INTERVAL (TIMESTAMPDIFF(SECOND, '2000-01-01', ${col}) DIV ?) * ? SECOND)`;
}

/** 거래일 시작 (UTC). t 가 속한 거래일(KST 09:00 ~ 다음 날 08:59)의 시작 = UTC 자정 */
const DAY_START = (expr: string) => `CAST(DATE(${expr}) AS DATETIME)`;
const TODAY_UTC = DAY_START("UTC_TIMESTAMP()");

async function accountId(name: string): Promise<number | null> {
  const [r] = await traderQuery<Row>("SELECT id FROM accounts WHERE name = ?", [name]);
  return r ? Number(r.id) : null;
}

async function symbolList(): Promise<string[]> {
  const [eff] = await traderQuery<Row>("SELECT `value` FROM engine_state WHERE `key` = 'settings_effective'");
  let parsed: unknown = eff?.value ?? null;
  if (typeof parsed === "string") {
    try {
      parsed = JSON.parse(parsed);
    } catch {
      parsed = null;
    }
  }
  const fromInfo = (parsed as { info?: { symbols?: unknown } } | null)?.info?.symbols;
  const configured = Array.isArray(fromInfo) ? fromInfo.filter(isSymbol) : [];
  // 지금 설정된 종목을 앞에, 예전에 돌렸던 종목(봉 기록이 있는 것)을 뒤에
  const rows = await traderQuery<Row>("SELECT DISTINCT symbol FROM bars ORDER BY symbol");
  const past = rows.map((r) => reqStr(r.symbol)).filter((s) => isSymbol(s) && !configured.includes(s));
  return [...configured, ...past];
}

function indicatorsOf(r: Row | undefined): TraderIndicators | null {
  if (!r) return null;
  return {
    barTs: utcIso(str(r.bar_ts)),
    close: str(r.i_close),
    vwap: str(r.i_vwap),
    vwapGap: str(r.i_vwap_gap),
    sma20: str(r.i_sma20),
    rsi14: str(r.i_rsi14),
    macdHist: str(r.i_macd_hist),
    atr14: str(r.i_atr14),
    volumeRatio: str(r.i_volume_ratio),
  };
}

const HAS_INDICATORS = "JSON_TYPE(JSON_EXTRACT(inputs, '$.indicators')) = 'OBJECT'";

/**
 * 종목 차트 — 그 종목 봉이 있는 마지막 거래일 하루치 (KST 09:00 부터 24시간).
 * 시세가 끊겨 있어도 마지막 거래일을 보여준다.
 */
export async function getChart(accountName: string, symbol: string, interval: ChartInterval): Promise<TraderChart> {
  const symbols = await symbolList();
  const latestInd = await traderQuery<Row>(
    `SELECT x.*,
            CASE WHEN i_close IS NOT NULL AND i_vwap IS NOT NULL AND CAST(i_vwap AS DECIMAL(24,6)) <> 0
                 THEN ROUND((CAST(i_close AS DECIMAL(24,6)) - CAST(i_vwap AS DECIMAL(24,6))) / CAST(i_vwap AS DECIMAL(24,6)), 6)
            END AS i_vwap_gap
       FROM (
         SELECT bar_ts,
                ${jsonVal("$.indicators.close")} AS i_close, ${jsonVal("$.indicators.vwap")} AS i_vwap,
                ${jsonVal("$.indicators.sma20")} AS i_sma20, ${jsonVal("$.indicators.rsi14")} AS i_rsi14,
                ${jsonVal("$.indicators.macd_hist")} AS i_macd_hist, ${jsonVal("$.indicators.atr14")} AS i_atr14,
                ${jsonVal("$.indicators.volume_ratio")} AS i_volume_ratio
           FROM strategy_decisions WHERE symbol = ? AND ${HAS_INDICATORS}
          ORDER BY id DESC LIMIT 1
       ) x`,
    [symbol]
  );
  const [day] = await traderQuery<Row>(
    `SELECT ${DAY_START("MAX(start_ts)")} AS d0, DATE(MAX(start_ts)) AS kst
       FROM bars WHERE symbol = ? AND interval_s = ?`,
    [symbol, interval]
  );
  const d0 = str(day?.d0);
  const empty: TraderChart = {
    symbol,
    interval,
    tradeDate: null,
    symbols,
    bars: [],
    lines: [],
    fills: [],
    signals: [],
    position: null,
    indicators: indicatorsOf(latestInd[0]),
  };
  if (!d0) return { ...empty, position: await positionOf(accountName, symbol) };
  const range = (col: string) => `${col} >= ? AND ${col} < DATE_ADD(?, INTERVAL 1 DAY)`;

  const bars = await traderQuery<Row>(
    `SELECT start_ts, open, high, low, close, volume FROM bars
      WHERE symbol = ? AND interval_s = ? AND ${range("start_ts")} ORDER BY start_ts LIMIT 1500`,
    [symbol, interval, d0, d0]
  );
  // 1분봉 판단의 지표를 봉 구간의 마지막 값으로
  const lines = await traderQuery<Row>(
    `SELECT t, vwap, sma20 FROM (
       SELECT ${bucket("bar_ts")} AS t,
              ${jsonVal("$.indicators.vwap")} AS vwap, ${jsonVal("$.indicators.sma20")} AS sma20,
              ROW_NUMBER() OVER (PARTITION BY TIMESTAMPDIFF(SECOND, '2000-01-01', bar_ts) DIV ? ORDER BY bar_ts DESC, id DESC) AS rn
         FROM strategy_decisions
        WHERE symbol = ? AND ${range("bar_ts")} AND ${HAS_INDICATORS}
     ) x WHERE rn = 1 ORDER BY t`,
    [interval, interval, interval, symbol, d0, d0]
  );
  const acc = await accountId(accountName);
  const fills = acc
    ? await traderQuery<Row>(
        `SELECT ${bucket("f.ts")} AS t, f.ts, f.side, f.qty, f.price, o.strategy_id
           FROM fills f JOIN orders o ON o.id = f.order_id
          WHERE o.account_id = ? AND f.symbol = ? AND ${range("f.ts")} ORDER BY f.ts, f.id LIMIT 500`,
        [interval, interval, acc, symbol, d0, d0]
      )
    : [];
  const signals = await traderQuery<Row>(
    `SELECT ${bucket("bar_ts")} AS t, ts, strategy_id, action, shadow, risk_result
       FROM strategy_decisions
      WHERE symbol = ? AND action IN ('BUY','SELL','EXIT') AND ${range("bar_ts")}
      ORDER BY bar_ts, id LIMIT 500`,
    [interval, interval, symbol, d0, d0]
  );

  return {
    ...empty,
    tradeDate: str(day?.kst)?.slice(0, 10) ?? null,
    bars: bars.map((b) => ({
      t: utcIso(str(b.start_ts)) ?? "",
      o: reqStr(b.open),
      h: reqStr(b.high),
      l: reqStr(b.low),
      c: reqStr(b.close),
      v: reqStr(b.volume),
    })),
    lines: lines.map((r) => ({ t: utcIso(str(r.t)) ?? "", vwap: str(r.vwap), sma20: str(r.sma20) })),
    fills: fills.map((f) => ({
      t: utcIso(str(f.t)) ?? "",
      ts: utcIso(str(f.ts)),
      side: reqStr(f.side),
      qty: reqStr(f.qty),
      price: reqStr(f.price),
      strategyId: str(f.strategy_id),
    })),
    signals: signals.map((s) => ({
      t: utcIso(str(s.t)) ?? "",
      ts: utcIso(str(s.ts)),
      strategyId: reqStr(s.strategy_id),
      action: reqStr(s.action),
      shadow: Boolean(Number(s.shadow ?? 0)),
      riskResult: str(s.risk_result),
    })),
    position: await positionOf(accountName, symbol),
  };
}

/** 보유 중이면 평균단가와, 마지막으로 체결된 매수 주문의 손절·목표가 */
async function positionOf(accountName: string, symbol: string): Promise<TraderChart["position"]> {
  const [r] = await traderQuery<Row>(
    `SELECT p.qty, p.avg_price,
            (SELECT d.stop_loss FROM orders o JOIN strategy_decisions d ON d.id = o.decision_id
              WHERE o.account_id = p.account_id AND o.symbol = p.symbol AND o.side = 'BUY' AND o.filled_qty > 0
              ORDER BY o.id DESC LIMIT 1) AS stop_loss,
            (SELECT d.take_profit FROM orders o JOIN strategy_decisions d ON d.id = o.decision_id
              WHERE o.account_id = p.account_id AND o.symbol = p.symbol AND o.side = 'BUY' AND o.filled_qty > 0
              ORDER BY o.id DESC LIMIT 1) AS take_profit
       FROM positions p JOIN accounts a ON a.id = p.account_id
      WHERE a.name = ? AND p.symbol = ? AND p.qty > 0`,
    [accountName, symbol]
  );
  if (!r) return null;
  return { qty: reqStr(r.qty), avgPrice: reqStr(r.avg_price), stopLoss: str(r.stop_loss), takeProfit: str(r.take_profit) };
}

/** 엔진 주간 목표 비중 전략 (trader/src/trader/strategy/weekly.py) — C2 주문, C1·C3 그림자 */
export const WEEKLY_STRATEGIES = ["c2_momentum", "c1_trend", "c3_vol"] as const;

/** 다음 주간 판단 시각 — 다음 월요일 09:00 KST (= 월요일 00:00 UTC) */
export function nextWeeklyDecision(now: Date): string {
  const d = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()));
  const daysToMonday = (8 - d.getUTCDay()) % 7 || 7;
  d.setUTCDate(d.getUTCDate() + daysToMonday);
  return d.toISOString();
}

/** 엔진 4시간봉 그림자 전략 (trader/src/trader/strategy/swing.py) — 주문하지 않는다 */
export const SWING_STRATEGY = "t2_ema4h";
const FOUR_HOURS_MS = 4 * 3600_000;

/** 다음 4시간봉 판단 시각 — 다음 UTC 4시간 경계 (KST 01·05·09·13·17·21시) */
export function nextSwingDecision(now: Date): string {
  return new Date((Math.floor(now.getTime() / FOUR_HOURS_MS) + 1) * FOUR_HOURS_MS).toISOString();
}

const bool = (v: unknown): boolean => v === true || v === 1 || v === "true" || v === "1";
const intOrNull = (v: unknown): number | null => (v == null || v === "" ? null : Number(v));

/**
 * 주간 판단 — 전략·마켓마다 최근 판단 historyPerGroup 개 (최신부터).
 * 판단 기록 inputs: target_weight·return_28d·current_weight·late·delay_minutes·week·decision_day (엔진 engine._weekly_decide)
 */
export async function getWeekly(now = new Date(), historyPerGroup = 12, swingPerSymbol = 12): Promise<TraderWeekly> {
  const ids = [...WEEKLY_STRATEGIES];
  const rows = await traderQuery<Row>(
    `SELECT * FROM (
       SELECT id, ts, strategy_id, symbol, action, reason, risk_result, risk_reason, shadow,
              ${jsonVal("$.target_weight")} AS target_weight,
              ${jsonVal("$.current_weight")} AS current_weight,
              ${jsonVal("$.return_28d")} AS return_28d,
              ${jsonVal("$.late")} AS late,
              ${jsonVal("$.delay_minutes")} AS delay_minutes,
              ${jsonVal("$.week")} AS week,
              ${jsonVal("$.decision_day")} AS decision_day,
              ROW_NUMBER() OVER (PARTITION BY strategy_id, symbol ORDER BY id DESC) AS rn
         FROM strategy_decisions WHERE strategy_id IN (${ids.map(() => "?").join(",")})
     ) x WHERE rn <= ? ORDER BY strategy_id, symbol, id DESC`,
    [...ids, historyPerGroup]
  );
  const swing = await traderQuery<Row>(
    `SELECT * FROM (
       SELECT id, ts, symbol, action, reason, bar_ts,
              ${jsonVal("$.target_weight")} AS target_weight,
              ${jsonVal("$.ema20")} AS ema20,
              ${jsonVal("$.ema60")} AS ema60,
              ${jsonVal("$.close")} AS close_price,
              ${jsonVal("$.delay_minutes")} AS delay_minutes,
              ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY id DESC) AS rn
         FROM strategy_decisions WHERE strategy_id = ?
     ) x WHERE rn <= ? ORDER BY symbol, id DESC`,
    [SWING_STRATEGY, swingPerSymbol]
  );
  return {
    swing: {
      strategyId: SWING_STRATEGY,
      nextDecisionAt: nextSwingDecision(now),
      rows: swing.map((r) => ({
        id: Number(r.id),
        ts: utcIso(str(r.ts)),
        symbol: reqStr(r.symbol),
        action: reqStr(r.action),
        reason: reqStr(r.reason),
        targetWeight: str(r.target_weight),
        ema20: str(r.ema20),
        ema60: str(r.ema60),
        close: str(r.close_price),
        barTs: utcIso(str(r.bar_ts)),
        delayMinutes: intOrNull(r.delay_minutes),
      })),
    },
    nextDecisionAt: nextWeeklyDecision(now),
    rows: rows.map((r) => ({
      id: Number(r.id),
      ts: utcIso(str(r.ts)),
      strategyId: reqStr(r.strategy_id),
      symbol: reqStr(r.symbol),
      shadow: bool(r.shadow),
      action: reqStr(r.action),
      reason: reqStr(r.reason),
      riskResult: str(r.risk_result),
      riskReason: str(r.risk_reason),
      targetWeight: str(r.target_weight),
      currentWeight: str(r.current_weight),
      return28d: str(r.return_28d),
      late: bool(r.late),
      delayMinutes: intOrNull(r.delay_minutes),
      week: str(r.week),
      decisionDay: str(r.decision_day),
    })),
  };
}

function tripStats(r: Row | undefined): TraderTripStats {
  return {
    count: Number(r?.n ?? 0),
    wins: Number(r?.wins ?? 0),
    winRate: str(r?.win_rate),
    netPnl: str(r?.net),
    avgPnl: str(r?.avg_net),
  };
}

/**
 * 오늘 통계 — 체결·비용·청산된 거래(승률·평균 손익)·손익 합계·위험 관리 거부 사유.
 *
 * 청산된 거래: 종목별로 보유 수량이 0 에서 시작해 다시 0 이 되기까지의 체결 묶음.
 * 손익 = 매도대금 − 매수대금 − 수수료 − 세금 (모두 SQL DECIMAL).
 */
export async function getStats(accountName: string): Promise<TraderStats> {
  const acc = await accountId(accountName);
  const [today] = acc
    ? await traderQuery<Row>(
        `SELECT COUNT(*) AS n, COALESCE(SUM(f.side = 'BUY'), 0) AS buys, COALESCE(SUM(f.side = 'SELL'), 0) AS sells,
                COALESCE(SUM(f.commission), 0) AS commission, COALESCE(SUM(f.tax), 0) AS tax,
                COALESCE(SUM(f.slippage), 0) AS slippage, COALESCE(SUM(f.commission + f.tax), 0) AS costs
           FROM fills f JOIN orders o ON o.id = f.order_id
          WHERE o.account_id = ? AND f.ts >= ${TODAY_UTC}`,
        [acc]
      )
    : [];
  const [rr] = await traderQuery<Row>(
    `SELECT ROUND(AVG(risk_reward), 4) AS avg_rr FROM strategy_decisions
      WHERE ts >= ${TODAY_UTC} AND action = 'BUY' AND risk_result = 'APPROVED' AND risk_reward IS NOT NULL`
  );

  const trips = acc
    ? await traderQuery<Row>(
        `WITH f AS (
           SELECT f.id, f.ts, f.symbol, f.side,
                  CASE WHEN f.side = 'BUY' THEN f.qty ELSE -f.qty END AS sq,
                  CASE WHEN f.side = 'SELL' THEN f.qty * f.price ELSE -(f.qty * f.price) END - f.commission - f.tax AS cash
             FROM fills f JOIN orders o ON o.id = f.order_id WHERE o.account_id = ?
         ), r AS (
           SELECT f.*, SUM(sq) OVER (PARTITION BY symbol ORDER BY ts, id) AS pos FROM f
         ), g AS (
           SELECT r.*, COALESCE(SUM(pos = 0) OVER (PARTITION BY symbol ORDER BY ts, id
                                                    ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) AS trip
             FROM r
         ), t AS (
           SELECT symbol, trip, MAX(ts) AS end_ts, SUM(cash) AS net, SUM(pos = 0) AS closed FROM g GROUP BY symbol, trip
         )
         SELECT scope, COUNT(*) AS n, SUM(net > 0) AS wins,
                ROUND(SUM(net > 0) / COUNT(*), 6) AS win_rate,
                ROUND(SUM(net), 4) AS net, ROUND(AVG(net), 4) AS avg_net
           FROM (
             SELECT 'all' AS scope, net FROM t WHERE closed > 0
             UNION ALL
             SELECT 'today' AS scope, net FROM t WHERE closed > 0 AND end_ts >= ${TODAY_UTC}
           ) x GROUP BY scope`,
        [acc]
      )
    : [];

  const [pnl] = acc
    ? await traderQuery<Row>(
        `SELECT SUM(p.realized_pnl) AS realized,
                ROUND(SUM(CASE WHEN p.qty <> 0 THEN (q.price - p.avg_price) * p.qty ELSE 0 END), 4) AS unrealized
           FROM positions p
           LEFT JOIN quotes q ON q.id = (SELECT id FROM quotes WHERE symbol = p.symbol ORDER BY ts DESC, id DESC LIMIT 1)
          WHERE p.account_id = ?`,
        [acc]
      )
    : [];

  const rejections = await traderQuery<Row>(
    `SELECT SUBSTRING_INDEX(risk_reason, ':', 1) AS code, COUNT(*) AS n, MAX(risk_reason) AS sample
       FROM strategy_decisions
      WHERE ts >= ${TODAY_UTC} AND risk_result = 'REJECTED'
      GROUP BY code ORDER BY n DESC, code LIMIT 20`
  );

  return {
    today: {
      fills: Number(today?.n ?? 0),
      buys: Number(today?.buys ?? 0),
      sells: Number(today?.sells ?? 0),
      commission: reqStr(today?.commission ?? "0"),
      tax: reqStr(today?.tax ?? "0"),
      slippage: reqStr(today?.slippage ?? "0"),
      costs: reqStr(today?.costs ?? "0"),
      avgPlannedRiskReward: str(rr?.avg_rr),
    },
    trips: {
      today: tripStats(trips.find((r) => r.scope === "today")),
      all: tripStats(trips.find((r) => r.scope === "all")),
    },
    realizedPnl: str(pnl?.realized),
    unrealizedPnl: str(pnl?.unrealized),
    rejections: rejections.map((r) => ({ code: reqStr(r.code).trim() || "UNKNOWN", count: Number(r.n ?? 0), sample: str(r.sample) })),
  };
}
