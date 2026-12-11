/**
 * 자동매매 대시보드 응답 타입. 금액·수량·비율은 Decimal 문자열이다 (float 금지).
 * 시각은 ISO-8601 UTC("...Z"). 화면이 KST 로 바꿔 보여준다.
 */

export type Dec = string;

export interface TraderPosition {
  symbol: string;
  qty: Dec;
  avgPrice: Dec;
  lastPrice: Dec | null;
  lastPriceAt: string | null;
  marketValue: Dec | null;
  unrealizedPnl: Dec | null;
  realizedPnl: Dec;
  /** 총자산 대비 비중 (0~1 비율 문자열) */
  weight: Dec | null;
  /** 종목 보유 한도 대비 사용률 (비율) */
  limitUsage: Dec | null;
}

export interface TraderSummary {
  account: { name: string; broker: string; createdAt: string | null } | null;
  cash: Dec | null;
  marketValue: Dec | null;
  equity: Dec | null;
  dayStartEquity: Dec | null;
  dayPnl: Dec | null;
  /** 시작 현금 (입금 합계) */
  initialCash: Dec | null;
  /** 누적 수익률 (비율) = (총자산 - 시작 현금) / 시작 현금 */
  cumReturn: Dec | null;
  /** 하루 손실 한도 (엔진 적용값) */
  dailyLossLimit: Dec | null;
  /** 하루 손실 한도 사용률 (비율, 손실이 없으면 0) */
  lossUsage: Dec | null;
  /** 종목 보유 한도 (엔진 적용값) */
  maxPositionValue: Dec | null;
  positions: TraderPosition[];
  openOrders: number;
  killswitch: { halted: boolean; reason: string | null; updatedAt: string | null };
  // 엔진이 살아 있는지 가늠하는 마지막 기록 시각
  lastQuoteAt: string | null;
  lastDecisionAt: string | null;
}

export interface TraderOrder {
  clientOrderId: string;
  symbol: string;
  side: string;
  orderType: string;
  qty: Dec;
  limitPrice: Dec | null;
  status: string;
  filledQty: Dec;
  avgFillPrice: Dec | null;
  strategyId: string | null;
  rejectReason: string | null;
  createdAt: string | null;
  updatedAt: string | null;
}

export interface TraderFill {
  execId: string;
  clientOrderId: string;
  symbol: string;
  side: string;
  qty: Dec;
  price: Dec;
  commission: Dec;
  tax: Dec;
  slippage: Dec;
  ts: string | null;
}

export interface TraderDecision {
  id: number;
  ts: string | null;
  barTs: string | null;
  strategyId: string;
  symbol: string;
  action: string;
  reason: string;
  shadow: boolean;
  score: Dec | null;
  confidence: Dec | null;
  riskResult: string | null;
  riskReason: string | null;
  clientOrderId: string | null;
  entryPrice: Dec | null;
  stopLoss: Dec | null;
  takeProfit: Dec | null;
  riskReward: Dec | null;
  reasons: string[] | null;
  /** 가격·맥락·이슈 점수 공급부 (출처·모델 버전·점수) */
  components: Record<string, unknown> | null;
  /** 점수 전략의 항목별 점수 (technical·flow·market·global·news → {points, max, note, available}) */
  parts: Record<string, { points: Dec | null; max: Dec | null; note: string; available: boolean }> | null;
  /** 이동평균 교차 전략의 값 (짧은·긴 이동평균, 차이) */
  ma: { fast: Dec | null; slow: Dec | null; diff: Dec | null } | null;
  /** 이렇게 되면 판단이 무효 (점수 전략) */
  invalidation: string[] | null;
  validUntil: string | null;
}

export interface TraderPerformanceRow {
  strategyId: string;
  action: string;
  horizon: string;
  count: number;
  avgReturnPct: Dec | null;
  winRate: Dec | null;
  avgMfePct: Dec | null;
  avgMaePct: Dec | null;
  pending: number;
  /** 왕복 비용 비율 (매수·매도 수수료 + 매도 세금 + 슬리피지 × 2, settings_effective). 매수 신호의 5분~장마감 행만, 없으면 null */
  costPct: Dec | null;
  /** 비용 뒤 평균 수익률. 매수 5분~장마감 = 평균 − 비용, 매수 규칙대로(rule) = 평균(이미 비용 뒤), 매도·청산 = null */
  netAvgReturnPct: Dec | null;
  /** 비용 뒤 승률. 매수 5분~장마감 = 수익률 > 비용 비율, 규칙대로 = 수익률 > 0, 매도·청산 = null */
  netWinRate: Dec | null;
  /** 수익률 표본 표준편차 (STDDEV_SAMP) */
  stdevPct: Dec | null;
  /** 가장 나빴던 수익률 */
  worstPct: Dec | null;
  /** t값 = 평균 / (표준편차 / √건수). 매수는 비용 뒤 평균, 매도·청산은 그대로 평균. 2건 미만·표준편차 0 이면 null */
  tStat: Dec | null;
  /** 평가된 신호가 있는 KST 거래일 수 */
  days: number;
  /**
   * 날짜 묶음 t값 — 거래일별 평균 순수익(매수 5분~장마감은 비용 뒤, 규칙대로는 그대로, 매도·청산은 수익률)의
   * 평균 / (표준편차 / √거래일 수). 같은 날 신호는 함께 움직여 독립이 아니라 판단 기준은 이 값이다. 2일 미만·표준편차 0 이면 null
   */
  dayTStat: Dec | null;
  /** 기준선 — 같은 종목·같은 거래일의 아무 1분봉에서 샀을 때 같은 기간 평균 수익률 (매수 5분~장마감만) */
  baselinePct: Dec | null;
  /** 기준선에 들어간 1분봉 수 */
  baselineCount: string | null;
  /** 신호가 더한 가치 = 평균 수익률(비용 전) − 기준선 */
  edgePct: Dec | null;
}

/**
 * 비용 실측 — 전략별 매수 신호 순간의 실제 호가 비용 (엔진 판단 기록 inputs.book, 2026-12-11 부터).
 * bp 는 중간가 대비. 그 전 신호는 quotes 의 최우선 호가로 반 스프레드만 계산한다 (quoteOnly).
 */
export interface TraderCostRow {
  strategyId: string;
  /** 매수 신호 수 */
  signals: number;
  /** 엔진이 호가 비용을 남긴 신호 수 */
  withBook: number;
  /** 호가 기록 전이라 quotes 최우선 호가로 스프레드만 계산한 신호 수 */
  quoteOnly: number;
  /** 평균 반 스프레드 (호가 기록 + quotes 계산 모두) */
  halfSpreadBp: Dec | null;
  /** 평균 호가 소진 비용 — 신호 수량 × 종가만큼 매도호가를 먹었을 때 평균가 − 중간가 */
  sweepBp: Dec | null;
  /** 가장 비쌌던 호가 소진 비용 */
  worstSweepBp: Dec | null;
  /** 호가 소진 비용 > 설정 슬리피지 인 비율 (0~1) */
  overSlippageRate: Dec | null;
  /** 호가 잔량으로 금액을 다 채운 비율 (0~1) */
  fullRate: Dec | null;
  /** 최우선 매도호가 하나로 다 채운 비율 (0~1) */
  level1Rate: Dec | null;
  /** 평균 호가 나이 (초, 엔진이 받은 뒤 판단까지) */
  avgAgeS: Dec | null;
}

export interface TraderCosts {
  /** 설정 슬리피지 (편도 bp, settings_effective) */
  slippageBps: Dec | null;
  rows: TraderCostRow[];
}

/** 신호 성과 기간: 최근 N 거래일(KST) 또는 전체 */
export type PerformanceDays = 5 | 20 | "all";

// ── 상태·전략·활동 (상단 상태 바, 전략 목록, 활동 로그) ────────────────────────

export type EngineRunState = "running" | "stale" | "unknown";

export interface TraderAlert {
  level: "error" | "warn" | "info";
  code: string;
  message: string;
}

export interface TraderSettingsState {
  /** 운영 설정이 DB(engine_state settings)에 있다. false 면 옛 엔진이라 아직 trader.env 값을 쓰고 있다 (저장 불가) */
  ready: boolean;
  /** DB 에 저장된 값 (원본). ready=false 면 엔진 적용값 */
  values: Record<string, string | null>;
  /** 엔진이 지금 쓰는 값 */
  effective: Record<string, string | null>;
  savedVersion: number;
  savedAt: string | null;
  savedBy: string | null;
  appliedVersion: number;
  /** 저장됐지만 엔진이 아직 적용하지 않은 버전 (없으면 null) */
  pending: { version: number; at: string | null } | null;
  rejected: { version: number; reason: string; at: string | null } | null;
  /** 되돌릴 수 있는 직전 버전 */
  previousVersion: number | null;
  /** trader.env 에 남아 있지만 DB 값을 쓰느라 무시되는 키 */
  envIgnored: string[];
  info: Record<string, unknown> | null;
}

export interface TraderStatus {
  serverTime: string;
  engine: {
    state: EngineRunState;
    heartbeatAt: string | null;
    startedAt: string | null;
    mode: string | null;
    feed: string | null;
    dbOk: boolean | null;
    dataIssues: Record<string, string>;
  };
  killswitch: { halted: boolean; reason: string | null; updatedAt: string | null; updatedBy: string | null };
  lastQuoteAt: string | null;
  lastQuoteBySymbol: Record<string, string>;
  /** 09:00~15:30 (마감 동시호가 포함) */
  marketOpen: boolean;
  /** continuous 정규장 · closing_auction 마감 동시호가(15:20~15:30, 체결 없음) · closed */
  marketPhase: "continuous" | "closing_auction" | "closed";
  switches: Record<string, boolean>;
  settings: TraderSettingsState | null;
  /** 오늘 볼 종목 (자동 선정·고정). watching = 엔진이 지금 시세를 보는 종목 (선정 밖 보유 종목 포함) */
  universe: {
    date: string | null;
    mode: string | null;
    source: string | null;
    at: string | null;
    symbols: { symbol: string; name: string | null; score: Dec | null; foreigner: Dec | null; institution: Dec | null; pinned: boolean }[];
    excluded: { symbol: string; name: string | null; reason: string }[];
    watching: string[];
  } | null;
  /** 변동성 타깃 그림자 기록 (engine_state `voltarget`, 평일 20:30 이후 하루 한 번). 없거나 형식이 깨졌으면 null */
  voltarget: TraderVolTarget | null;
  /** 시장 폭 그림자 기록 (engine_state `breadth`) — 최근 비율·신호 뒤 5·40거래일 성과. 없으면 null */
  breadth: TraderBreadth | null;
  /** 종목 선정 효과 (engine_state `universe_perf`) — 자동 선정 종목 vs 069500 장중 수익. 없으면 null */
  universePerf: TraderUniversePerf | null;
  alerts: TraderAlert[];
}

export interface TraderBreadthTrade {
  status: "DONE" | "PENDING";
  exitDate: string | null;
  /** 비용 뒤 순수익 (비율 문자열) */
  ret: Dec | null;
}

export interface TraderBreadth {
  checked: string | null;
  at: string | null;
  /** 과매도 비율 기준 (예 "0.30") */
  threshold: Dec | null;
  latest: { date: string | null; ratio: Dec | null; oversold: number | null; total: number | null; signal: boolean } | null;
  /** 보유 거래일 (예 [5, 40]) */
  holds: number[];
  /** 신호일(비율 ≥ 기준)마다 069500 다음 날 시가 매수 → N거래일 뒤 종가의 비용 뒤 수익. 최근 30개, 오래된 순 */
  outcomes: {
    date: string;
    ratio: Dec | null;
    entryDate: string | null;
    status: "OK" | "NO_DATA";
    trades: Record<string, TraderBreadthTrade | null>;
  }[];
  /** 기록 시작 뒤 아무 날에 같은 방식으로 샀다면의 평균 (보유일 → {avg, n}) */
  baseline: Record<string, { avg: Dec | null; n: number }>;
}

export interface TraderUniversePerfDay {
  date: string;
  status: "OK" | "NO_DATA";
  reason: string | null;
  /** 수익률이 있는 종목 수 */
  n: number | null;
  /** 선정 종목 단순 평균 · 069500 · 초과 (정규장 첫 → 마지막 체결, 비용 전) */
  avg: Dec | null;
  bench: Dec | null;
  excess: Dec | null;
  symbols: { symbol: string; ret: Dec | null }[];
}

export interface TraderUniversePerf {
  checked: string | null;
  at: string | null;
  bench: string;
  stats: {
    days: number;
    avgExcess: Dec | null;
    sd: Dec | null;
    t: Dec | null;
    winRate: Dec | null;
    avg: Dec | null;
    bench: Dec | null;
  };
  /** 최근 20일, 오래된 순 */
  days: TraderUniversePerfDay[];
}

/** 변동성 타깃 구간 성과 (구간 첫날 종가 → 마지막 날 종가). 비율은 Decimal 문자열 */
export interface TraderVolTargetStats {
  from: string | null;
  to: string | null;
  /** 그림자 계좌 수익률 */
  return: Dec | null;
  /** ETF 단순 보유 수익률 */
  holdReturn: Dec | null;
  /** 그림자 계좌 최대 낙폭 (0 이하) */
  mdd: Dec | null;
  holdMdd: Dec | null;
  avgWeight: Dec | null;
  /** 구간 안에서 실제로 조정한 횟수 */
  trades: number | null;
}

/**
 * 3b 변동성 타깃 그림자 기록 — 코스피200 ETF 비중 = clip(σ* ÷ σ20, 50~100%), 주 1회, 10%p 넘게 달라질 때만 조정.
 * 주문하지 않는다. 날짜는 'YYYY-MM-DD'(KST 거래일), 비율·가치는 Decimal 문자열.
 */
export interface TraderVolTarget {
  symbol: string;
  checked: string | null;
  at: string | null;
  /** 그림자 기록 시작일 (첫 실행일). 이전은 "참고: 이미 본 기간" */
  started: string;
  dataThrough: string | null;
  rule: {
    volDays: number | null;
    targetDays: number | null;
    minWeight: Dec | null;
    maxWeight: Dec | null;
    band: Dec | null;
    buyCost: Dec | null;
    sellCost: Dec | null;
  };
  latest: {
    date: string | null;
    /** 최근 20거래일 연환산 변동성 */
    vol20: Dec | null;
    /** 1년(252거래일) 평균 변동성 */
    volStar: Dec | null;
    target: Dec | null;
    weight: Dec | null;
    weekEnd: boolean;
  };
  /** 주말 판단, 다음 거래일 시가에 조정 예정 */
  pending: { decided: string; before: Dec | null; target: Dec | null } | null;
  rebalances: { decided: string; applied: string | null; before: Dec | null; target: Dec | null }[];
  /** 일별 — value 그림자 계좌(시작 1), hold ETF 단순 보유(시작 1) */
  series: { date: string; weight: Dec | null; value: Dec; hold: Dec }[];
  stats: { reference: TraderVolTargetStats | null; live: TraderVolTargetStats | null };
}

export interface TraderEquityPoint {
  date: string;
  equity: Dec;
  /** 그때까지 최고점 대비 하락폭 (비율, 0 이하) */
  drawdown: Dec | null;
}

export interface TraderEquity {
  points: TraderEquityPoint[];
  /** 최대 낙폭 (비율, 0 이하). 일별 시작 평가금액 + 현재 총자산 기준 */
  mdd: Dec | null;
  /** 지금 총자산과 그 하락폭 (총자산을 모르면 null) */
  current: { equity: Dec; drawdown: Dec | null } | null;
}

export interface TraderStrategyTick {
  ts: string | null;
  symbol: string;
  action: string;
  riskResult: string | null;
}

export interface TraderStrategyRow {
  id: string;
  shadow: boolean;
  enabled: boolean;
  today: { decisions: number; signals: number; orders: number; fills: number; rejected: number };
  lastDecisionAt: string | null;
  recent: TraderStrategyTick[];
}

export type TraderActivityCategory = "trade" | "order" | "risk" | "control" | "settings" | "universe" | "system" | "data";

export interface TraderActivity {
  id: string;
  ts: string | null;
  level: "error" | "warn" | "info";
  source: "fill" | "order" | "event";
  kind: string;
  symbol: string | null;
  /** 체결·주문·위험 관리·조작·설정·종목·시스템·데이터 */
  category: TraderActivityCategory;
  /** 한 줄 제목 (한글) */
  title: string;
  /** 자세한 내용 (한글, 없으면 null) */
  detail: string | null;
  /** 위험 관리 거부 코드 등 (화면이 한글 이름으로 바꾼다) */
  code: string | null;
  strategyId: string | null;
  /** 조작한 사람 (web:아이디, cli, engine ...) */
  by: string | null;
  /** 설정 변경 내역 (키·전·후). 화면이 설정 이름·단위로 보여준다 */
  diff: { key: string; before: string | null; after: string | null }[] | null;
  /** 같은 값이 연달아 나오면 화면이 한 줄로 묶는다 */
  groupKey: string;
  /** 제목 · 내용 (예전 화면 호환) */
  message: string;
}

// ── 그래프·지표 (종목 차트, 점수 추이, 오늘 통계) ───────────────────────────────

export interface TraderBar {
  t: string;
  o: Dec;
  h: Dec;
  l: Dec;
  c: Dec;
  v: Dec;
}

export interface TraderIndicators {
  barTs: string | null;
  close: Dec | null;
  vwap: Dec | null;
  /** (종가 − VWAP) ÷ VWAP (비율, SQL DECIMAL) */
  vwapGap: Dec | null;
  sma20: Dec | null;
  rsi14: Dec | null;
  macdHist: Dec | null;
  atr14: Dec | null;
  volumeRatio: Dec | null;
}

export interface TraderChart {
  symbol: string;
  /** 봉 주기 (초) */
  interval: number;
  /** 화면에 그린 거래일 (KST, YYYY-MM-DD). 봉이 없으면 null */
  tradeDate: string | null;
  /** 고를 수 있는 종목 */
  symbols: string[];
  bars: TraderBar[];
  /** 지표선 — 1분봉 기준 값을 봉 구간의 마지막 값으로 맞춘다 */
  lines: { t: string; vwap: Dec | null; sma20: Dec | null }[];
  /** t = 이 체결이 속한 봉의 시작 시각 */
  fills: { t: string; ts: string | null; side: string; qty: Dec; price: Dec; strategyId: string | null }[];
  signals: { t: string; ts: string | null; strategyId: string; action: string; shadow: boolean; riskResult: string | null }[];
  /** 보유 중이면 평균단가·손절·목표가 (마지막 매수 주문의 위험 관리 계산값) */
  position: { qty: Dec; avgPrice: Dec; stopLoss: Dec | null; takeProfit: Dec | null } | null;
  /** 가장 최근 판단 때의 지표 */
  indicators: TraderIndicators | null;
}

export interface TraderScorePart {
  points: Dec | null;
  max: Dec | null;
  note: string;
  available: boolean;
}

export interface TraderScores {
  symbol: string;
  tradeDate: string | null;
  /** 결합 규칙 기준 (엔진 scoring/combine.py 의 CombinationRule 기본값과 같다) */
  thresholds: { buy: Dec; watch: Dec; exit: Dec };
  points: { t: string; action: string; total: Dec | null; price: Dec | null; context: Dec | null; issue: Dec | null }[];
  /** 가장 최근 판단의 항목별 점수 (기술·수급·코스피·VIX·뉴스) */
  latest: { ts: string | null; parts: Record<string, TraderScorePart> } | null;
}

export interface TraderTripStats {
  /** 청산된 거래 수 (보유 0 → 0) */
  count: number;
  wins: number;
  winRate: Dec | null;
  /** 비용 차감 손익 합계·평균 */
  netPnl: Dec | null;
  avgPnl: Dec | null;
}

export interface TraderStats {
  today: {
    fills: number;
    buys: number;
    sells: number;
    commission: Dec;
    tax: Dec;
    slippage: Dec;
    /** 수수료 + 세금 */
    costs: Dec;
    /** 오늘 승인된 매수의 계획 손익비 평균 */
    avgPlannedRiskReward: Dec | null;
  };
  trips: { today: TraderTripStats; all: TraderTripStats };
  /** 실현 손익 합계 (누적, 수수료·세금 차감 전 — 엔진 positions.realized_pnl) · 평가 손익 합계 (현재 시세) */
  realizedPnl: Dec | null;
  unrealizedPnl: Dec | null;
  /** 오늘 위험 관리가 막은 주문 의도 — 사유 코드별 건수 */
  rejections: { code: string; count: number; sample: string | null }[];
}
