"use client";

import { getTraderCosts, type PerformanceDays, type TraderBreadth, type TraderBreadthTrade, type TraderCostRow, type TraderUniversePerf } from "@/api/trader";
import Alert from "@/components/ui/Alert";
import { cn } from "@/lib/cn";
import { usePolling } from "@/lib/stocksim/usePolling";
import { cmpDec, formatDec, formatRatioPct } from "@/lib/trader/decimal";
import { strategyLabel } from "@/lib/trader/labels";

import { Mini } from "./charts";
import { DataTable, num, Section, Signed, td } from "./ui";

/**
 * 그림자 측정 카드 — 엔진이 장 마감 뒤 남기는 기록(status.universePerf · status.breadth). 주문과 무관하다.
 * 숫자는 Decimal 문자열 그대로 포맷한다.
 */

/** 이 거래일 수 미만이면 결론을 내리지 않는다 (신호 성과 판단 기준과 같다) */
const MIN_DAYS = 15;
const RECENT_DAYS = 10;

function Loading({ text }: { text: string }) {
  return <p className="py-6 text-center text-xs text-fg-subtle">{text}</p>;
}

// ── 종목 선정 효과 ──────────────────────────────────────────────────────────

export function UniversePerfSection({ up }: { up: TraderUniversePerf | null | undefined }) {
  return (
    <Section title="종목 선정 효과" aside={<span className="text-[11px] text-fg-subtle">측정만 · 주문과 무관</span>}>
      <p className="mb-3 max-w-3xl text-[11px] text-fg-muted">
        자동 선정(외국인·기관 순매수 상위) 종목을 그날 정규장 첫 체결에 사서 마지막 체결에 팔았다면, 코스피200 ETF(069500)를 같은 시각에 사고판 것보다
        나았는지입니다 (비용 전, 종목 단순 평균). 신호 성과의 기준선은 같은 종목 안의 비교라 종목 고르기 자체의 효과는 여기서만 보입니다.
      </p>
      {up === undefined ? (
        <Loading text="불러오는 중…" />
      ) : up === null ? (
        <Loading text="엔진이 평일 15:45 이후 첫 기록을 남기면 보입니다 (자동 선정일 때만)." />
      ) : (
        <UniversePerfBody up={up} />
      )}
    </Section>
  );
}

function UniversePerfBody({ up }: { up: TraderUniversePerf }) {
  const s = up.stats;
  const recent = up.days.slice(-RECENT_DAYS).reverse();
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-5">
        <Mini label="기록한 날" value={`${s.days}일`} hint={s.days < MIN_DAYS ? `${MIN_DAYS}일 전에는 판단하지 않음` : "날짜가 표본 단위"} />
        <Mini label="평균 초과 수익" value={<Signed value={s.avgExcess} digits={2} pct />} hint="선정 평균 − 069500" />
        <Mini label="t값 (날짜)" value={s.t == null ? "—" : formatDec(s.t, 1)} hint="2 이상이면 믿을 만함" />
        <Mini label="이긴 날" value={s.winRate == null ? "—" : formatRatioPct(s.winRate, 0, false)} hint="초과 > 0 인 날 비율" />
        <Mini
          label="선정 평균 · 069500"
          value={
            <span className="tabular-nums">
              {formatRatioPct(s.avg, 2)} · {formatRatioPct(s.bench, 2)}
            </span>
          }
          hint="하루 평균 (장중)"
        />
      </div>
      <DataTable head={["날짜", "종목", "선정 평균", "069500", "초과"]} empty={recent.length === 0}>
        {recent.map((d) => (
          <tr key={d.date} className="border-b border-line/60 last:border-0">
            <td className={cn(td, "tabular-nums")}>{d.date}</td>
            <td className={td} title={d.symbols.map((x) => `${x.symbol} ${x.ret == null ? "—" : formatRatioPct(x.ret, 2)}`).join("\n")}>
              {d.status === "OK" ? `${d.n ?? 0}/${d.symbols.length}개` : <span className="text-fg-subtle">{d.reason ?? "데이터 없음"}</span>}
            </td>
            <td className={num}>{d.status === "OK" ? <Signed value={d.avg} digits={2} pct /> : "—"}</td>
            <td className={num}>{d.status === "OK" ? <Signed value={d.bench} digits={2} pct /> : "—"}</td>
            <td className={num}>{d.status === "OK" ? <Signed value={d.excess} digits={2} pct /> : "—"}</td>
          </tr>
        ))}
      </DataTable>
    </div>
  );
}

// ── 시장 폭 신호 ────────────────────────────────────────────────────────────

function TradeCell({ t }: { t: TraderBreadthTrade | null | undefined }) {
  if (t == null) return <td className={num}>—</td>;
  if (t.status === "PENDING") return <td className={cn(num, "text-fg-subtle")}>대기</td>;
  return (
    <td className={num} title={t.exitDate ? `${t.exitDate} 종가 매도` : undefined}>
      <Signed value={t.ret} digits={2} pct />
    </td>
  );
}

export function BreadthSection({ br }: { br: TraderBreadth | null | undefined }) {
  const thr = br?.threshold ? formatRatioPct(br.threshold, 0, false) : "30%";
  return (
    <Section title="시장 폭 신호 (그림자)" aside={<span className="text-[11px] text-fg-subtle">코스피200 ETF(069500) · 주문하지 않는 기록</span>}>
      <p className="mb-3 max-w-3xl text-[11px] text-fg-muted">
        거래대금 상위 300 종목 중 과매도(RSI14 &lt; 30) 비율이 {thr} 이상인 날이 신호입니다. 신호마다 다음 거래일 시가에 069500 을 샀다면 5·40거래일 뒤 종가까지의
        수익(수수료·슬리피지 뒤)을 채우고, 기록을 시작한 뒤 아무 날에 같은 방식으로 샀을 때와 비교합니다. 검증에서 미리 정한 40일 보유는 실패했고 5일은 사후에 본
        것이라, 앞으로의 기록으로만 판단합니다. 1년에 한두 번꼴입니다.
      </p>
      {br === undefined ? <Loading text="불러오는 중…" /> : br === null ? <Loading text="엔진이 평일 20:30 이후 첫 기록을 남기면 보입니다." /> : <BreadthBody br={br} />}
    </Section>
  );
}

function BreadthBody({ br }: { br: TraderBreadth }) {
  const l = br.latest;
  const holds = br.holds.length ? br.holds : [5, 40];
  const rows = [...br.outcomes].reverse();
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Mini
          label="최근 과매도 비율"
          value={l?.ratio == null ? "—" : formatRatioPct(l.ratio, 1, false)}
          hint={l ? `${l.date ?? "—"} · ${l.oversold ?? "—"}/${l.total ?? "—"}종목${l.signal ? " · 신호" : ""}` : "기록 없음"}
        />
        <Mini label="신호" value={`${br.outcomes.length}번`} hint={`비율 ≥ ${br.threshold ? formatRatioPct(br.threshold, 0, false) : "30%"}`} />
        {holds.map((h) => {
          const b = br.baseline[String(h)];
          return (
            <Mini
              key={h}
              label={`아무 날 ${h}일 보유`}
              value={<Signed value={b?.avg ?? null} digits={2} pct />}
              hint={b ? `${b.n}번 평균 (비교 기준)` : "기록 없음"}
            />
          );
        })}
      </div>
      <DataTable head={["신호일", "비율", "매수일", ...holds.map((h) => `${h}일 뒤`)]} empty={rows.length === 0}>
        {rows.map((o) => (
          <tr key={o.date} className="border-b border-line/60 last:border-0">
            <td className={cn(td, "tabular-nums")}>{o.date}</td>
            <td className={num}>{o.ratio == null ? "—" : formatRatioPct(o.ratio, 1, false)}</td>
            <td className={cn(td, "tabular-nums")}>
              {o.status === "NO_DATA" ? <span className="text-fg-subtle">ETF 일봉 없음</span> : (o.entryDate ?? <span className="text-fg-subtle">다음 거래일</span>)}
            </td>
            {holds.map((h) => (
              <TradeCell key={h} t={o.trades[String(h)]} />
            ))}
          </tr>
        ))}
      </DataTable>
      {rows.length === 0 && <p className="text-center text-[11px] text-fg-subtle">아직 신호가 없습니다.</p>}
    </div>
  );
}

// ── 비용 실측 ──────────────────────────────────────────────────────────────

const bp = (v: string | null | undefined) => (v == null ? "—" : `${formatDec(v, 1)}bp`);
const pct0 = (v: string | null | undefined) => (v == null ? "—" : formatRatioPct(v, 0, false));

/** 설정 슬리피지보다 비싸면 경고색 (값이 없으면 색 없음) */
function overTone(v: string | null | undefined, slip: string | null): string {
  return v != null && slip != null && cmpDec(v, slip) === 1 ? "text-warning-soft-fg" : "";
}

/**
 * 비용 실측 — 매수 신호 순간 실제 호가로 샀다면 든 비용과 설정 슬리피지 비교 (신호 성과와 같은 기간).
 * 성과 숫자는 모두 설정 슬리피지를 가정해 비용을 뺀다 — 실제 비용이 더 크면 성과가 실제보다 좋게 보인다.
 */
export function CostSection({ days, periodLabel }: { days: PerformanceDays; periodLabel: string }) {
  const costs = usePolling(`costs:${days}`, () => getTraderCosts(days), 60_000, "비용 실측을 불러오지 못했습니다.");
  const slip = costs.data?.slippageBps ?? null;
  const rows = costs.data?.rows;
  return (
    <Section title="비용 실측" aside={<span className="text-[11px] text-fg-subtle">{periodLabel} · 측정만 · 주문과 무관</span>}>
      <div className="mb-3 max-w-4xl space-y-1 text-[11px] text-fg-muted">
        <p>
          매수 신호가 난 순간의 실제 호가로 샀다면 든 비용입니다 (중간가 대비). <b className="font-medium text-fg">반 스프레드</b>는 최우선 매도호가 − 중간가,{" "}
          <b className="font-medium text-fg">호가 소진</b>은 신호 수량만큼 매도호가를 낮은 가격부터 샀을 때 평균가 − 중간가입니다.
        </p>
        <p>
          신호 성과·규칙대로 수익은 모두 설정 슬리피지(편도 {slip == null ? "—" : `${formatDec(slip, 1)}bp`})를 가정해 비용을 뺍니다. 호가 소진이 이보다 크면
          성과가 실제보다 좋게 보입니다. 매도도 비슷한 스프레드를 낸다고 보면 왕복 비용은 대략 두 배입니다. 2026-12-11 전 신호는 체결 기록의 최우선 호가로 반
          스프레드만 계산했습니다.
        </p>
      </div>
      {costs.error && <Alert className="mb-2">{costs.error}</Alert>}
      {rows === undefined && !costs.error ? (
        <Loading text="불러오는 중…" />
      ) : (
        <DataTable
          head={["전략", "매수 신호", "호가 기록", "반 스프레드", "호가 소진 (평균)", "최악", "설정보다 비쌈", "1호가로 체결", "호가 나이"]}
          empty={rows?.length === 0}
        >
          {rows?.map((r) => <CostRow key={r.strategyId} r={r} slip={slip} />)}
        </DataTable>
      )}
    </Section>
  );
}

function CostRow({ r, slip }: { r: TraderCostRow; slip: string | null }) {
  return (
    <tr className="border-b border-line/60 last:border-0">
      <td className={td}>{strategyLabel(r.strategyId)}</td>
      <td className={num}>{r.signals}건</td>
      <td className={num} title={r.quoteOnly ? `체결 기록 호가로 스프레드만: ${r.quoteOnly}건` : undefined}>
        {r.withBook}건{r.quoteOnly ? <span className="text-fg-subtle"> (+{r.quoteOnly})</span> : null}
      </td>
      <td className={cn(num, overTone(r.halfSpreadBp, slip))}>{bp(r.halfSpreadBp)}</td>
      <td className={cn(num, overTone(r.sweepBp, slip))}>{bp(r.sweepBp)}</td>
      <td className={cn(num, overTone(r.worstSweepBp, slip))}>{bp(r.worstSweepBp)}</td>
      <td className={num}>{pct0(r.overSlippageRate)}</td>
      <td className={num} title={r.fullRate != null ? `호가 잔량으로 다 채움: ${pct0(r.fullRate)}` : undefined}>
        {pct0(r.level1Rate)}
      </td>
      <td className={num}>{r.avgAgeS == null ? "—" : `${formatDec(r.avgAgeS, 1)}초`}</td>
    </tr>
  );
}
