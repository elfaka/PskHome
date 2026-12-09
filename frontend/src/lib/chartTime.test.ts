import { describe, expect, it } from "vitest";

import { KST_OFFSET_S, toKstChartTime } from "./chartTime";

describe("toKstChartTime", () => {
  it("UTC 시각에 9시간을 더한 초 단위 값을 준다", () => {
    // 2026-11-26 00:30 UTC = 09:30 KST → 차트에는 09:30 으로 보여야 한다
    expect(toKstChartTime("2026-11-26T00:30:00.000Z")).toBe(Date.UTC(2026, 10, 26, 9, 30) / 1000);
    expect(KST_OFFSET_S).toBe(32_400);
  });

  it("초 미만은 버린다", () => {
    expect(toKstChartTime("2026-11-26T00:30:59.999Z")).toBe(Date.UTC(2026, 10, 26, 9, 30, 59) / 1000);
  });

  it("오프셋이 붙은 시각도 같은 순간으로 맞춘다", () => {
    expect(toKstChartTime("2026-11-26T09:30:00+09:00")).toBe(toKstChartTime("2026-11-26T00:30:00Z"));
  });
});
