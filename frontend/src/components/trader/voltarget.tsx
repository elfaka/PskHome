"use client";

import type { TraderVolTarget, TraderVolTargetStats } from "@/api/trader";
import { cn } from "@/lib/cn";
import { TONE_TEXT } from "@/lib/stocksim/format";
import { formatRatioPct, signOf, sumDec } from "@/lib/trader/decimal";

import { Mini, useHoverIndex } from "./charts";
import { DataTable, num, Section, Signed, td } from "./ui";
import { px, SERIES, Tip, TipRow } from "./viz";

/**
 * 변동성 타깃 (그림자) — 엔진이 평일 20:30 이후 하루 한 번 남기는 기록(status.voltarget).
 * 코스피200 ETF(069500) 비중을 1년 평균 변동성 ÷ 최근 20일 변동성으로 정한다 (50~100%, 나머지 현금).
 * 주문하지 않는다. 그림자 기록 시작일(started) 전은 검증에서 이미 본 기간이라 "참고"로만 보인다.
 *
 * 숫자는 Decimal 문자열 그대로 포맷한다. number 는 그래프 픽셀에만 쓴다.
 */

const TITLE = "변동성 타깃 (그림자)";
const VALUE_TONE = SERIES[0];
const HOLD_TONE = SERIES[1];
/** 최근 조정 기록 표시 개수 */
const RECENT_REBALANCES = 8;

/** 비중 "0.8000" → "80%", "0.8245" → "82.5%" */
function weightPct(v: string | null | undefined): string {
  return v == null ? "—" : formatRatioPct(v, 1, false).replace(/\.0%$/, "%");
}

/** 연환산 변동성 "0.183421" → "18.3%" */
function volPct(v: string | null | undefined): string {
  return v == null ? "—" : formatRatioPct(v, 1, false);
}

/** 시작 1 기준 가치 → 누적 수익률 (문자열 덧셈) */
function growth(v: string | null | undefined): string | null {
  return v == null ? null : sumDec([v, "-1"]);
}

function Mdd({ value }: { value: string | null | undefined }) {
  return <span className={signOf(value) === "down" ? TONE_TEXT.down : undefined}>{formatRatioPct(value ?? null, 2, false)}</span>;
}

function ruleText(vt: TraderVolTarget | null): string {
  const r = vt?.rule;
  const min = weightPct(r?.minWeight ?? "0.50");
  const max = weightPct(r?.maxWeight ?? "1.00");
  const band = weightPct(r?.band ?? "0.10").replace(/%$/, "%p");
  return (
    `비중 = 1년 평균 변동성 ÷ 최근 20일 변동성 (${min}~${max}, 나머지 현금). ` +
    `주 1회 그 주 마지막 거래일 종가로 판단해 다음 거래일 시가에, 지금 비중과 ${band} 넘게 달라질 때만 조정합니다. 수수료·슬리피지 포함.`
  );
}

export function VolTargetSection({ vt, className }: { vt: TraderVolTarget | null | undefined; className?: string }) {
  return (
    <Section
      title={TITLE}
      className={className}
      aside={<span className="text-[11px] text-fg-subtle">코스피200 ETF(069500) · 주문하지 않는 기록</span>}
    >
      <p className="mb-3 max-w-3xl text-[11px] text-fg-muted">
        {ruleText(vt ?? null)}
        {vt?.rule.buyCost && vt.rule.sellCost && (
          <span className="text-fg-subtle">
            {" "}
            (편도 비용 매수 {formatRatioPct(vt.rule.buyCost, 3, false)} · 매도 {formatRatioPct(vt.rule.sellCost, 3, false)})
          </span>
        )}
      </p>
      {vt === undefined ? (
        <p className="py-6 text-center text-xs text-fg-subtle">불러오는 중…</p>
      ) : vt === null ? (
        <p className="py-6 text-center text-xs text-fg-subtle">엔진이 평일 20:30 이후 첫 기록을 남기면 보입니다.</p>
      ) : (
        <VolTargetBody vt={vt} />
      )}
      <p className="mt-3 text-[11px] text-fg-subtle">
        주 1회 판단이라 비교에 몇 달이 걸립니다. 참고 구간은 검증에서 이미 본 기간이라 판단 근거로 쓰지 않습니다.
      </p>
    </Section>
  );
}

function VolTargetBody({ vt }: { vt: TraderVolTarget }) {
  const l = vt.latest;
  const liveDays = vt.series.filter((p) => p.date >= vt.started).length;
  const recent = vt.rebalances.slice(-RECENT_REBALANCES).reverse();
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-5">
        <Mini label="지금 비중" value={weightPct(l.weight)} hint="가격 변동 반영" />
        <Mini label="목표 비중" value={weightPct(l.target)} hint={l.weekEnd ? "이번 주 판단일" : "주말에 판단"} />
        <Mini label="20일 변동성" value={volPct(l.vol20)} hint="연환산" />
        <Mini label="1년 평균 변동성" value={volPct(l.volStar)} hint={l.volStar == null ? "1년치가 모자람" : "252거래일 평균"} />
        <Mini label="데이터 기준일" value={vt.dataThrough ?? l.date ?? "—"} hint={`그림자 시작 ${vt.started}`} />
      </div>

      {vt.pending && (
        <p className="rounded-control border border-info/40 bg-info-soft px-3 py-2 text-xs text-info-soft-fg">
          다음 거래일 시가에 {weightPct(vt.pending.before)} → {weightPct(vt.pending.target)} 조정 예정 (판단 {vt.pending.decided})
        </p>
      )}

      <VolTargetChart vt={vt} />

      <DataTable head={["구간", "기간", "그림자 수익", "ETF 수익", "그림자 최대 낙폭", "ETF 최대 낙폭", "평균 비중", "조정 횟수"]}>
        <StatsRow label="참고 (이미 본 기간)" s={vt.stats.reference} empty="기록 없음" />
        <StatsRow label="그림자 기록" s={vt.stats.live} empty={liveDays === 0 ? "기록 시작 전" : `쌓이는 중 (${liveDays}일째)`} />
      </DataTable>

      <div>
        <h3 className="mb-1 text-xs font-medium text-fg-muted">최근 비중 조정</h3>
        <DataTable head={["판단일", "조정일", "비중"]} empty={recent.length === 0}>
          {recent.map((r) => (
            <tr key={r.decided} className="border-b border-line/60 last:border-0">
              <td className={cn(td, "tabular-nums")}>{r.decided}</td>
              <td className={cn(td, "tabular-nums")}>{r.applied ?? <span className="text-fg-subtle">다음 거래일 시가 (예정)</span>}</td>
              <td className={cn(td, "tabular-nums")}>
                {weightPct(r.before)} → {weightPct(r.target)}
              </td>
            </tr>
          ))}
        </DataTable>
      </div>
    </div>
  );
}

function StatsRow({ label, s, empty }: { label: string; s: TraderVolTargetStats | null; empty: string }) {
  return (
    <tr className="border-b border-line/60 last:border-0">
      <th scope="row" className={cn(td, "text-left font-medium")}>
        {label}
      </th>
      {s == null ? (
        <td colSpan={7} className={cn(td, "text-fg-subtle")}>
          {empty}
        </td>
      ) : (
        <>
          <td className={cn(td, "tabular-nums text-fg-muted")}>
            {s.from ?? "—"} ~ {s.to ?? "—"}
          </td>
          <td className={num}>
            <Signed value={s.return} digits={2} pct />
          </td>
          <td className={num}>
            <Signed value={s.holdReturn} digits={2} pct />
          </td>
          <td className={num}>
            <Mdd value={s.mdd} />
          </td>
          <td className={num}>
            <Mdd value={s.holdMdd} />
          </td>
          <td className={num}>{weightPct(s.avgWeight)}</td>
          <td className={num}>{s.trades ?? "—"}</td>
        </>
      )}
    </tr>
  );
}

// ── 그래프: 위 그림자 가치 vs ETF 단순 보유 (시작 1), 아래 비중 (0~100%) — 축은 그래프마다 하나 ─────────

function VolTargetChart({ vt }: { vt: TraderVolTarget }) {
  const pts = vt.series;
  const n = pts.length;
  const W = 600;
  const P = 6;
  const [hi, bind] = useHoverIndex(n, W, P);
  if (n < 2) return <p className="py-8 text-center text-xs text-fg-subtle">추이를 그리려면 일별 기록이 이틀 이상 있어야 합니다.</p>;

  const x = (i: number) => P + (i * (W - 2 * P)) / (n - 1);
  // 그림자 기록 시작 위치 (그 전은 참고 구간). 날짜 문자열 'YYYY-MM-DD' 는 사전순 = 날짜순
  const startIdx = pts.findIndex((p) => p.date >= vt.started);
  const refEndX = startIdx === -1 ? W : startIdx === 0 ? 0 : x(startIdx);

  const VH = 160;
  const vals = pts.map((p) => px(p.value));
  const holds = pts.map((p) => px(p.hold));
  const all = [...vals, ...holds, 1];
  const min = Math.min(...all);
  const max = Math.max(...all);
  const span = max - min || 0.01;
  const vy = (v: number) => VH - P - ((v - min) * (VH - 2 * P)) / span;
  const line = (vs: number[]) => vs.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${vy(v).toFixed(1)}`).join(" ");

  const WH = 60;
  const wy = (v: number) => WH - 2 - Math.max(0, Math.min(1, v)) * (WH - 4);
  const ws = pts.map((p) => px(p.weight));
  // 계단: 그날 비중을 다음 날까지 유지
  const wLine = ws.map((v, i) => (i === 0 ? `M${x(0).toFixed(1)},${wy(v).toFixed(1)}` : `H${x(i).toFixed(1)} V${wy(v).toFixed(1)}`)).join(" ");
  const wArea = `${wLine} L${x(n - 1).toFixed(1)},${WH} L${x(0).toFixed(1)},${WH} Z`;

  const last = pts[n - 1];
  const hovered = hi != null ? pts[hi] : null;
  const marker = (h: number) =>
    refEndX > 0 && refEndX < W ? (
      <line x1={refEndX} x2={refEndX} y1={0} y2={h} className="stroke-fg-muted" strokeDasharray="4 3" strokeWidth={1} vectorEffect="non-scaling-stroke" />
    ) : null;
  const shade = (h: number) => (refEndX > 0 ? <rect x={0} y={0} width={refEndX} height={h} className="fill-surface-2" /> : null);
  const cursor = (h: number) =>
    hi != null ? <line x1={x(hi)} x2={x(hi)} y1={0} y2={h} className="stroke-fg-muted" strokeWidth={1} vectorEffect="non-scaling-stroke" /> : null;

  return (
    <div>
      <ul className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-fg-muted" aria-label="변동성 타깃 범례">
        <li className="flex items-center gap-1.5 tabular-nums">
          <span className={cn("inline-block h-0.5 w-4", VALUE_TONE.bg)} aria-hidden />
          그림자 계좌 <Signed value={growth(last.value)} digits={2} pct />
        </li>
        <li className="flex items-center gap-1.5 tabular-nums">
          <span className={cn("inline-block h-0.5 w-4", HOLD_TONE.bg)} aria-hidden />
          ETF 단순 보유 <Signed value={growth(last.hold)} digits={2} pct />
        </li>
        <li className="flex items-center gap-1.5">
          <span className="inline-block h-2.5 w-4 rounded-sm border border-line bg-surface-2" aria-hidden />
          참고: 이미 본 기간 (그림자 시작 {vt.started} 전)
        </li>
      </ul>
      <div
        {...bind}
        className="relative cursor-crosshair rounded-control outline-none focus-visible:ring-2 focus-visible:ring-ring"
        role="img"
        aria-label={`그림자 계좌와 ETF 단순 보유 추이 ${n}일, 마지막 그림자 ${formatRatioPct(growth(last.value), 2)} · ETF ${formatRatioPct(growth(last.hold), 2)}. 좌우 화살표로 값을 볼 수 있습니다.`}
      >
        <p className="mb-0.5 text-[10px] text-fg-subtle">가치 (시작 1 = 0%)</p>
        <div className="relative">
          <svg viewBox={`0 0 ${W} ${VH}`} preserveAspectRatio="none" className="h-40 w-full" aria-hidden>
            {shade(VH)}
            <line x1={0} x2={W} y1={vy(1)} y2={vy(1)} className="stroke-line-strong" strokeDasharray="4 4" strokeWidth={1} vectorEffect="non-scaling-stroke" />
            {marker(VH)}
            <path d={line(holds)} className={cn("fill-none", HOLD_TONE.stroke)} strokeWidth={1.5} vectorEffect="non-scaling-stroke" />
            <path d={line(vals)} className={cn("fill-none", VALUE_TONE.stroke)} strokeWidth={2} vectorEffect="non-scaling-stroke" />
            {cursor(VH)}
          </svg>
          {/* 구간 이름 (SVG 가 늘어나므로 글자는 HTML 로) */}
          {refEndX > 0 && (
            <span className="pointer-events-none absolute top-1 left-1 rounded bg-surface/80 px-1 text-[10px] text-fg-muted">참고: 이미 본 기간</span>
          )}
          {refEndX > 0 && refEndX < W && (
            // 오른쪽 끝 가까이면 표시선 왼쪽에 붙인다 (좁은 화면에서 카드 밖으로 넘치지 않게)
            <span
              className="pointer-events-none absolute bottom-1 rounded bg-surface/80 px-1 text-[10px] whitespace-nowrap text-fg-muted"
              style={
                refEndX / W > 0.7
                  ? { right: `${100 - (refEndX / W) * 100}%`, marginRight: 4 }
                  : { left: `${(refEndX / W) * 100}%`, marginLeft: 4 }
              }
            >
              그림자 기록 시작 {vt.started.slice(5)}
            </span>
          )}
        </div>
        <p className="mt-2 mb-0.5 text-[10px] text-fg-subtle">ETF 비중 (0~100%, 점선 50%)</p>
        <svg viewBox={`0 0 ${W} ${WH}`} preserveAspectRatio="none" className="h-14 w-full" aria-hidden>
          {shade(WH)}
          <line x1={0} x2={W} y1={wy(0.5)} y2={wy(0.5)} className="stroke-line-strong" strokeDasharray="4 4" strokeWidth={1} vectorEffect="non-scaling-stroke" />
          {marker(WH)}
          <path d={wArea} className="fill-accent-soft" />
          <path d={wLine} className="fill-none stroke-accent" strokeWidth={1.5} vectorEffect="non-scaling-stroke" />
          {cursor(WH)}
        </svg>
        {hovered && hi != null && (
          <Tip leftPct={(x(hi) / W) * 100}>
            <p className="mb-1 font-medium tabular-nums">
              {hovered.date}
              {hovered.date < vt.started ? " · 참고 구간" : ""}
            </p>
            <TipRow label="그림자 계좌" swatch={VALUE_TONE.bg}>
              <Signed value={growth(hovered.value)} digits={2} pct />
            </TipRow>
            <TipRow label="ETF 단순 보유" swatch={HOLD_TONE.bg}>
              <Signed value={growth(hovered.hold)} digits={2} pct />
            </TipRow>
            <TipRow label="비중">{weightPct(hovered.weight)}</TipRow>
          </Tip>
        )}
        <div className="mt-1 flex justify-between text-[10px] text-fg-subtle tabular-nums">
          <span>{pts[0].date}</span>
          <span>{last.date}</span>
        </div>
      </div>
    </div>
  );
}
