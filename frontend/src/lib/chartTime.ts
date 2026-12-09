import type { UTCTimestamp } from "lightweight-charts";

/** 한국 시간 = UTC + 9시간 (초) */
export const KST_OFFSET_S = 9 * 3600;

/**
 * lightweight-charts 는 시간을 UTC 로 표시한다. 한국 시간으로 보이도록 9시간을 더한 초 단위 값을 넘긴다.
 * 분봉처럼 시각이 있는 봉에 쓴다 (`/stocksim` 분봉·`/trader` 종목 차트).
 * 일봉 이상은 날짜가 하루 밀리지 않도록 KST 날짜 자정으로 따로 맞춘다 (`CandleChart` 의 `toChartTime`).
 */
export function toKstChartTime(iso: string): UTCTimestamp {
  return (Math.floor(Date.parse(iso) / 1000) + KST_OFFSET_S) as UTCTimestamp;
}
