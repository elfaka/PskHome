"use client";

import { useState } from "react";

import type { TraderActivity, TraderDecision, TraderPerformanceRow, TraderStats, TraderStrategyRow, TraderSummary } from "@/api/trader";
import { cn } from "@/lib/cn";
import { formatDec, formatRatioPct, sumDec } from "@/lib/trader/decimal";
import { actionLabel, CATEGORY_LABEL, HORIZON_LABEL, isRuleHorizon, RISK_RESULT, strategyLabel } from "@/lib/trader/labels";

import { useSymbolName } from "./names";
import { Section, Signed } from "./ui";
import {
  type BarSeries,
  CountBars,
  Donut,
  foldSlices,
  Legend,
  OTHER_TONE,
  px,
  Ring,
  SERIES,
  SignedBars,
  type Slice,
  type Tone,
  TipRow,
} from "./viz";

/**
 * /trader 요약 그래프 카드 — 개요(자산 구성·거래 결과·비용 구성·전략별 활동),
 * 판단·성과(신호 분포·위험 관리 결과·시간대별 신호·기간별 성과), 활동 로그(수준·종류·시간대).
 * 백엔드가 이미 주는 데이터만 쓴다. 금액 합은 sumDec(문자열), 그래프 비율만 number.
 */

const KST_HOUR = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Seoul", hour: "2-digit", minute: "2-digit", hour12: false });
const KST_DATE = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit" });

/** KST "HH:MM" → 분 */
function kstMinutes(iso: string): number {
  const [h, m] = KST_HOUR.format(new Date(iso)).split(":").map(Number);
  return h * 60 + m;
}

const STATUS_TONE = {
  error: { fill: "fill-danger", stroke: "stroke-danger", bg: "bg-danger" },
  warn: { fill: "fill-warning", stroke: "stroke-warning", bg: "bg-warning" },
  info: { fill: "fill-fg-subtle", stroke: "stroke-fg-subtle", bg: "bg-fg-subtle" },
} satisfies Record<TraderActivity["level"], Tone>;

// ── 개요: 자산 구성 ──────────────────────────────────────────────────────────

export function AssetMixCard({ summary, className }: { summary: TraderSummary | null; className?: string }) {
  const nameOf = useSymbolName();
  const held = (summary?.positions ?? []).filter((p) => p.marketValue != null && px(p.marketValue) > 0);
  // 종목 색은 종목 코드 순서로 고정한다 (금액 순위가 바뀌어도 같은 종목은 같은 색)
  const { top, rest } = foldSlices(
    held.map((p) => ({ ...p, value: px(p.marketValue) })),
    4
  );
  const order = [...top].sort((a, b) => a.symbol.localeCompare(b.symbol));
  const slices: Slice[] = [
    { key: "cash", label: "현금", value: px(summary?.cash), display: formatDec(summary?.cash ?? null), tone: SERIES[0] },
    ...top.map((p) => ({
      key: p.symbol,
      label: nameOf(p.symbol) ?? p.symbol,
      value: p.value,
      display: formatDec(p.marketValue),
      tone: SERIES[1 + order.indexOf(p)],
    })),
  ];
  if (rest.length) {
    slices.push({
      key: "rest",
      label: `그 밖의 ${rest.length}종목`,
      value: rest.reduce((a, p) => a + p.value, 0),
      display: formatDec(sumDec(rest.map((p) => p.marketValue))),
      tone: OTHER_TONE,
    });
  }
  return (
    <Section
      title="자산 구성"
      className={className}
      aside={<span className="text-[11px] text-fg-subtle tabular-nums">보유 {summary?.positions.length ?? 0}종목</span>}
    >
      <Donut
        title="자산 구성"
        slices={slices}
        center={formatDec(summary?.equity ?? null)}
        centerHint="총자산"
        empty="자산 정보가 없습니다."
      />
    </Section>
  );
}

// ── 개요: 거래 결과 (청산된 거래) ─────────────────────────────────────────────

export function TradeResultCard({ stats, className }: { stats: TraderStats | null; className?: string }) {
  const [scope, setScope] = useState<"today" | "all">("all");
  const t = stats?.trips[scope];
  const wins = t?.wins ?? 0;
  const losses = Math.max(0, (t?.count ?? 0) - wins);
  const slices: Slice[] = [
    { key: "win", label: "이긴 거래", value: wins, display: `${wins}건`, tone: SERIES[0] },
    { key: "loss", label: "진 거래·본전", value: losses, display: `${losses}건`, tone: SERIES[1] },
  ];
  return (
    <Section
      title="거래 결과"
      className={className}
      aside={
        <div role="group" aria-label="기간" className="flex gap-0.5 rounded-control bg-surface-2 p-0.5 text-[11px]">
          {(["today", "all"] as const).map((k) => (
            <button
              key={k}
              type="button"
              aria-pressed={scope === k}
              onClick={() => setScope(k)}
              className={cn("rounded-control px-2 py-0.5", scope === k ? "bg-surface text-fg shadow-card" : "text-fg-muted hover:text-fg")}
            >
              {k === "today" ? "오늘" : "전체"}
            </button>
          ))}
        </div>
      }
    >
      <Donut
        title={`거래 결과 (${scope === "today" ? "오늘" : "전체"})`}
        slices={slices}
        center={t?.count ? formatRatioPct(t.winRate, 0, false) : "—"}
        centerHint="승률"
        empty={scope === "today" ? "오늘 청산된 거래가 없습니다." : "청산된 거래가 없습니다."}
      />
      {t?.count ? (
        <dl className="mt-3 grid grid-cols-2 gap-2 border-t border-line pt-3 text-xs">
          <div>
            <dt className="text-fg-subtle">거래당 평균</dt>
            <dd className="mt-0.5 font-medium">
              <Signed value={t.avgPnl} />
            </dd>
          </div>
          <div>
            <dt className="text-fg-subtle">합계 (비용 차감)</dt>
            <dd className="mt-0.5 font-medium">
              <Signed value={t.netPnl} />
            </dd>
          </div>
        </dl>
      ) : null}
    </Section>
  );
}

// ── 개요: 오늘 비용 구성 ─────────────────────────────────────────────────────

export function CostMixCard({ stats, className }: { stats: TraderStats | null; className?: string }) {
  const t = stats?.today;
  const slices: Slice[] = t
    ? [
        { key: "commission", label: "수수료", value: px(t.commission), display: formatDec(t.commission), tone: SERIES[0] },
        { key: "tax", label: "세금", value: px(t.tax), display: formatDec(t.tax), tone: SERIES[1] },
        { key: "slippage", label: "슬리피지", value: px(t.slippage), display: formatDec(t.slippage), tone: SERIES[2] },
      ]
    : [];
  return (
    <Section
      title="오늘 비용 구성"
      className={className}
      aside={<span className="text-[11px] text-fg-subtle tabular-nums">체결 {t?.fills ?? 0}건</span>}
    >
      <Donut title="오늘 비용 구성" slices={slices} center={t ? formatDec(t.costs) : "—"} centerHint="오늘 비용" empty="오늘 든 비용이 없습니다." />
    </Section>
  );
}

// ── 개요: 전략별 오늘 활동 ───────────────────────────────────────────────────

const STRATEGY_COUNT_SERIES: (BarSeries & { pick: (r: TraderStrategyRow) => number })[] = [
  { key: "signals", label: "신호", tone: SERIES[0], pick: (r) => r.today.signals },
  { key: "orders", label: "주문", tone: SERIES[1], pick: (r) => r.today.orders },
  { key: "fills", label: "체결", tone: SERIES[2], pick: (r) => r.today.fills },
  { key: "rejected", label: "거부", tone: SERIES[3], pick: (r) => r.today.rejected },
];

export function StrategyActivityCard({ rows, className }: { rows: TraderStrategyRow[] | null; className?: string }) {
  const list = rows ?? [];
  return (
    <Section title="전략별 오늘 활동" className={className}>
      <Legend
        className="mb-2"
        series={STRATEGY_COUNT_SERIES.map((s) => ({ ...s, value: list.reduce((a, r) => a + s.pick(r), 0).toLocaleString("ko-KR") }))}
      />
      <CountBars
        title="전략별 오늘 활동"
        stacked={false}
        categories={list.map((r) => ({ key: r.id, label: strategyLabel(r.id), hint: `판단 ${r.today.decisions.toLocaleString("ko-KR")}회${r.shadow ? " · 그림자" : ""}` }))}
        series={STRATEGY_COUNT_SERIES}
        values={STRATEGY_COUNT_SERIES.map((s) => list.map(s.pick))}
        empty="오늘 신호·주문이 아직 없습니다."
      />
    </Section>
  );
}

// ── 판단·성과: 요약 (목록 기준) ──────────────────────────────────────────────

const ACTIONS = ["BUY", "SELL", "EXIT", "HOLD", "WAIT"] as const;
const ACTION_TONE: Record<string, Tone> = { BUY: SERIES[0], SELL: SERIES[1], EXIT: SERIES[2], HOLD: SERIES[3], WAIT: SERIES[4] };

const RISK_GROUPS = [
  { key: "APPROVED", label: RISK_RESULT.APPROVED.label, tone: SERIES[2] },
  { key: "REJECTED", label: "위험 관리 거부", tone: SERIES[1] },
  { key: "SHADOW", label: RISK_RESULT.SHADOW.label, tone: SERIES[0] },
  { key: "OTHER", label: "중복·전략 꺼짐", tone: SERIES[3] },
  { key: "NONE", label: "신호 아님 (보유·관망)", tone: OTHER_TONE },
] as const;

function riskGroup(d: TraderDecision): (typeof RISK_GROUPS)[number]["key"] {
  if (d.riskResult === "APPROVED" || d.riskResult === "REJECTED" || d.riskResult === "SHADOW") return d.riskResult;
  if (d.riskResult) return "OTHER";
  return "NONE";
}

/** 09:00 ~ 15:30, 30분 칸 */
const SESSION_BUCKETS = Array.from({ length: 13 }, (_, i) => 9 * 60 + i * 30);

export function DecisionSummary({ decisions }: { decisions: TraderDecision[] | null }) {
  const list = decisions ?? [];
  const count = (pred: (d: TraderDecision) => boolean) => list.filter(pred).length;
  const actions = ACTIONS.filter((a) => list.some((d) => d.action === a));
  const actionSlices: Slice[] = actions.map((a) => {
    const n = count((d) => d.action === a);
    return { key: a, label: actionLabel(a), value: n, display: `${n}건`, tone: ACTION_TONE[a] };
  });
  const riskSlices: Slice[] = RISK_GROUPS.map((g) => {
    const n = count((d) => riskGroup(d) === g.key);
    return { key: g.key, label: g.label, value: n, display: `${n}건`, tone: g.tone };
  });
  const series: BarSeries[] = actions.map((a) => ({ key: a, label: actionLabel(a), tone: ACTION_TONE[a] }));
  const bucketOf = (d: TraderDecision) => {
    if (!d.ts) return -1;
    const m = kstMinutes(d.ts);
    return m < SESSION_BUCKETS[0] ? -1 : Math.min(SESSION_BUCKETS.length - 1, Math.floor((m - SESSION_BUCKETS[0]) / 30));
  };
  const values = actions.map((a) => SESSION_BUCKETS.map((_, b) => count((d) => d.action === a && bucketOf(d) === b)));
  const label = (m: number) => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
  const days = new Set(list.filter((d) => d.ts).map((d) => KST_DATE.format(new Date(d.ts!)))).size;
  const scope = `아래 목록 ${list.length}건${days > 1 ? ` · ${days}일` : ""}`;
  return (
    <div className="grid gap-4 lg:grid-cols-2 2xl:grid-cols-4">
      <Section title="신호 분포" aside={<span className="text-[11px] text-fg-subtle">{scope}</span>}>
        <Donut title="신호 분포" slices={actionSlices} center={`${list.length}건`} centerHint="판단" empty="판단 기록이 없습니다." />
      </Section>
      <Section title="위험 관리 결과" aside={<span className="text-[11px] text-fg-subtle">{scope}</span>}>
        <Donut
          title="위험 관리 결과"
          slices={riskSlices}
          center={formatShare(count((d) => d.riskResult === "APPROVED"), count((d) => d.riskResult != null))}
          centerHint="승인 비율"
          empty="판단 기록이 없습니다."
        />
      </Section>
      <Section title="시간대별 판단 (30분)" className="lg:col-span-2" aside={<span className="text-[11px] text-fg-subtle">{scope} · 날짜 무관</span>}>
        <Legend className="mb-2" series={series.map((s, k) => ({ ...s, value: values[k].reduce((a, v) => a + v, 0) }))} />
        <CountBars
          title="시간대별 판단"
          categories={SESSION_BUCKETS.map((m) => ({ key: String(m), label: label(m), hint: `~ ${label(m + 30)}` }))}
          series={series}
          values={values}
          xLabelEvery={2}
          empty="정규장 판단 기록이 없습니다."
        />
      </Section>
    </div>
  );
}

/** a / b → "57%" (정수 건수 — 표시용) */
function formatShare(a: number, b: number): string {
  return b > 0 ? `${Math.round((a / b) * 100)}%` : "—";
}

// ── 판단·성과: 신호 성과 (그래프) ─────────────────────────────────────────────

const HORIZONS = ["5m", "15m", "30m", "close"];

export function PerformanceChart({ list }: { list: TraderPerformanceRow[] }) {
  // 규칙대로(rule)는 비용 뒤 값이라 비용 전 막대와 섞지 않는다 (표에서 본다)
  const byHorizon = new Map(list.filter((r) => !isRuleHorizon(r.horizon)).map((r) => [r.horizon, r]));
  const rows = [...HORIZONS.filter((h) => byHorizon.has(h)), ...[...byHorizon.keys()].filter((h) => !HORIZONS.includes(h))].map(
    (h) => byHorizon.get(h)!
  );
  return (
    <div className="space-y-6">
      <div>
        <p className="mb-5 text-[11px] text-fg-muted">기간별 평균 수익률 (신호 방향 기준, 비용 전)</p>
        <SignedBars
          title="기간별 평균 수익률"
          items={rows.map((r) => ({
            key: r.horizon,
            label: HORIZON_LABEL[r.horizon] ?? r.horizon,
            value: r.count ? px(r.avgReturnPct) : null,
            display: r.count ? formatRatioPct(r.avgReturnPct, 2) : "—",
            detail: r.count ? (
              <>
                <TipRow label="평균">{formatRatioPct(r.avgReturnPct, 2)}</TipRow>
                <TipRow label="승률">{formatRatioPct(r.winRate, 0, false)}</TipRow>
                <TipRow label="최대 유리">{formatRatioPct(r.avgMfePct, 2)}</TipRow>
                <TipRow label="최대 불리">{formatRatioPct(r.avgMaePct, 2)}</TipRow>
                <TipRow label="건수">
                  {r.count}
                  {r.pending ? ` (+대기 ${r.pending})` : ""}
                </TipRow>
              </>
            ) : (
              <TipRow label="건수">평가 전{r.pending ? ` (대기 ${r.pending})` : ""}</TipRow>
            ),
          }))}
        />
      </div>
      <div className="flex flex-wrap justify-around gap-3 pt-2" aria-label="기간별 승률">
        {rows.map((r) => (
          <Ring
            key={r.horizon}
            ratio={r.count ? px(r.winRate) : null}
            display={r.count ? formatRatioPct(r.winRate, 0, false) : "—"}
            label={`${HORIZON_LABEL[r.horizon] ?? r.horizon} 승률`}
          />
        ))}
      </div>
    </div>
  );
}

// ── 활동 로그: 요약 ──────────────────────────────────────────────────────────

/** 종류 색은 종류마다 고정 (상위 4개 + 그 밖) */
const CATEGORY_TONE: Record<string, Tone> = {
  trade: SERIES[0],
  order: SERIES[1],
  risk: SERIES[2],
  control: SERIES[3],
  settings: SERIES[3],
  universe: SERIES[4],
  system: SERIES[4],
  data: SERIES[4],
};

type Level = TraderActivity["level"];
const LEVELS: { key: Level; label: string }[] = [
  { key: "error", label: "오류" },
  { key: "warn", label: "경고" },
  { key: "info", label: "정보" },
];

export function ActivitySummary({
  items,
  categoryOf,
  level,
  category,
  onLevel,
  onCategory,
}: {
  items: TraderActivity[];
  categoryOf: (a: TraderActivity) => string;
  level: "all" | Level;
  category: string;
  onLevel: (l: "all" | Level) => void;
  onCategory: (c: string) => void;
}) {
  // 종류: 많은 순 4개 + 그 밖 (색은 종류마다 고정, 같은 색 두 종류가 한 그래프에 나오지 않게 순서대로 다시 고른다)
  const counts = new Map<string, number>();
  for (const a of items) counts.set(categoryOf(a), (counts.get(categoryOf(a)) ?? 0) + 1);
  const { top, rest } = foldSlices(
    [...counts.entries()].map(([key, value]) => ({ key, value })),
    5
  );
  const used = new Set<string>();
  const toneFor = (key: string, i: number): Tone => {
    const pref = CATEGORY_TONE[key];
    const tone = pref && !used.has(pref.fill) ? pref : SERIES.find((s) => !used.has(s.fill)) ?? SERIES[i % SERIES.length];
    used.add(tone.fill);
    return tone;
  };
  const slices: Slice[] = top.map((c, i) => ({ key: c.key, label: CATEGORY_LABEL[c.key] ?? c.key, value: c.value, display: `${c.value}건`, tone: toneFor(c.key, i) }));
  if (rest.length) {
    const n = rest.reduce((a, c) => a + c.value, 0);
    slices.push({ key: "__rest", label: rest.map((c) => CATEGORY_LABEL[c.key] ?? c.key).join("·"), value: n, display: `${n}건`, tone: OTHER_TONE });
  }

  // 시간대: 기록이 걸친 시간이 하루 반 이하면 1시간 칸, 넘으면 하루 칸 (최근 칸까지)
  const stamped = items.filter((a) => a.ts).map((a) => ({ a, t: new Date(a.ts!).getTime() }));
  const newest = stamped.length ? Math.max(...stamped.map((x) => x.t)) : 0;
  const oldest = stamped.length ? Math.min(...stamped.map((x) => x.t)) : 0;
  const hourly = newest - oldest <= 36 * 3600_000;
  const step = hourly ? 3600_000 : 86400_000;
  // KST 기준으로 칸을 맞춘다 (KST = UTC+9)
  const KST = 9 * 3600_000;
  const floor = (t: number) => Math.floor((t + KST) / step) * step - KST;
  const nb = stamped.length ? Math.min(hourly ? 36 : 14, Math.floor((floor(newest) - floor(oldest)) / step) + 1) : 0;
  const start = floor(newest) - (nb - 1) * step;
  const cats = Array.from({ length: nb }, (_, i) => {
    const t = new Date(start + i * step);
    return hourly
      ? { key: String(i), label: `${KST_HOUR.format(t).slice(0, 2)}시`, hint: KST_DATE.format(t).slice(5).replace("-", "/") }
      : { key: String(i), label: KST_DATE.format(t).slice(5).replace("-", "/") };
  });
  const bucket = (t: number) => Math.floor((floor(t) - start) / step);
  const values = LEVELS.map((l) => cats.map((_, b) => stamped.filter((x) => x.a.level === l.key && bucket(x.t) === b).length));
  const levelCount = (l: Level) => items.filter((a) => a.level === l).length;

  return (
    <div className="grid gap-4 lg:grid-cols-2 2xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(0,2fr)]">
      <Section title="수준" aside={<span className="text-[11px] text-fg-subtle">최근 {items.length}건 · 누르면 거르기</span>}>
        <div className="grid grid-cols-3 gap-2">
          {LEVELS.map((l) => {
            const active = level === l.key;
            return (
              <button
                key={l.key}
                type="button"
                aria-pressed={active}
                onClick={() => onLevel(active ? "all" : l.key)}
                className={cn(
                  "rounded-card border p-3 text-left transition",
                  active ? "border-accent bg-accent-soft" : "border-line hover:bg-surface-hover"
                )}
              >
                <span className="flex items-center gap-1.5 text-xs text-fg-muted">
                  <span className={cn("h-2 w-2 rounded-full", STATUS_TONE[l.key].bg)} aria-hidden />
                  {l.label}
                </span>
                <span className="mt-1 block text-2xl font-semibold tabular-nums text-fg">{levelCount(l.key)}</span>
              </button>
            );
          })}
        </div>
        <p className="mt-3 text-[11px] text-fg-subtle">
          오류는 엔진 중지·DB 장애처럼 바로 볼 일, 경고는 위험 관리 거부·데이터 이상, 정보는 체결·설정 변경 같은 기록입니다.
        </p>
      </Section>
      <Section title="종류" aside={<span className="text-[11px] text-fg-subtle">누르면 거르기</span>}>
        <Donut
          title="활동 종류"
          slices={slices}
          center={`${items.length}건`}
          centerHint="전체"
          selected={category === "all" ? null : category}
          onSelect={(k) => onCategory(k == null || k === "__rest" ? "all" : k)}
          empty="기록이 없습니다."
        />
      </Section>
      <Section title={hourly ? "시간대별 (1시간)" : "날짜별"} className="lg:col-span-2 2xl:col-span-1">
        <Legend className="mb-2" series={LEVELS.map((l) => ({ key: l.key, label: l.label, tone: STATUS_TONE[l.key] }))} />
        <CountBars
          title={hourly ? "시간대별 활동" : "날짜별 활동"}
          categories={cats}
          series={LEVELS.map((l) => ({ key: l.key, label: l.label, tone: STATUS_TONE[l.key] }))}
          values={values}
          xLabelEvery={nb > 18 ? 4 : nb > 9 ? 2 : 1}
          empty="기록이 없습니다."
        />
      </Section>
    </div>
  );
}
