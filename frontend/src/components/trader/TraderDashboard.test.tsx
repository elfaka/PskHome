import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { mockTraderChart, mockTraderStatus } from "@/test/mocks/handlers";
import { server } from "@/test/mocks/server";

import TraderDashboard from "./TraderDashboard";

// canvas 차트는 jsdom 에서 그릴 수 없다 — 받은 데이터만 보여주는 가짜로 바꾼다
vi.mock("./TraderCandleChart", () => ({
  default: ({ data }: { data: { symbol: string; interval: number; bars: unknown[]; fills: unknown[] } }) => (
    <div data-testid="trader-candle-chart">
      {data.symbol}:{data.interval}:{data.bars.length}:{data.fills.length}
    </div>
  ),
}));

function renderDashboard(props: { totpEnabled?: boolean; stepUpUntil?: string | null } = {}) {
  const onLogout = vi.fn(async () => {});
  render(<TraderDashboard username="owner" onLogout={onLogout} totpEnabled {...props} />);
  return { onLogout, user: userEvent.setup() };
}

async function openTab(user: ReturnType<typeof userEvent.setup>, label: string) {
  const nav = screen.getByRole("navigation", { name: "자동매매 메뉴" });
  await user.click(within(nav).getByRole("button", { name: label }));
}

afterEach(() => {
  window.history.replaceState(null, "", "/");
});

describe("TraderDashboard", () => {
  it("shows the status bar: running, paper mode, quote and DB health", async () => {
    renderDashboard();
    expect(await screen.findByText("실행 중")).toBeInTheDocument();
    expect(screen.getByText("모의")).toBeInTheDocument();
    expect(screen.getByText("정상")).toBeInTheDocument();
    expect(screen.getByText("장중")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "긴급 정지" })).toBeInTheDocument();
  });

  it("labels the closing auction (15:20~15:30) instead of regular trading", async () => {
    server.use(
      http.get("/api/trader/status", () => HttpResponse.json({ ...mockTraderStatus, marketPhase: "closing_auction" }))
    );
    renderDashboard();
    expect(await screen.findByText("마감 동시호가")).toBeInTheDocument();
    expect(screen.queryByText("장중")).not.toBeInTheDocument();
  });

  it("shows key numbers from decimal strings: equity, P&L, cumulative return, MDD", async () => {
    renderDashboard();
    expect((await screen.findAllByText("10,105,926")).length).toBeGreaterThan(0);
    expect(screen.getByText("+105,926")).toBeInTheDocument();
    expect(screen.getByText("+1.06%")).toBeInTheDocument();
    expect((await screen.findAllByText("-0.45%")).length).toBeGreaterThan(0);
  });

  it("draws the symbol chart with fills and the latest indicators, and switches symbol and interval", async () => {
    const asked: string[] = [];
    server.use(
      http.get("/api/trader/chart", ({ request }) => {
        const u = new URL(request.url);
        asked.push(`${u.searchParams.get("symbol")}:${u.searchParams.get("interval")}`);
        return HttpResponse.json({ ...mockTraderChart, symbol: u.searchParams.get("symbol"), interval: Number(u.searchParams.get("interval")) });
      })
    );
    const { user } = renderDashboard();
    const chart = await screen.findByRole("region", { name: "종목 차트" });
    expect(await within(chart).findByTestId("trader-candle-chart")).toHaveTextContent("005930:60:2:1");
    // 범례: 보유 중이면 평균단가·손절·목표가
    expect(within(chart).getByText(/보유 13주 · 평균 70,171/)).toBeInTheDocument();
    expect(within(chart).getByText("69,400")).toBeInTheDocument();

    const ind = screen.getByRole("region", { name: "종목 지표" });
    expect(within(ind).getByText("+0.21%")).toBeInTheDocument(); // VWAP 대비
    expect(within(ind).getByText("과매수 구간 (70 이상)")).toBeInTheDocument();
    expect(within(ind).getByText("1.82배")).toBeInTheDocument();
    expect(within(ind).getByText("매수 조건 충족 (1.5배 이상)")).toBeInTheDocument();

    await user.click(within(chart).getByRole("button", { name: "5분" }));
    expect(await within(chart).findByText("005930:300:2:1")).toBeInTheDocument();
    await user.click(within(chart).getByRole("button", { name: "000660" }));
    expect(await within(chart).findByText("000660:300:2:1")).toBeInTheDocument();
    expect(asked).toEqual(["005930:60", "005930:300", "000660:300"]);
  });

  it("shows today's symbols with net buying in 억 and held symbols outside the list, and opens a chart on click", async () => {
    const asked: string[] = [];
    server.use(
      http.get("/api/trader/chart", ({ request }) => {
        const sym = new URL(request.url).searchParams.get("symbol")!;
        asked.push(sym);
        return HttpResponse.json({ ...mockTraderChart, symbol: sym });
      })
    );
    const { user } = renderDashboard();
    const strip = await screen.findByRole("region", { name: "오늘의 종목" });
    expect(within(strip).getByText(/자동 \(외국인·기관 순매수 상위\) · 2026-11-26/)).toBeInTheDocument();
    expect(within(strip).getByText("SK하이닉스")).toBeInTheDocument();
    expect(within(strip).getByText("순매수 +350억")).toBeInTheDocument();
    expect(within(strip).getByText("항상 포함")).toBeInTheDocument();
    expect(within(strip).getByText("목록 밖 보유 — 청산까지 계속 봄")).toBeInTheDocument();
    expect(within(strip).getByText(/뺀 종목 1개/)).toBeInTheDocument();
    await user.click(within(strip).getByRole("button", { name: /SK하이닉스/ }));
    const chart = screen.getByRole("region", { name: "종목 차트" });
    expect(await within(chart).findByText("000660:60:2:1")).toBeInTheDocument();
    expect(asked.at(-1)).toBe("000660");
  });

  it("uses a dropdown for the chart symbol when many symbols are watched", async () => {
    server.use(
      http.get("/api/trader/chart", ({ request }) =>
        HttpResponse.json({
          ...mockTraderChart,
          symbol: new URL(request.url).searchParams.get("symbol"),
          symbols: ["005930", "000660", "035420", "036930", "009150"],
        })
      )
    );
    const { user } = renderDashboard();
    const chart = await screen.findByRole("region", { name: "종목 차트" });
    const pick = await within(chart).findByRole("combobox", { name: "종목" });
    expect(within(pick).getByRole("option", { name: "SK하이닉스 (000660)" })).toBeInTheDocument();
    await user.selectOptions(pick, "036930");
    expect(await within(chart).findByText("036930:60:2:1")).toBeInTheDocument();
  });

  it("shows score trend with thresholds, score parts and a hover readout", async () => {
    const { user } = renderDashboard();
    const trend = await screen.findByRole("region", { name: "점수 추이 (점수 전략)" });
    const plot = await within(trend).findByRole("img", { name: /점수 추이 2개 판단/ });
    expect(within(trend).getByText("매수 80")).toBeInTheDocument();
    expect(within(trend).getByText("합계 57")).toBeInTheDocument();
    plot.focus();
    await user.keyboard("{ArrowRight}");
    const tip = within(trend).getByRole("status");
    expect(tip).toHaveTextContent("09:30");
    expect(tip).toHaveTextContent("합계42");

    const parts = screen.getByRole("region", { name: "점수 항목 (시장 맥락)" });
    expect(within(parts).getByText("코스피 +0.32%")).toBeInTheDocument();
    expect(within(parts).getByText(/사용 안 함 — VIX 데이터 없음·지연/)).toBeInTheDocument();
  });

  it("shows today's stats and rejection reasons", async () => {
    renderDashboard();
    expect(await screen.findByText("4건")).toBeInTheDocument();
    expect(screen.getByText("매수 2 · 매도 2")).toBeInTheDocument();
    expect(screen.getByText("오늘 1/2 · 전체 5/10")).toBeInTheDocument();
    expect(screen.getAllByText("+438").length).toBeGreaterThan(0); // 거래당 평균 손익 (숫자 카드 + 거래 결과)
    expect(screen.getAllByText("2,920").length).toBeGreaterThan(0); // 오늘 비용 (숫자 카드 + 비용 구성 가운데)
    const rej = screen.getByRole("region", { name: "오늘 막힌 주문 (위험 관리)" });
    expect(within(rej).getByText("손익비 부족")).toBeInTheDocument();
    expect(within(rej).getByText("7건")).toBeInTheDocument();
    expect(within(rej).getByText("예: 비용 차감 손익비 0.92 < 1.5")).toBeInTheDocument();
  });

  it("shows asset mix, trade result and cost donuts with legends that carry the values", async () => {
    const { user } = renderDashboard();
    const mix = await screen.findByRole("region", { name: "자산 구성" });
    const legend = await within(mix).findByRole("list", { name: "자산 구성 범례" });
    expect(within(legend).getByText("현금")).toBeInTheDocument();
    expect(within(legend).getByText("9,124,526")).toBeInTheDocument();
    expect(within(legend).getByText("삼성전자")).toBeInTheDocument(); // 종목 이름
    expect(within(legend).getByText("981,400")).toBeInTheDocument();
    // 도넛을 짚으면 가운데가 그 조각으로 바뀐다
    const donut = within(mix).getByRole("img", { name: /자산 구성: 현금 9,124,526/ });
    donut.focus();
    await user.keyboard("{ArrowRight}");
    expect(within(mix).getByRole("status")).toHaveTextContent("현금");

    const trades = screen.getByRole("region", { name: "거래 결과" });
    expect(within(trades).getByRole("status")).toHaveTextContent("50%승률");
    expect(within(trades).getAllByText("5건").length).toBe(2); // 이긴 5 · 진 5
    await user.click(within(trades).getByRole("button", { name: "오늘" }));
    expect(within(trades).getAllByText("1건").length).toBe(2);

    const cost = screen.getByRole("region", { name: "오늘 비용 구성" });
    expect(within(cost).getByText("2,800")).toBeInTheDocument(); // 세금
    expect(screen.getByRole("region", { name: "전략별 오늘 활동" })).toBeInTheDocument();
  });

  it("shows equity with a drawdown chart that reads out values", async () => {
    const { user } = renderDashboard();
    const eq = await screen.findByRole("region", { name: "평가금액·낙폭" });
    const plot = await within(eq).findByRole("img", { name: /평가금액 추이 3개 점/ });
    plot.focus();
    await user.keyboard("{ArrowLeft}");
    expect(within(eq).getByRole("status")).toHaveTextContent("지금");
    expect(within(eq).getByRole("status")).toHaveTextContent("-0.45%");
  });

  it("shows risk gauges and positions with weights in the down tone for losses", async () => {
    renderDashboard();
    const risk = await screen.findByRole("region", { name: "리스크" });
    expect(within(risk).getByRole("meter", { name: "하루 손실 한도 사용률" })).toBeInTheDocument();
    expect(await within(risk).findByRole("meter", { name: "005930" })).toHaveAttribute("aria-valuenow", "9.7");
    const positions = screen.getByRole("region", { name: "보유 종목" });
    const pnl = within(positions).getByText("-1,400");
    expect(pnl.className).toContain("text-info-soft-fg");
  });

  it("lists strategies with a status bar of recent decisions", async () => {
    renderDashboard();
    const list = await screen.findByRole("region", { name: "전략" });
    // 한글 이름 + 한 줄 요약 (개요는 짧게)
    expect(await within(list).findByText("이동평균 교차")).toBeInTheDocument();
    expect(within(list).getByText("장중 점수")).toBeInTheDocument();
    expect(within(list).getByText(/짧은 이동평균이 긴 이동평균을 위로 뚫으면 사고/)).toBeInTheDocument();
    expect(within(list).getByText(/그림자 \(주문 없이 신호·성과만 기록\)/)).toBeInTheDocument();
    expect(within(list).getByRole("switch", { name: "이동평균 교차 끄기" })).toHaveAttribute("aria-checked", "true");
  });

  it("shows the volatility target shadow record on the strategy tab", async () => {
    const { user } = renderDashboard();
    await openTab(user, "전략");
    const vt = await screen.findByRole("region", { name: "변동성 타깃 (그림자)" });
    expect(within(vt).getByText("코스피200 ETF(069500) · 주문하지 않는 기록")).toBeInTheDocument();
    expect(within(vt).getByText(/비중 = 1년 평균 변동성 ÷ 최근 20일 변동성 \(50%~100%/)).toBeInTheDocument();
    expect(within(vt).getByText(/10%p 넘게 달라질 때만/)).toBeInTheDocument();
    // 핵심 숫자 — Decimal 문자열 그대로
    expect(await within(vt).findByText("98.1%")).toBeInTheDocument(); // 지금 비중
    expect(within(vt).getAllByText("82.5%").length).toBeGreaterThan(0); // 목표 비중
    expect(within(vt).getByText("18.3%")).toBeInTheDocument(); // 20일 변동성
    expect(within(vt).getByText("15.1%")).toBeInTheDocument(); // 1년 평균
    expect(within(vt).getByText("다음 거래일 시가에 98.1% → 82.5% 조정 예정 (판단 2026-11-27)")).toBeInTheDocument();
    // 그래프: 참고 구간 표시 + 범례 수익률
    expect(within(vt).getByText("참고: 이미 본 기간")).toBeInTheDocument();
    expect(within(vt).getByText(/참고: 이미 본 기간 \(그림자 시작 2026-11-27 전\)/)).toBeInTheDocument();
    expect(within(vt).getAllByText("+8.12%").length).toBeGreaterThan(0);
    expect(within(vt).getAllByText("+10.12%").length).toBeGreaterThan(0);
    // 구간 표: 참고 / 그림자 기록 (아직 한 점뿐)
    const ref = within(vt).getByRole("row", { name: /참고 \(이미 본 기간\)/ });
    expect(within(ref).getByText("-9.10%")).toBeInTheDocument();
    expect(within(ref).getByText("-15.00%")).toBeInTheDocument();
    expect(within(ref).getByText("81.2%")).toBeInTheDocument();
    expect(within(ref).getByText("7")).toBeInTheDocument();
    expect(within(vt).getByRole("row", { name: /그림자 기록 쌓이는 중 \(1일째\)/ })).toBeInTheDocument();
    // 최근 조정 (최신이 위)
    const rows = within(vt).getAllByRole("row").filter((r) => /^2026-/.test(r.textContent ?? ""));
    expect(rows[0]).toHaveTextContent("2026-11-27다음 거래일 시가 (예정)98.1% → 82.5%");
    expect(rows[1]).toHaveTextContent("2026-06-052026-06-08100% → 70%");
    expect(within(vt).getByText(/주 1회 판단이라 비교에 몇 달이 걸립니다/)).toBeInTheDocument();

    // 짚으면 그날 값
    const chart = within(vt).getByRole("img", { name: /그림자 계좌와 ETF 단순 보유 추이 5일/ });
    chart.focus();
    await user.keyboard("{ArrowRight}");
    const tip = await within(vt).findByRole("status");
    expect(tip).toHaveTextContent("2026-11-21 · 참고 구간");
    expect(tip).toHaveTextContent("100%");
  });

  it("shows the universe selection effect and breadth signal outcomes on the strategy tab", async () => {
    const { user } = renderDashboard();
    await openTab(user, "전략");
    const up = await screen.findByRole("region", { name: "종목 선정 효과" });
    expect(await within(up).findByText("3일")).toBeInTheDocument();
    expect(within(up).getByText("15일 전에는 판단하지 않음")).toBeInTheDocument();
    expect(within(up).getByText("평균 초과 수익").parentElement).toHaveTextContent("+0.40%");
    // 최근 날이 위, 데이터 없는 날은 사유
    const upRows = within(up).getAllByRole("row").slice(1);
    expect(upRows.map((r) => within(r).getAllByRole("cell")[0].textContent)).toEqual(["2026-12-10", "2026-12-09", "2026-12-08"]);
    expect(within(upRows[0]).getAllByRole("cell").map((c) => c.textContent)).toEqual(["2026-12-10", "2/2개", "-0.20%", "+0.10%", "-0.30%"]);
    expect(within(upRows[1]).getByText("069500 시세 없음")).toBeInTheDocument();

    const br = screen.getByRole("region", { name: "시장 폭 신호 (그림자)" });
    expect(within(br).getByText("12.5%")).toBeInTheDocument();
    expect(within(br).getByText("2026-12-10 · 36/288종목")).toBeInTheDocument();
    const [signal] = within(br).getAllByRole("row").slice(1);
    expect(within(signal).getAllByRole("cell").map((c) => c.textContent)).toEqual(["2026-11-02", "33.0%", "2026-11-03", "+2.10%", "대기"]);
    expect(within(br).getByText("6번 평균 (비교 기준)")).toBeInTheDocument();
  });

  it("explains empty universe effect and breadth records", async () => {
    server.use(http.get("/api/trader/status", () => HttpResponse.json({ ...mockTraderStatus, universePerf: null, breadth: null })));
    const { user } = renderDashboard();
    await openTab(user, "전략");
    const up = await screen.findByRole("region", { name: "종목 선정 효과" });
    expect(await within(up).findByText(/15:45 이후 첫 기록/)).toBeInTheDocument();
    const br = screen.getByRole("region", { name: "시장 폭 신호 (그림자)" });
    expect(within(br).getByText("엔진이 평일 20:30 이후 첫 기록을 남기면 보입니다.")).toBeInTheDocument();
  });

  it("explains when the engine has not written the volatility target record yet", async () => {
    server.use(http.get("/api/trader/status", () => HttpResponse.json({ ...mockTraderStatus, voltarget: null })));
    const { user } = renderDashboard();
    await openTab(user, "전략");
    const vt = await screen.findByRole("region", { name: "변동성 타깃 (그림자)" });
    expect(await within(vt).findByText("엔진이 평일 20:30 이후 첫 기록을 남기면 보입니다.")).toBeInTheDocument();
    expect(within(vt).queryByText("참고: 이미 본 기간")).not.toBeInTheDocument();
  });

  it("says the shadow record has not started when no point is on or after the start day", async () => {
    server.use(
      http.get("/api/trader/status", () =>
        HttpResponse.json({ ...mockTraderStatus, voltarget: { ...mockTraderStatus.voltarget, started: "2026-11-30", pending: null } })
      )
    );
    const { user } = renderDashboard();
    await openTab(user, "전략");
    const vt = await screen.findByRole("region", { name: "변동성 타깃 (그림자)" });
    expect(await within(vt).findByRole("row", { name: /그림자 기록 기록 시작 전/ })).toBeInTheDocument();
    expect(within(vt).queryByText(/조정 예정/)).not.toBeInTheDocument();
  });

  it("turns a strategy off without a code, and asks for the code to turn it back on", async () => {
    const sent: unknown[] = [];
    server.use(
      http.post("/api/trader/control/strategies/:id", async ({ request, params }) => {
        sent.push([params.id, await request.json()]);
        return HttpResponse.json({ ok: true });
      })
    );
    const { user } = renderDashboard({ stepUpUntil: null });
    const list = await screen.findByRole("region", { name: "전략" });
    await user.click(await within(list).findByRole("switch", { name: "이동평균 교차 끄기" }));
    expect(screen.queryByRole("dialog", { name: "2단계 인증" })).not.toBeInTheDocument();
    expect(sent).toEqual([["ma_cross", { enabled: false }]]);

    await user.click(within(list).getByRole("switch", { name: "이동평균 교차 켜기" }));
    const dialog = await screen.findByRole("dialog", { name: "2단계 인증" });
    await user.type(within(dialog).getByLabelText("인증 코드"), "123456");
    await user.click(within(dialog).getByRole("button", { name: "확인" }));
    await vi.waitFor(() => expect(sent).toEqual([["ma_cross", { enabled: false }], ["ma_cross", { enabled: true }]]));
  });

  it("halts with a reason (no code) and offers resume when halted", async () => {
    let body: unknown = null;
    server.use(
      http.post("/api/trader/control/halt", async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({ ok: true });
      })
    );
    const { user } = renderDashboard();
    await user.click(await screen.findByRole("button", { name: "긴급 정지" }));
    const dialog = screen.getByRole("dialog", { name: "긴급 정지" });
    await user.type(within(dialog).getByLabelText(/사유/), "점검");
    await user.click(within(dialog).getByRole("button", { name: "지금 정지" }));
    await vi.waitFor(() => expect(body).toEqual({ reason: "점검" }));
  });

  it("shows the halt alert and needs the confirm word and code to resume", async () => {
    server.use(
      http.get("/api/trader/status", () =>
        HttpResponse.json({
          ...mockTraderStatus,
          killswitch: { halted: true, reason: "manual", updatedAt: null, updatedBy: "web:owner" },
          alerts: [{ level: "error", code: "HALTED", message: "긴급 정지 상태입니다 — manual" }],
        })
      )
    );
    const { user } = renderDashboard({ stepUpUntil: null });
    expect(await screen.findByText("긴급 정지 상태입니다 — manual")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "재개…" }));
    const dialog = screen.getByRole("dialog", { name: "엔진 재개" });
    const submit = within(dialog).getByRole("button", { name: "재개" });
    expect(submit).toBeDisabled();
    await user.type(within(dialog).getByLabelText(/재개.*입력/), "재개");
    await user.click(submit);
    expect(await screen.findByRole("dialog", { name: "2단계 인증" })).toBeInTheDocument();
  });

  it("shows a clean activity log: categories, Korean titles, settings changes and collapsed repeats", async () => {
    const { user } = renderDashboard();
    await openTab(user, "활동 로그");
    const log = await screen.findByRole("region", { name: "활동 로그" });
    // 날짜 머리말
    expect(await within(log).findByText(/11월 26일/)).toBeInTheDocument();
    // 같은 거부가 연달아 나오면 한 줄 + "같은 내용 2번"
    expect(within(log).getAllByText("위험 관리가 주문을 막음 — 손익비 부족")).toHaveLength(1);
    const more = within(log).getByRole("button", { name: "같은 내용 2번 펼치기" });
    await user.click(more);
    expect(within(log).getByText(/비용 차감 손익비 0.95 < 1.5/)).toBeInTheDocument();
    // 설정 변경은 이름·단위로
    expect(within(log).getByText("최소 손익비")).toBeInTheDocument();
    expect(within(log).getByText("7bp")).toBeInTheDocument();
    expect(within(log).getByText("화면 · owner")).toBeInTheDocument();
    // 체결: 전략 한글 이름
    expect(within(log).getByText("매수 체결")).toBeInTheDocument();
    expect(within(log).getByText("13주 × 70,171원")).toBeInTheDocument();
    expect(within(log).getAllByText("이동평균 교차").length).toBeGreaterThan(0);

    // 요약: 종류 도넛을 누르면 그 종류만
    const kinds = screen.getByRole("region", { name: "종류" });
    await user.click(within(kinds).getByRole("button", { name: /^체결/ }));
    expect(within(log).queryByText(/위험 관리가 주문을 막음/)).not.toBeInTheDocument();
    expect(within(log).getByText("매수 체결")).toBeInTheDocument();
    await user.click(within(kinds).getByRole("button", { name: /^체결/ }));
    expect(within(screen.getByRole("region", { name: "수준" })).getByRole("button", { name: /경고\s*3/ })).toBeInTheDocument();

    // 수준·종류 거르기
    await user.click(within(log).getByRole("button", { name: "경고 3" }));
    expect(within(log).queryByText("매수 체결")).not.toBeInTheDocument();
    await user.click(within(log).getByRole("button", { name: "데이터" }));
    expect(within(log).getByText("봉 누락 3개")).toBeInTheDocument();
    expect(within(log).queryByText(/위험 관리가 주문을 막음/)).not.toBeInTheDocument();
    // 묶기를 끄면 하나씩
    await user.click(within(log).getByRole("button", { name: "모든 종류" }));
    await user.click(within(log).getByLabelText("같은 내용 묶기"));
    expect(within(log).getAllByText("위험 관리가 주문을 막음 — 손익비 부족")).toHaveLength(2);
  });

  it("keeps decisions and signal performance on their own tab", async () => {
    const { user } = renderDashboard();
    await openTab(user, "판단·성과");
    const table = await screen.findByRole("region", { name: "판단 기록" });
    expect(await within(table).findByText("그림자")).toBeInTheDocument();
    // 한글 전략·신호·사유·위험 관리 결과
    expect(within(table).getAllByText("이동평균 교차").length).toBeGreaterThanOrEqual(2); // 표 2줄 + 전략 고르기
    expect(within(table).getAllByText("골든크로스 — 짧은 이동평균이 긴 이동평균을 위로 돌파").length).toBe(2);
    expect(within(table).getByText("주문 승인")).toBeInTheDocument();
    expect(within(table).getByText("기록만 (그림자)")).toBeInTheDocument();
    expect(within(table).getByText("손익비 부족")).toBeInTheDocument();
    expect(within(table).getByText("비용 차감 손익비 0.92 < 1.5")).toBeInTheDocument();
    expect(within(table).getByText("90점")).toBeInTheDocument();
    expect(within(table).getByText("손익비 1.05")).toBeInTheDocument();
    // 자세히: 점수 항목·무효 조건
    await user.click(within(table).getAllByRole("button", { name: "자세히" })[0]);
    expect(within(table).getByText("수급 (외국인·기관)")).toBeInTheDocument();
    expect(within(table).getByText("사용 안 함 — VIX 데이터 없음·지연")).toBeInTheDocument();
    expect(within(table).getByText(/VWAP 하회 · 거래량 감소/)).toBeInTheDocument();
    await user.click(within(table).getAllByRole("button", { name: "자세히" })[0]);
    expect(within(table).getByText(/짧은 이동평균 70,120.0 · 긴 이동평균 70,050.5/)).toBeInTheDocument();

    // 요약: 신호 분포·위험 관리 결과 (목록 기준)
    const dist = screen.getByRole("region", { name: "신호 분포" });
    expect(within(dist).getByRole("img", { name: /신호 분포: 매수 3건/ })).toBeInTheDocument();
    const risk = screen.getByRole("region", { name: "위험 관리 결과" });
    expect(within(risk).getByRole("status")).toHaveTextContent("33%승인 비율"); // 승인 1 / 위험 관리 결과 3

    // 신호 성과: 전략·신호 카드, 기간별
    const perf = screen.getByRole("region", { name: "신호 성과" });
    expect(within(perf).getByText("장중 점수")).toBeInTheDocument();
    expect(within(perf).getAllByText("5분 뒤").length).toBeGreaterThan(0);
    // 그래프: 기간별 평균 수익률 막대(값을 직접 씀) + 승률 링
    expect(within(perf).getByRole("img", { name: /기간별 평균 수익률: 5분 뒤 \+0\.12%/ })).toBeInTheDocument();
    expect(within(perf).getByRole("meter", { name: "5분 뒤 승률" })).toHaveAttribute("aria-valuenow", "75");
    expect(within(perf).getAllByText("75%").length).toBeGreaterThan(0);
    expect(within(perf).getByText("평가 4건 · 대기 1건")).toBeInTheDocument();
  });

  it("shows the measured buy cost next to the slippage setting, with the same period", async () => {
    const asked: (string | null)[] = [];
    server.use(
      http.get("/api/trader/costs", ({ request }) => {
        asked.push(new URL(request.url).searchParams.get("days"));
        return HttpResponse.json({
          slippageBps: "10",
          rows: [
            {
              strategyId: "ma_cross", signals: 12, withBook: 4, quoteOnly: 7, halfSpreadBp: "6.1234", sweepBp: "12.5000",
              worstSweepBp: "21.0000", overSlippageRate: "0.2500", fullRate: "1.0000", level1Rate: "0.7500", avgAgeS: "0.812",
            },
          ],
        });
      })
    );
    const { user } = renderDashboard();
    await openTab(user, "판단·성과");
    const costs = await screen.findByRole("region", { name: "비용 실측" });
    expect(within(costs).getByText(/설정 슬리피지\(편도 10.0bp\)/)).toBeInTheDocument();
    const row = await within(costs).findByRole("row", { name: /^이동평균 교차/ });
    expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual([
      "이동평균 교차", "12건", "4건 (+7)", "6.1bp", "12.5bp", "21.0bp", "25%", "75%", "0.8초",
    ]);
    // 설정 슬리피지(10bp)보다 비싼 칸만 경고색
    const cells = within(row).getAllByRole("cell");
    expect(cells[3]).not.toHaveClass("text-warning-soft-fg");
    expect(cells[4]).toHaveClass("text-warning-soft-fg");
    // 기간은 신호 성과와 같이 바뀐다
    const perf = screen.getByRole("region", { name: "신호 성과" });
    await user.click(within(within(perf).getByRole("group", { name: "기간" })).getByRole("button", { name: "최근 5거래일" }));
    expect(await within(costs).findByText(/최근 5거래일 · 측정만/)).toBeInTheDocument();
    expect(asked).toContain("5");
  });

  it("judges signal performance after costs, with the rule row and a period switch", async () => {
    const asked: (string | null)[] = [];
    server.use(
      http.get("/api/trader/performance", ({ request }) => {
        asked.push(new URL(request.url).searchParams.get("days"));
        return HttpResponse.json([
          {
            strategyId: "intraday_score", action: "BUY", horizon: "30m", count: 40,
            avgReturnPct: "0.0050", winRate: "0.6", avgMfePct: "0.008", avgMaePct: "-0.003", pending: 0,
            costPct: "0.0031000000", netAvgReturnPct: "0.0019000000", netWinRate: "0.55", stdevPct: "0.004",
            worstPct: "-0.0123", tStat: "3.0042", days: 12, dayTStat: "1.7321", baselinePct: "0.0010", baselineCount: "12345", edgePct: "0.0040",
          },
          {
            strategyId: "intraday_score", action: "BUY", horizon: "rule", count: 18,
            avgReturnPct: "-0.0031", winRate: "0.3889", avgMfePct: null, avgMaePct: null, pending: 0,
            costPct: null, netAvgReturnPct: "-0.0031", netWinRate: "0.3889", stdevPct: "0.011",
            worstPct: "-0.0215", tStat: "-1.1957", days: 9, dayTStat: "-0.8000", baselinePct: null, baselineCount: null, edgePct: null,
          },
          {
            strategyId: "intraday_score", action: "BUY", horizon: "rule15m", count: 17,
            avgReturnPct: "0.0012", winRate: "0.4706", avgMfePct: null, avgMaePct: null, pending: 1,
            costPct: null, netAvgReturnPct: "0.0012", netWinRate: "0.4706", stdevPct: "0.02",
            worstPct: "-0.0301", tStat: "0.2474", days: 9, dayTStat: "0.1500", baselinePct: null, baselineCount: null, edgePct: null,
          },
          {
            strategyId: "ma_cross", action: "SELL", horizon: "5m", count: 3,
            avgReturnPct: "0.0005", winRate: "0.6667", avgMfePct: "0.001", avgMaePct: "-0.001", pending: 0,
            costPct: null, netAvgReturnPct: null, netWinRate: null, stdevPct: "0.001",
            worstPct: "-0.0004", tStat: "0.8660", days: 2, dayTStat: "0.5000", baselinePct: null, baselineCount: null, edgePct: null,
          },
        ]);
      })
    );
    const { user } = renderDashboard();
    await openTab(user, "판단·성과");
    const perf = await screen.findByRole("region", { name: "신호 성과" });

    // 매수 카드: 규칙대로 행(1분봉·15분봉)마다 판정, t값은 날짜 묶음 값 (18건·9거래일 → 표본 부족)
    expect(await within(perf).findByText("비용 뒤 평균 -0.31% · 18건 · 9거래일 · t -0.8 — 표본 부족 (30건·15거래일 미만)")).toBeInTheDocument();
    expect(within(perf).getByText("비용 뒤 평균 +0.12% · 17건 · 9거래일 · t 0.2 — 표본 부족 (30건·15거래일 미만)")).toBeInTheDocument();
    expect(within(perf).getByText("규칙대로 (15분봉) 기준 ·", { exact: false })).toBeInTheDocument();
    expect(within(perf).getByText("규칙대로 기준 ·", { exact: false })).toBeInTheDocument();
    const [ruleRow, rule15Row] = within(perf).getAllByRole("row", { name: /^규칙대로/ });
    expect(within(ruleRow).getByText("(1분봉 ATR 손절·목표·15:15 청산, 비용 뒤)")).toBeInTheDocument();
    // 15분봉 ATR 비교 행 — 같은 방식(비용 뒤, 총수익·기준선 칸 없음), 판정은 1분봉 규칙대로 기준 그대로
    expect(within(rule15Row).getByText("규칙대로 (15분봉)")).toBeInTheDocument();
    expect(within(rule15Row).getAllByRole("cell").map((c) => c.textContent)).toEqual(["17 +1", "9", "—", "+0.12%", "—", "0.2", "47%", "-3.01%"]);
    // 규칙대로는 이미 비용 뒤 — 총수익 칸은 비우고 순수익 = 그 값
    expect(within(ruleRow).getAllByRole("cell").map((c) => c.textContent)).toEqual(["18", "9", "—", "-0.31%", "—", "-0.8", "39%", "-2.15%"]);
    // 30분 뒤: 건수·거래일·총수익·순수익(비용 뒤)·기준선 대비·t값(날짜)·비용 뒤 승률·최악. 신호 단위 t값은 칸 제목으로
    const row30 = within(perf).getByRole("row", { name: /^30분 뒤/ });
    const cells30 = within(row30).getAllByRole("cell");
    expect(cells30.map((c) => c.textContent)).toEqual(["40", "12", "+0.50%", "+0.19%", "+0.40%", "1.7", "55%", "-1.23%"]);
    expect(cells30[5]).toHaveAttribute("title", expect.stringContaining("신호 단위 t 3.0"));
    // 매도 카드: 판정 없음, 순수익·비용 뒤 승률 없음
    const sellCard = within(perf).getByText("이동평균 교차").closest("figure")!;
    expect(within(sellCard as HTMLElement).queryByText(/비용 뒤 평균/)).not.toBeInTheDocument();
    const sellRow = within(sellCard as HTMLElement).getByRole("row", { name: /^5분 뒤/ });
    expect(within(sellRow).getAllByRole("cell").map((c) => c.textContent)).toEqual(["3", "2", "+0.05%", "—", "—", "0.5", "—", "-0.04%"]);
    // 비용 설명
    expect(within(perf).getByText(/왕복 0\.31%/)).toBeInTheDocument();

    // 기간: 기본은 전체(days 없음) → 최근 5거래일 → 최근 20거래일
    const period = within(perf).getByRole("group", { name: "기간" });
    expect(within(period).getByRole("button", { name: "전체" })).toHaveAttribute("aria-pressed", "true");
    await user.click(within(period).getByRole("button", { name: "최근 5거래일" }));
    await vi.waitFor(() => expect(asked).toContain("5"));
    await user.click(within(period).getByRole("button", { name: "최근 20거래일" }));
    await vi.waitFor(() => expect(asked).toContain("20"));
    expect(asked[0]).toBeNull();
    expect(within(period).getByRole("button", { name: "최근 20거래일" })).toHaveAttribute("aria-pressed", "true");
  });

  it("passes the pre-registered criteria only with 30+ signals, 15+ days, net > 0 and day-clustered t ≥ 2", async () => {
    const row = (horizon: string, count: number, net: string, t: string, days = 20, signalT = "9.9") => ({
      strategyId: "intraday_score", action: "BUY", horizon, count, avgReturnPct: net, winRate: "0.5", avgMfePct: null,
      avgMaePct: null, pending: 0, costPct: null, netAvgReturnPct: net, netWinRate: "0.5", stdevPct: "0.01",
      worstPct: "-0.01", tStat: signalT, days, dayTStat: t, baselinePct: null, baselineCount: null, edgePct: null,
    });
    const cases: [ReturnType<typeof row>, string][] = [
      [row("rule", 45, "0.0021", "2.4"), "비용 뒤 평균 +0.21% · 45건 · 20거래일 · t 2.4 — 기준 통과 (검토 대상)"],
      // 신호 단위 t 가 커도 날짜 t 가 2 미만이면 미달
      [row("rule", 45, "0.0021", "1.3"), "비용 뒤 평균 +0.21% · 45건 · 20거래일 · t 1.3 — 플러스지만 기준 미달 (t < 2)"],
      [row("rule", 45, "-0.0004", "-0.5"), "비용 뒤 평균 -0.04% · 45건 · 20거래일 · t -0.5 — 비용 뒤 마이너스"],
      // 건수가 넉넉해도 거래일이 15일 미만이면 표본 부족
      [row("rule", 60, "0.0030", "3.1", 14), "비용 뒤 평균 +0.30% · 60건 · 14거래일 · t 3.1 — 표본 부족 (30건·15거래일 미만)"],
      // 규칙대로 평가가 없으면 30분 뒤로
      [row("30m", 31, "0", "0"), "비용 뒤 평균 0.00% · 31건 · 20거래일 · t 0.0 — 비용 뒤 마이너스"],
    ];
    for (const [r, text] of cases) {
      server.use(http.get("/api/trader/performance", () => HttpResponse.json([r])));
      const { user } = renderDashboard();
      await openTab(user, "판단·성과");
      const perf = await screen.findByRole("region", { name: "신호 성과" });
      expect(await within(perf).findByText(text)).toBeInTheDocument();
      cleanup();
    }
  });

  it("reviews a settings change and sends only the changed keys after 2FA", async () => {
    let body: { values: Record<string, string | null> } | null = null;
    server.use(
      http.put("/api/trader/control/settings", async ({ request }) => {
        body = (await request.json()) as typeof body;
        return HttpResponse.json({ version: 3, values: {} });
      })
    );
    const { user } = renderDashboard({ stepUpUntil: "2099-01-01T00:00:00.000Z" });
    await openTab(user, "설정");
    const input = await screen.findByLabelText("슬리피지");
    expect(input).toHaveValue("5");
    expect(screen.getByLabelText("최소 손익비")).toHaveValue("1.2");
    expect(screen.getByText(/운영 설정은 DB 에 저장됩니다/)).toHaveTextContent("마지막 저장 v2 · web:owner");
    await user.clear(input);
    await user.type(input, "7");
    // 장마감 청산을 끄고, 진입 마감을 14:30 으로
    await user.clear(screen.getByLabelText("장마감 청산"));
    const cutoff = screen.getByLabelText("신규 매수 마감");
    expect(cutoff).toHaveValue("15:00");
    await user.clear(cutoff);
    await user.type(cutoff, "14:30");
    await user.click(screen.getByRole("button", { name: "변경 검토" }));
    const dialog = screen.getByRole("dialog", { name: "설정 변경 검토" });
    expect(within(dialog).getByText("슬리피지")).toBeInTheDocument();
    expect(within(dialog).getByText("끔")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "적용" }));
    await vi.waitFor(() => expect(body).not.toBeNull());
    expect(body!.values).toEqual({ slippage_bps: "7", entry_cutoff: "14:30:00", eod_exit: null });
    expect(await screen.findByText(/v3 저장됨/)).toBeInTheDocument();
  });

  it("edits symbol selection and the open-position cap (blank = no limit)", async () => {
    let body: { values: Record<string, string | null> } | null = null;
    server.use(
      http.put("/api/trader/control/settings", async ({ request }) => {
        body = (await request.json()) as typeof body;
        return HttpResponse.json({ version: 3, values: {} });
      })
    );
    const { user } = renderDashboard({ stepUpUntil: "2099-01-01T00:00:00.000Z" });
    await openTab(user, "설정");
    expect(await screen.findByLabelText("선정 방식")).toHaveValue("auto");
    expect(screen.getByText(/저장된 값 3개 · 엔진 적용 3개/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("선정 방식"), "fixed");
    const max = screen.getByLabelText("최대 종목 수");
    await user.clear(max);
    await user.type(max, "05");
    const pinned = screen.getByLabelText("항상 포함 종목");
    await user.clear(pinned);
    await user.type(pinned, "005930, 000660");
    await user.clear(screen.getByLabelText("동시 보유 종목 수"));
    await user.click(screen.getByRole("button", { name: "변경 검토" }));
    const dialog = screen.getByRole("dialog", { name: "설정 변경 검토" });
    expect(within(dialog).getByText("제한 없음")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "적용" }));
    await vi.waitFor(() => expect(body).not.toBeNull());
    expect(body!.values).toEqual({
      universe_mode: "fixed",
      universe_max_symbols: "5",
      universe_pinned: "005930,000660",
      risk_max_open_positions: null,
    });
  });

  it("rejects malformed symbol codes in the pinned list", async () => {
    const { user } = renderDashboard({ stepUpUntil: "2099-01-01T00:00:00.000Z" });
    await openTab(user, "설정");
    const pinned = await screen.findByLabelText("항상 포함 종목");
    await user.clear(pinned);
    await user.type(pinned, "0059;30");
    expect(screen.getByText("형식이 맞지 않는 값이 있습니다.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "변경 검토" })).toBeDisabled();
  });

  it("blocks a malformed time and reverts to the previous version after 2FA", async () => {
    let reverted = false;
    server.use(
      http.post("/api/trader/control/settings/revert", () => {
        reverted = true;
        return HttpResponse.json({ version: 3, restored: 1, values: {} });
      })
    );
    const { user } = renderDashboard({ stepUpUntil: "2099-01-01T00:00:00.000Z" });
    await openTab(user, "설정");
    const cutoff = await screen.findByLabelText("신규 매수 마감");
    await user.clear(cutoff);
    await user.type(cutoff, "3pm");
    expect(screen.getByText("형식이 맞지 않는 값이 있습니다.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "변경 검토" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "직전 설정으로 되돌리기" }));
    const dialog = screen.getByRole("dialog", { name: "직전 설정으로 되돌리기" });
    expect(dialog).toHaveTextContent("v2 대신 v1");
    await user.click(within(dialog).getByRole("button", { name: "되돌리기" }));
    await vi.waitFor(() => expect(reverted).toBe(true));
    expect(await screen.findByText(/v1 값으로 되돌려 v3 저장됨/)).toBeInTheDocument();
  });

  it("explains that settings cannot be saved until the engine moved them to the DB", async () => {
    server.use(
      http.get("/api/trader/status", () =>
        HttpResponse.json({
          ...mockTraderStatus,
          settings: { ...mockTraderStatus.settings, ready: false, savedVersion: 0, previousVersion: null, envIgnored: [] },
        })
      )
    );
    const { user } = renderDashboard({ stepUpUntil: "2099-01-01T00:00:00.000Z" });
    await openTab(user, "설정");
    expect(await screen.findByText(/아직 운영 설정을 DB 로 옮기지 않았습니다/)).toBeInTheDocument();
    expect(screen.getByLabelText("슬리피지")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "직전 설정으로 되돌리기" })).not.toBeInTheDocument();
  });

  it("lists trader.env values that are ignored", async () => {
    server.use(
      http.get("/api/trader/status", () =>
        HttpResponse.json({ ...mockTraderStatus, settings: { ...mockTraderStatus.settings, envIgnored: ["slippage_bps", "eod_exit"] } })
      )
    );
    const { user } = renderDashboard();
    await openTab(user, "설정");
    expect(await screen.findByText(/쓰이지 않는 값: 슬리피지, 장마감 청산/)).toBeInTheDocument();
  });

  it("disables settings changes and warns when 2FA is off", async () => {
    const { user } = renderDashboard({ totpEnabled: false });
    expect(await screen.findByText(/2단계 인증이 설정되지 않았습니다/)).toBeInTheDocument();
    await openTab(user, "설정");
    const input = await screen.findByLabelText("슬리피지");
    await user.clear(input);
    await user.type(input, "7");
    expect(screen.getByRole("button", { name: "변경 검토" })).toBeDisabled();
  });

  it("shows the backend error when the trader DB is not configured", async () => {
    server.use(
      http.get("/api/trader/status", () =>
        HttpResponse.json(
          { error: { code: "TRADER_DB_NOT_CONFIGURED", message: "자동매매 DB 접속 정보가 설정되지 않았습니다." } },
          { status: 503 }
        )
      )
    );
    renderDashboard();
    expect(await screen.findByText("자동매매 DB 접속 정보가 설정되지 않았습니다.")).toBeInTheDocument();
  });

  it("goes back to login when the session has expired (401)", async () => {
    server.use(
      http.get("/api/trader/status", () =>
        HttpResponse.json({ error: { code: "UNAUTHORIZED", message: "Trader login is required." } }, { status: 401 })
      )
    );
    const onSessionExpired = vi.fn();
    render(<TraderDashboard username="owner" onLogout={async () => {}} onSessionExpired={onSessionExpired} />);
    await vi.waitFor(() => expect(onSessionExpired).toHaveBeenCalled());
  });

  it("logs out", async () => {
    const { onLogout, user } = renderDashboard();
    await user.click(screen.getByRole("button", { name: "로그아웃" }));
    expect(onLogout).toHaveBeenCalled();
  });
});
