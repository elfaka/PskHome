/**
 * 모의투자 시뮬레이터 — 세션 상태와 요청/응답 DTO.
 *
 * 금액은 모두 원(KRW) 단위 number 다. 국내 주식 가격은 정수라 부동소수 오차가 문제 되지 않는다.
 * 평균단가는 나눗셈이라 소수가 생기므로, 상태에는 매입원가 합계(costBasis)를 두고 평균은 보여줄 때만 계산한다.
 */

export const INITIAL_CASH = 10_000_000;
/** 세션이 끝없이 커지지 않도록 최근 거래만 남긴다. */
export const MAX_TRADES = 200;

export type OrderSide = "BUY" | "SELL";

export interface HoldingState {
  symbol: string;
  name: string;
  quantity: number;
  /** 남은 보유분의 매입원가 합계 */
  costBasis: number;
}

export interface TradeRecord {
  id: string;
  symbol: string;
  name: string;
  side: OrderSide;
  quantity: number;
  /** 체결가 (토스 현재가) */
  price: number;
  /** 체결금액 = price × quantity */
  amount: number;
  /** 매도일 때만 값이 있다 */
  realizedPnl: number | null;
  executedAt: string;
}

/** express-session 에 저장되는 포트폴리오 */
export interface PortfolioState {
  initialCash: number;
  cash: number;
  realizedPnl: number;
  holdings: Record<string, HoldingState>;
  /** 최신순 */
  trades: TradeRecord[];
  createdAt: string;
}

export interface OrderRequest {
  symbol: string;
  side: OrderSide;
  quantity: number;
}

export interface HoldingView {
  symbol: string;
  name: string;
  quantity: number;
  avgPrice: number;
  costBasis: number;
  /** 시세를 못 받아오면 null — 이때 평가금액은 매입원가로 대신한다 */
  currentPrice: number | null;
  marketValue: number;
  unrealizedPnl: number | null;
  /** 수익률 (0.05 = 5%) */
  returnRate: number | null;
}

export interface PortfolioView {
  initialCash: number;
  cash: number;
  holdings: HoldingView[];
  totalMarketValue: number;
  totalAssets: number;
  /** 총자산 - 초기 예수금 */
  totalPnl: number;
  totalReturnRate: number;
  realizedPnl: number;
  trades: TradeRecord[];
  createdAt: string;
}

export interface OrderResult {
  trade: TradeRecord;
  portfolio: PortfolioView;
}

export interface Quote {
  symbol: string;
  price: number;
  currency: "KRW" | "USD";
  /** 체결 시각. 체결이 없으면 null */
  timestamp: string | null;
}

/** 관심종목 목록용 — 현재가 + 전일 대비 */
export interface QuoteWithChange extends Quote {
  prevClose: number | null;
  change: number | null;
  changeRate: number | null;
}

export interface StockSearchItem {
  symbol: string;
  name: string;
  market: "KOSPI" | "KOSDAQ";
  securityType: string;
}

/** 상장 종목 목록 한 줄 — 자동매매 스윙 검증의 종목군 (`GET /api/stocksim/universe`) */
export interface ListedStockItem extends StockSearchItem {
  isCommonShare: boolean;
}

export interface CandlePoint {
  time: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

// ---------------------------------------------------------------------------
// 시세 화면 (차트·호가·체결·수급·종목 개요)
// ---------------------------------------------------------------------------

/** 차트 봉 단위. 분봉은 토스 1분봉을, 주·월봉은 일봉을 묶어 만든다. */
export type Timeframe = "1m" | "5m" | "15m" | "1d" | "1w" | "1M";

export interface ChartIndicators {
  ma5: (number | null)[];
  ma20: (number | null)[];
  ma60: (number | null)[];
  ma120: (number | null)[];
  bollinger: { middle: number | null; upper: number | null; lower: number | null }[];
  rsi: (number | null)[];
  macd: { macd: number | null; signal: number | null; histogram: number | null }[];
}

export interface ChartData {
  symbol: string;
  timeframe: Timeframe;
  /** 오래된 것부터 */
  candles: CandlePoint[];
  /** candles 와 같은 길이·순서 */
  indicators: ChartIndicators;
}

export interface OrderbookLevel {
  price: number;
  volume: number;
}

export interface Orderbook {
  timestamp: string | null;
  /** 매도호가 — 높은 가격이 위로 오도록 높은 가격순 */
  asks: OrderbookLevel[];
  /** 매수호가 — 높은 가격순 */
  bids: OrderbookLevel[];
  totalAskVolume: number;
  totalBidVolume: number;
}

export interface TradeTick {
  price: number;
  volume: number;
  time: string;
}

export interface InvestorFlowDay {
  date: string;
  /** 순매수 거래량(주). 당일 잠정치에서는 개인·기타법인이 null */
  individual: number | null;
  foreigner: number;
  institution: number;
  otherCorporation: number | null;
  /** 외국인 보유율 (0.5 = 50%) */
  foreignerHoldingRate: number | null;
  /** 공매도 거래량 비중 (0.05 = 5%) */
  shortSellingRate: number | null;
}

/** 장중 잠정치 스냅샷 하나 — 그 시각까지의 당일 누적 순매수(주) */
export interface IntradayFlowPoint {
  /** 토스 기록의 갱신 시각 (updatedAt) */
  at: string;
  foreigner: number;
  institution: number;
}

/**
 * 당일 외국인·기관 순매수 흐름. 토스는 일별 기록만 주므로 서버가 잠정치를 갱신 시각별로 모은 것이다.
 * 처음 조회한 때부터 쌓이고, 서버가 다시 시작되면 사라진다.
 */
export interface IntradayFlows {
  symbol: string;
  /** 오늘 (KST) */
  date: string;
  /** 토스의 가장 최근 기록 날짜. 오늘이 아니면 장이 열리지 않았거나 아직 잠정치가 없다 */
  latestDate: string | null;
  /** 오래된 순 */
  points: IntradayFlowPoint[];
  /** 장중이면 서버가 몇 분마다 계속 모은다 */
  collecting: boolean;
}

export type RankingInvestor = "foreigner" | "institution" | "individual";

export interface InvestorRankingItem {
  rank: number;
  symbol: string;
  /** 종목 목록에 없으면 null */
  name: string | null;
  /** 순매수(또는 순매도) 거래대금, 원. 항상 양수 */
  amount: number;
  price: number | null;
  changeRate: number | null;
}

/** 투자자별 순매수·순매도 상위 종목 (최근 영업일 기준) */
export interface InvestorRankings {
  investor: RankingInvestor;
  /** 순위 기준 시각. 데이터가 없으면 null */
  rankedAt: string | null;
  netBuy: InvestorRankingItem[];
  netSell: InvestorRankingItem[];
}

/** DART 사업보고서 기반 재무 지표 */
export interface Valuation {
  /** 예: "2025 사업보고서 (연결)" */
  basis: string;
  bsnsYear: number;
  consolidated: boolean;
  revenue: number | null;
  operatingIncome: number | null;
  netIncome: number | null;
  totalEquity: number | null;
  totalLiabilities: number | null;
  eps: number | null;
  bps: number | null;
  /** EPS 가 0 이하(적자)면 null */
  per: number | null;
  pbr: number | null;
  /** 0.12 = 12% */
  roe: number | null;
  operatingMargin: number | null;
  debtRatio: number | null;
  dividendPerShare: number | null;
  dividendYield: number | null;
  /** 최근 3개 사업연도 (오래된 것부터) */
  history: FinancialYear[];
}

/** 사업연도별 재무 요약 + 비율 + 전년 대비 증감 */
export interface FinancialYear {
  year: number;
  revenue: number | null;
  operatingIncome: number | null;
  netIncome: number | null;
  totalAssets: number | null;
  totalLiabilities: number | null;
  totalEquity: number | null;
  eps: number | null;
  dividendPerShare: number | null;
  operatingMargin: number | null;
  netMargin: number | null;
  roe: number | null;
  debtRatio: number | null;
  /** 전년 대비 증감률 (0.1 = +10%). 전년 값이 없거나 0 이면 null */
  revenueGrowth: number | null;
  operatingIncomeGrowth: number | null;
  netIncomeGrowth: number | null;
}

export interface StockOverview {
  symbol: string;
  name: string;
  market: string;
  securityType: string;
  currency: "KRW" | "USD";
  tradingSuspended: boolean;
  price: number | null;
  priceTime: string | null;
  prevClose: number | null;
  change: number | null;
  changeRate: number | null;
  open: number | null;
  high: number | null;
  low: number | null;
  volume: number | null;
  high52w: number | null;
  low52w: number | null;
  upperLimit: number | null;
  lowerLimit: number | null;
  sharesOutstanding: number | null;
  marketCap: number | null;
  valuation: Valuation | null;
  /** valuation 이 null 인 이유 (키 미설정, ETF 등) */
  valuationNote: string | null;
}

// ---------------------------------------------------------------------------
// 매수·매도 추천
// ---------------------------------------------------------------------------

export type Rating = "STRONG_BUY" | "BUY" | "NEUTRAL" | "SELL" | "STRONG_SELL";

export type FactorCategory = "trend" | "momentum" | "position" | "flow" | "valuation" | "quality" | "growth";

export interface AnalysisFactor {
  key: string;
  category: FactorCategory;
  label: string;
  /** 이 항목의 점수 (+ 매수 / - 매도) */
  score: number;
  /** 이 항목이 낼 수 있는 최대 절댓값 */
  maxScore: number;
  /** unavailable = 데이터가 없어 0점 처리 / info = 참고용(점수 없음) */
  signal: "positive" | "negative" | "neutral" | "unavailable" | "info";
  reason: string;
  /** 이 지표가 무엇인지 (항목마다 고정) */
  description: string;
  /** 계산에 쓴 실제 값 */
  values: { label: string; value: string }[];
  /** 점수 기준표. 점수를 받은 줄이 matched (데이터 없음·참고 항목은 없음) */
  rules: { condition: string; points: number; matched: boolean }[];
  /** 해석할 때 주의점 */
  caution: string | null;
}

/** 종합 점수 → 등급 구간 */
export interface RatingBand {
  rating: Rating;
  label: string;
  /** 이 등급의 최저 점수 (이 값 이상) */
  min: number;
  /** 예: "+12 ~ +34" */
  range: string;
}

export interface Analysis {
  symbol: string;
  name: string;
  asOf: string;
  price: number;
  /** -100 ~ 100 */
  score: number;
  rating: Rating;
  ratingLabel: string;
  summary: string;
  factors: AnalysisFactor[];
  /** 등급 구간 (높은 등급부터) */
  ratingScale: RatingBand[];
  indicators: {
    ma5: number | null;
    ma20: number | null;
    ma60: number | null;
    ma120: number | null;
    rsi14: number | null;
    macd: number | null;
    macdSignal: number | null;
    bollingerUpper: number | null;
    bollingerLower: number | null;
    high52w: number | null;
    low52w: number | null;
    return1y: number | null;
    maxDrawdown1y: number | null;
  };
  disclaimer: string;
}

// ---------------------------------------------------------------------------
// 시장 (지수·공포탐욕)
// ---------------------------------------------------------------------------

export type MarketIndexSymbol = "KOSPI" | "KOSDAQ";

export interface MarketIndex {
  symbol: MarketIndexSymbol;
  name: string;
  value: number;
  /** 지수 시각 (토스가 주지 않으면 null) */
  timestamp: string | null;
  prevClose: number | null;
  change: number | null;
  changeRate: number | null;
  /** 당일 추이 (5분 간격 종가, 오래된 것부터). 장 시작 전이면 마지막 거래일 */
  intraday: { time: string; value: number }[];
}

export type FearGreedLevel = "EXTREME_FEAR" | "FEAR" | "NEUTRAL" | "GREED" | "EXTREME_GREED";

export interface FearGreedFactor {
  key: "momentum" | "rsi" | "volatility" | "riskAppetite" | "safeHaven" | "flow";
  label: string;
  /** 0(공포) ~ 100(탐욕). 데이터가 없으면 null */
  score: number | null;
  /** 근거가 된 값 (예: "125일선 대비 +3.2%") */
  value: string;
  reason: string;
}

export interface FearGreed {
  /** 0 ~ 100 */
  score: number;
  level: FearGreedLevel;
  label: string;
  /** 기준 일봉 날짜 (KST) */
  asOf: string;
  factors: FearGreedFactor[];
  /** 같은 방식으로 다시 계산한 과거 값 (5·21 거래일 전) */
  history: { label: string; score: number | null }[];
  disclaimer: string;
}

export type VixLevel = "CALM" | "NORMAL" | "ELEVATED" | "FEAR";

/** 미국 변동성 지수 (Cboe, 15분 지연) */
export interface VixSummary {
  symbol: "VIX";
  name: string;
  value: number;
  timestamp: string | null;
  prevClose: number | null;
  change: number | null;
  changeRate: number | null;
  open: number | null;
  high: number | null;
  low: number | null;
  /** 15 미만 안정 · 20 미만 보통 · 30 미만 불안 · 30 이상 공포 */
  level: VixLevel;
  levelLabel: string;
  /** 최근 60 거래일 종가 (오래된 것부터) */
  recent: { time: string; value: number }[];
  source: string;
}

export interface MarketOverview {
  indices: MarketIndex[];
  fearGreed: FearGreed | null;
  /** 공포탐욕을 계산하지 못한 이유 */
  fearGreedNote: string | null;
  vix: VixSummary | null;
  /** VIX 를 받지 못한 이유 */
  vixNote: string | null;
}

/** 차트를 볼 수 있는 시장 지표 */
export type MarketChartSymbol = MarketIndexSymbol | "VIX";

/** 시장 전체 투자자별 순매수 대금 (원, 일별) */
export interface MarketInvestorDay {
  date: string;
  individual: number;
  foreigner: number;
  institution: number;
  otherCorporation: number;
  /** 시장 전체 거래대금 (네 분류의 매수 합) */
  tradingValue: number;
}
