"use client";

import type { TraderSwing, TraderWeekly, TraderWeeklyRow } from "@/api/trader";
import Alert from "@/components/ui/Alert";
import Badge from "@/components/ui/Badge";
import { cn } from "@/lib/cn";
import { formatDec, formatKst, formatRatioPct } from "@/lib/trader/decimal";
import { actionLabel, RISK_RESULT, splitRiskReason, strategyLabel, WEEKLY_STRATEGY_IDS } from "@/lib/trader/labels";

import { SymbolText } from "./names";
import { DataTable, num, Section, Signed, td } from "./ui";

/**
 * 주간 판단 (목표 비중) — 엔진 strategy/weekly.py.
 *
 * - C2 28일 모멘텀이 주문한다: 일요일 일봉 종가 → 월요일 09:00 KST 이후 종목 칸(총자산 ÷ 종목 수)을 목표 비중에 맞춘다
 * - C1·C3 는 그림자 — 목표 비중만 기록한다
 * - 손절·목표가가 없는 전략이라 낙폭 안내를 늘 보인다 (2026-12-01 사용자 결정)
 */

const ORDER_ID = "c2_momentum";
const SHADOW_IDS = WEEKLY_STRATEGY_IDS.filter((id) => id !== ORDER_ID);

/** "1" → 보유, "0" → 현금, 그 사이 → 비중 % */
function targetText(w: string | null): string {
  if (w == null) return "판단 불가";
  if (/^1(\.0*)?$/.test(w)) return "보유 100%";
  if (/^0(\.0*)?$/.test(w)) return "현금 (0%)";
  return `보유 ${formatRatioPct(w, 0, false)}`;
}

function targetTone(w: string | null): "danger" | "info" | "neutral" | "accent" {
  if (w == null) return "neutral";
  if (/^0(\.0*)?$/.test(w)) return "info";
  return /^1(\.0*)?$/.test(w) ? "danger" : "accent";
}

/** (전략, 마켓) 마다 최신부터 */
function groupRows(rows: TraderWeeklyRow[]): Map<string, TraderWeeklyRow[]> {
  const out = new Map<string, TraderWeeklyRow[]>();
  for (const r of rows) {
    const k = `${r.strategyId}|${r.symbol}`;
    out.set(k, [...(out.get(k) ?? []), r]);
  }
  for (const list of out.values()) list.sort((a, b) => b.id - a.id);
  return out;
}

/** 같은 주에 여러 번 기록(재시도·재시작)됐으면 그 주의 마지막 것만 */
function perWeek(list: TraderWeeklyRow[]): TraderWeeklyRow[] {
  const seen = new Set<string>();
  return list.filter((r) => {
    const k = r.week ?? String(r.id);
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
}

/** T2 4시간 추세 그림자 — 기록이 있을 때만 보인다 (엔진 trader.env 에 t2_ema4h 를 넣어야 생긴다) */
function SwingBlock({ swing, markets }: { swing: TraderSwing; markets: string[] }) {
  const latest = new Map<string, TraderSwing["rows"][number]>();
  for (const r of swing.rows) if (!latest.has(r.symbol) || latest.get(r.symbol)!.id < r.id) latest.set(r.symbol, r);
  const syms = [...new Set([...markets, ...latest.keys()])].filter((s) => latest.has(s)).sort();
  return (
    <div className="mt-4" role="group" aria-label="T2 4시간 추세 (그림자)">
      <div className="mb-1.5 flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-[12px] font-medium text-fg">
          T2 4시간 추세 <Badge tone="neutral">그림자 — 주문 없음</Badge>
        </p>
        <span className="text-[11px] text-fg-subtle tabular-nums">다음 판단 {formatKst(swing.nextDecisionAt)} (4시간마다)</span>
      </div>
      <DataTable head={["마켓", "T2 목표", "EMA20", "EMA60", "판단한 4시간봉", "판단 시각"]}>
        {syms.map((sym) => {
          const r = latest.get(sym)!;
          return (
            <tr key={sym} className="border-b border-line/60">
              <td className={td}>
                <SymbolText symbol={sym} />
              </td>
              <td className={td} title={r.reason}>
                <Badge tone={targetTone(r.targetWeight)}>{targetText(r.targetWeight)}</Badge>
              </td>
              <td className={num}>{r.ema20 != null ? formatDec(r.ema20, 0) : "—"}</td>
              <td className={num}>{r.ema60 != null ? formatDec(r.ema60, 0) : "—"}</td>
              <td className={cn(td, "tabular-nums")}>{r.barTs ? `${formatKst(r.barTs)} ~ 4시간` : "—"}</td>
              <td className={cn(td, "tabular-nums")}>
                {formatKst(r.ts)}
                {r.delayMinutes != null && r.delayMinutes >= 10 && (
                  <span className="ml-1">
                    <Badge tone="warning">{r.delayMinutes}분 늦음</Badge>
                  </span>
                )}
              </td>
            </tr>
          );
        })}
      </DataTable>
    </div>
  );
}

export function WeeklySection({
  data,
  error,
  symbols,
  className,
}: {
  data: TraderWeekly | null;
  error: string | null;
  symbols: string[];
  className?: string;
}) {
  const groups = groupRows(data?.rows ?? []);
  const markets = [...new Set([...symbols, ...(data?.rows ?? []).map((r) => r.symbol)])].sort();
  const latest = (id: string, sym: string) => groups.get(`${id}|${sym}`)?.[0] ?? null;

  return (
    <Section
      title="주간 판단 (목표 비중)"
      className={className}
      aside={
        <span className="text-[11px] text-fg-subtle tabular-nums">
          다음 판단 {data ? formatKst(data.nextDecisionAt) : "—"} (월 09:00 KST)
        </span>
      }
    >
      <p role="note" className="mb-3 rounded-control border border-warning/40 bg-warning-soft px-3 py-2 text-[11px] text-warning-soft-fg">
        <b className="font-medium">손절 없음</b> — C2 는 주 1회(월요일 09:00 KST) 목표 비중만 맞추고 손절·목표가가 없습니다. 검증 기간 최대 낙폭은 BTC −51%, ETH −60%
        였고 그 정도 하락을 감수하는 전략입니다. 종목 칸 = 총자산 ÷ 종목 수, 지금 비중과 10%p 이상 차이 날 때만 사고팝니다.
      </p>
      {error && <Alert className="mb-2">{error}</Alert>}

      <DataTable
        head={["마켓", "C2 목표", "28일 수익률", "판단 때 비중", "판단", "위험 관리", "판단 시각", ...SHADOW_IDS.map((id) => `${strategyLabel(id)} (그림자)`)]}
        empty={!!data && markets.length === 0}
      >
        {markets.map((sym) => {
          const r = latest(ORDER_ID, sym);
          const risk = r?.riskResult ? (RISK_RESULT[r.riskResult] ?? { label: r.riskResult, tone: "neutral" as const }) : null;
          const reject = splitRiskReason(r?.riskReason);
          return (
            <tr key={sym} className="border-b border-line/60">
              <td className={td}>
                <SymbolText symbol={sym} />
              </td>
              <td className={td}>
                {r ? <Badge tone={targetTone(r.targetWeight)}>{targetText(r.targetWeight)}</Badge> : <span className="text-fg-subtle">아직 없음</span>}
              </td>
              <td className={num}>{r?.return28d != null ? <Signed value={r.return28d} digits={2} pct /> : "—"}</td>
              <td className={num}>{r?.currentWeight != null ? formatRatioPct(r.currentWeight, 1, false) : "—"}</td>
              <td className={td}>{r ? actionLabel(r.action) : "—"}</td>
              <td className={cn(td, "whitespace-normal")}>
                {risk ? <Badge tone={risk.tone}>{risk.label}</Badge> : r ? <span className="text-fg-subtle">주문 없음</span> : "—"}
                {reject.label && <span className="ml-1 text-[11px] text-fg-muted">{reject.label}</span>}
              </td>
              <td className={cn(td, "tabular-nums")}>
                {r ? formatKst(r.ts) : "—"}
                {r?.late && (
                  <span className="ml-1" title={`월요일 09:00 에서 ${r.delayMinutes ?? "?"}분 늦게 판단 (엔진이 꺼져 있었음)`}>
                    <Badge tone="warning">늦은 판단</Badge>
                  </span>
                )}
              </td>
              {SHADOW_IDS.map((id) => {
                const s = latest(id, sym);
                return (
                  <td key={id} className={td} title={s?.reason}>
                    {s ? targetText(s.targetWeight) : "—"}
                  </td>
                );
              })}
            </tr>
          );
        })}
      </DataTable>

      {markets.some((sym) => (groups.get(`${ORDER_ID}|${sym}`)?.length ?? 0) > 1) && (
        <div className="mt-3 space-y-1.5" aria-label="C2 지난 주 목표">
          <p className="text-[11px] font-medium text-fg-muted">C2 지난 주 목표 (최근부터)</p>
          {markets.map((sym) => {
            const weeks = perWeek(groups.get(`${ORDER_ID}|${sym}`) ?? []);
            if (weeks.length === 0) return null;
            return (
              <div key={sym} className="flex flex-wrap items-center gap-1.5 text-[11px]">
                <span className="w-20 shrink-0 text-fg-muted">
                  <SymbolText symbol={sym} />
                </span>
                {weeks.map((w) => (
                  <span key={w.id} title={w.reason}>
                    <Badge tone={targetTone(w.targetWeight)}>
                      {w.week?.slice(5) ?? "—"} {targetText(w.targetWeight).split(" ")[0]}
                    </Badge>
                  </span>
                ))}
              </div>
            );
          })}
        </div>
      )}

      {data?.swing && data.swing.rows.length > 0 && <SwingBlock swing={data.swing} markets={markets} />}
    </Section>
  );
}
