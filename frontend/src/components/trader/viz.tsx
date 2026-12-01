"use client";

import { useId, useState } from "react";

import { cn } from "@/lib/cn";

/**
 * /trader 공용 그래프 부품 — 도넛(원그래프), 쌓은·묶음 막대, 0 기준 위아래 막대, 링, 작은 추이선.
 *
 * - SVG 로 직접 그려 테마 토큰 색을 그대로 쓴다 (라이브러리 없음)
 * - 범주 색은 series-1~5 (라이트·다크 각각 색약 구분을 검증한 순서). 라이트에서 4·5·3번은 바탕 대비가 3:1 미만이라
 *   범례에 이름·값을 항상 같이 보인다. 상승 빨강 / 하락 파랑·상태색은 원래 뜻으로만 쓴다
 * - 표시 문자열(display)은 부르는 쪽이 Decimal 문자열로 만든다. number 는 각도·픽셀·비중 계산에만 쓴다
 * - 짚으면(마우스·←/→) 값 상자(`role="status"`)를 띄운다. 축은 하나만 쓴다
 */

export const SERIES = [
  { fill: "fill-series-1", stroke: "stroke-series-1", bg: "bg-series-1" },
  { fill: "fill-series-2", stroke: "stroke-series-2", bg: "bg-series-2" },
  { fill: "fill-series-3", stroke: "stroke-series-3", bg: "bg-series-3" },
  { fill: "fill-series-4", stroke: "stroke-series-4", bg: "bg-series-4" },
  { fill: "fill-series-5", stroke: "stroke-series-5", bg: "bg-series-5" },
] as const;

export type Tone = { fill: string; stroke: string; bg: string };

/** "기타" — 범주 색과 겹치지 않는 중립색 */
export const OTHER_TONE: Tone = { fill: "fill-fg-subtle", stroke: "stroke-fg-subtle", bg: "bg-fg-subtle" };

/** 픽셀·각도 계산용 (표시는 문자열 그대로) */
export const px = (v: string | null | undefined): number => (v == null || v === "" || Number.isNaN(Number(v)) ? 0 : Number(v));

/** 짚은 점 위에 띄우는 값 상자 — 오른쪽 절반에서는 왼쪽으로 펼친다 */
export function Tip({ leftPct, children, top = 4 }: { leftPct: number; children: React.ReactNode; top?: number }) {
  const right = leftPct > 55;
  return (
    <div
      role="status"
      className="pointer-events-none absolute z-10 min-w-32 rounded-control border border-line bg-surface px-2.5 py-1.5 text-[11px] text-fg shadow-raised"
      style={{ top, ...(right ? { right: `${100 - leftPct}%`, marginRight: 8 } : { left: `${leftPct}%`, marginLeft: 8 }) }}
    >
      {children}
    </div>
  );
}

export function TipRow({ label, children, swatch }: { label: string; children: React.ReactNode; swatch?: string }) {
  return (
    <div className="flex items-center justify-between gap-3 tabular-nums">
      <span className="flex items-center gap-1.5 text-fg-muted">
        {swatch && <span className={cn("inline-block h-2 w-2 rounded-sm", swatch)} aria-hidden />}
        {label}
      </span>
      <span>{children}</span>
    </div>
  );
}

/** 값 ≥ 0 인 조각들의 비중 (%, 표시용 근사) */
function shares(values: number[]): number[] {
  const total = values.reduce((a, v) => a + Math.max(0, v), 0);
  return values.map((v) => (total > 0 ? (Math.max(0, v) / total) * 100 : 0));
}

export function sharePct(p: number): string {
  if (p > 0 && p < 0.1) return "0.1% 미만";
  return `${p.toFixed(p >= 10 || p === 0 ? 0 : 1)}%`;
}

// ── 도넛 (원그래프) ──────────────────────────────────────────────────────────

export interface Slice {
  key: string;
  label: string;
  /** 각도 계산용 (0 이상) */
  value: number;
  /** 표시 문자열 (Decimal 그대로 포맷한 값) */
  display: string;
  tone: Tone;
}

/** 큰 순서로 max 개, 나머지는 "기타" 하나로 (표시 문자열은 부르는 쪽이 만든다) */
export function foldSlices<T extends { value: number }>(items: T[], max: number): { top: T[]; rest: T[] } {
  const sorted = [...items].sort((a, b) => b.value - a.value);
  if (sorted.length <= max) return { top: sorted, rest: [] };
  return { top: sorted.slice(0, max - 1), rest: sorted.slice(max - 1) };
}

function arcPath(cx: number, cy: number, r: number, a0: number, a1: number): string {
  // 12시 방향에서 시계 방향
  const p = (a: number) => [cx + r * Math.sin(a), cy - r * Math.cos(a)];
  const [x0, y0] = p(a0);
  const [x1, y1] = p(a1);
  const large = a1 - a0 > Math.PI ? 1 : 0;
  return `M${x0.toFixed(3)},${y0.toFixed(3)} A${r},${r} 0 ${large} 1 ${x1.toFixed(3)},${y1.toFixed(3)}`;
}

/**
 * 도넛 — 가운데 합계(짚으면 그 조각), 옆에 범례(이름·값·비중).
 * onSelect 를 주면 조각·범례를 눌러 고를 수 있다 (다시 누르면 해제).
 */
export function Donut({
  slices,
  title,
  center,
  centerHint,
  empty = "데이터가 없습니다.",
  selected,
  onSelect,
  className,
  layout = "side",
}: {
  slices: Slice[];
  /** 접근성 이름 */
  title: string;
  center: React.ReactNode;
  centerHint?: React.ReactNode;
  empty?: string;
  selected?: string | null;
  onSelect?: (key: string | null) => void;
  className?: string;
  /** side: 그래프 옆 범례 · below: 아래 범례 */
  layout?: "side" | "below";
}) {
  const [hover, setHover] = useState<number | null>(null);
  const live = useId();
  const visible = slices.filter((s) => s.value > 0);
  const pct = shares(visible.map((s) => s.value));
  if (visible.length === 0) return <p className="py-8 text-center text-xs text-fg-subtle">{empty}</p>;

  const R = 40;
  const SW = 13;
  const GAP = visible.length > 1 ? 0.035 : 0; // 조각 사이 틈 (라디안)
  const starts = pct.map((_, i) => pct.slice(0, i).reduce((x, y) => x + y, 0));
  const arcs = visible.map((s, i) => {
    const a0 = (starts[i] / 100) * 2 * Math.PI;
    const a1 = ((starts[i] + pct[i]) / 100) * 2 * Math.PI;
    // 아주 작은 조각도 보이게 최소 각을 준다
    const span = Math.max(a1 - a0 - GAP, 0.02);
    return { s, i, d: span >= 2 * Math.PI - 0.001 ? null : arcPath(50, 50, R, a0 + GAP / 2, a0 + GAP / 2 + span) };
  });
  const cur = hover != null ? visible[hover] : null;
  const pick = (key: string) => onSelect?.(selected === key ? null : key);

  const keys = {
    tabIndex: 0,
    onKeyDown: (e: React.KeyboardEvent) => {
      const n = visible.length;
      if (e.key === "ArrowRight" || e.key === "ArrowDown") setHover((v) => ((v ?? -1) + 1) % n);
      else if (e.key === "ArrowLeft" || e.key === "ArrowUp") setHover((v) => ((v ?? n) - 1 + n) % n);
      else if (e.key === "Escape") setHover(null);
      else if ((e.key === "Enter" || e.key === " ") && hover != null && onSelect) pick(visible[hover].key);
      else return;
      e.preventDefault();
    },
    onBlur: () => setHover(null),
  };

  return (
    <div className={cn("flex min-w-0 gap-4", layout === "side" ? "flex-col items-center sm:flex-row sm:items-center" : "flex-col items-center", className)}>
      <div
        {...keys}
        className="relative aspect-square w-36 shrink-0 rounded-full outline-none focus-visible:ring-2 focus-visible:ring-ring"
        role="img"
        aria-label={`${title}: ${visible.map((s, i) => `${s.label} ${s.display} (${sharePct(pct[i])})`).join(", ")}. 좌우 화살표로 조각을 볼 수 있습니다.`}
        aria-describedby={live}
      >
        <svg viewBox="0 0 100 100" className="h-full w-full" aria-hidden>
          <circle cx={50} cy={50} r={R} className="fill-none stroke-surface-2" strokeWidth={SW} />
          {arcs.map(({ s, i, d }) => {
            const dim = (hover != null && hover !== i) || (selected != null && selected !== s.key);
            const common = {
              className: cn("fill-none transition-opacity", s.tone.stroke, onSelect && "cursor-pointer", dim && "opacity-35"),
              strokeWidth: hover === i ? SW + 3 : SW,
              onPointerEnter: () => setHover(i),
              onPointerLeave: () => setHover(null),
              onClick: onSelect ? () => pick(s.key) : undefined,
            };
            return d == null ? <circle key={s.key} cx={50} cy={50} r={R} {...common} /> : <path key={s.key} d={d} {...common} />;
          })}
        </svg>
        <div id={live} role="status" className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center px-5 text-center">
          {cur ? (
            <>
              <span className="max-w-full truncate text-[10px] text-fg-muted">{cur.label}</span>
              <span className="text-sm font-semibold tabular-nums text-fg">{cur.display}</span>
              <span className="text-[10px] tabular-nums text-fg-subtle">{sharePct(pct[hover!])}</span>
            </>
          ) : (
            <>
              <span className="text-base font-semibold leading-tight tracking-tight tabular-nums text-fg">{center}</span>
              {centerHint && <span className="mt-0.5 text-[10px] text-fg-subtle">{centerHint}</span>}
            </>
          )}
        </div>
      </div>
      <ul className={cn("w-full min-w-0 space-y-1 text-xs", layout === "side" && "sm:flex-1")} aria-label={`${title} 범례`}>
        {visible.map((s, i) => {
          const body = (
            <>
              <span className={cn("h-2.5 w-2.5 shrink-0 rounded-sm", s.tone.bg)} aria-hidden />
              <span className="min-w-0 flex-1 break-keep text-left leading-snug text-fg-muted" title={s.label}>
                {s.label}
              </span>
              <span className="shrink-0 tabular-nums text-fg">{s.display}</span>
              <span className="w-12 shrink-0 text-right tabular-nums text-fg-subtle">{sharePct(pct[i])}</span>
            </>
          );
          const row = cn(
            "flex w-full items-center gap-2 rounded-control px-1.5 py-1",
            (hover === i || selected === s.key) && "bg-surface-2"
          );
          return (
            <li key={s.key} onPointerEnter={() => setHover(i)} onPointerLeave={() => setHover(null)}>
              {onSelect ? (
                <button type="button" className={cn(row, "hover:bg-surface-hover")} aria-pressed={selected === s.key} onClick={() => pick(s.key)}>
                  {body}
                </button>
              ) : (
                <div className={row}>{body}</div>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

// ── 링 (비율 하나 — 승률 등) ──────────────────────────────────────────────────

export function Ring({
  ratio,
  label,
  display,
  tone = "stroke-accent",
  size = "h-14 w-14",
}: {
  /** 0~1 (그리기용) */
  ratio: number | null;
  label: string;
  display: string;
  tone?: string;
  size?: string;
}) {
  const R = 40;
  const C = 2 * Math.PI * R;
  const r = ratio == null ? 0 : Math.max(0, Math.min(1, ratio));
  return (
    <figure className="flex flex-col items-center gap-1">
      <div className={cn("relative", size)} role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={ratio == null ? undefined : Math.round(r * 100)}>
        <svg viewBox="0 0 100 100" className="h-full w-full -rotate-90" aria-hidden>
          <circle cx={50} cy={50} r={R} className="fill-none stroke-surface-2" strokeWidth={12} />
          {ratio != null && r > 0 && (
            <circle cx={50} cy={50} r={R} className={cn("fill-none", tone)} strokeWidth={12} strokeLinecap="round" strokeDasharray={`${C * r} ${C}`} />
          )}
        </svg>
        <span className="absolute inset-0 flex items-center justify-center text-[11px] font-semibold tabular-nums text-fg">{display}</span>
      </div>
      <figcaption className="text-[10px] text-fg-muted">{label}</figcaption>
    </figure>
  );
}

// ── 막대 공용: 짚은 칸 ─────────────────────────────────────────────────────────

function useBandHover(n: number) {
  const [i, setI] = useState<number | null>(null);
  const clamp = (v: number) => Math.max(0, Math.min(n - 1, v));
  const bind = {
    tabIndex: 0,
    onPointerMove: (e: React.PointerEvent<HTMLElement>) => {
      const r = e.currentTarget.getBoundingClientRect();
      if (r.width > 0 && n > 0) setI(clamp(Math.floor(((e.clientX - r.left) / r.width) * n)));
    },
    onPointerLeave: () => setI(null),
    onBlur: () => setI(null),
    onKeyDown: (e: React.KeyboardEvent<HTMLElement>) => {
      if (e.key === "ArrowLeft") setI((v) => clamp((v ?? n) - 1));
      else if (e.key === "ArrowRight") setI((v) => clamp((v ?? -1) + 1));
      else if (e.key === "Escape") setI(null);
      else return;
      e.preventDefault();
    },
  };
  return [n > 0 && i != null ? clamp(i) : null, bind] as const;
}

/** 0 부터 max 까지 보기 좋은 눈금 (1·2·5 단위) */
function niceMax(v: number): number {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 2, 2.5, 5, 10]) if (v <= m * p) return m * p;
  return 10 * p;
}

// ── 쌓은·묶음 막대 (건수) ───────────────────────────────────────────────────────

export interface BarSeries {
  key: string;
  label: string;
  tone: Tone;
}

/**
 * 범주(x) × 계열 건수. stacked 면 쌓고, 아니면 나란히 둔다. 값은 0 이상.
 * 짚으면 그 칸의 계열별 값을 보여준다.
 */
export function CountBars({
  categories,
  series,
  values,
  title,
  stacked = true,
  height = "h-40",
  unit = "건",
  xLabelEvery = 1,
  empty = "데이터가 없습니다.",
}: {
  categories: { key: string; label: string; hint?: string }[];
  series: BarSeries[];
  /** values[계열][범주] */
  values: number[][];
  title: string;
  stacked?: boolean;
  height?: string;
  unit?: string;
  /** x 이름을 몇 칸마다 쓸지 */
  xLabelEvery?: number;
  empty?: string;
}) {
  const n = categories.length;
  const [hi, bind] = useBandHover(n);
  const totals = categories.map((_, c) => series.reduce((a, _s, k) => a + (values[k]?.[c] ?? 0), 0));
  const peak = stacked ? Math.max(0, ...totals) : Math.max(0, ...values.flat());
  if (n === 0 || peak === 0) return <p className="py-8 text-center text-xs text-fg-subtle">{empty}</p>;
  const top = niceMax(peak);
  const W = 100 * n;
  const H = 100;
  const band = 100;
  const pad = n > 16 ? 14 : 22;
  const inner = band - 2 * pad;
  const y = (v: number) => H - (v / top) * H;
  const GAP = 1.2; // 쌓은 조각 사이 틈 (바탕색)

  return (
    <div className="min-w-0">
      <div className="flex gap-2">
        <div className={cn("flex shrink-0 flex-col justify-between text-right text-[10px] tabular-nums text-fg-subtle", height)} aria-hidden>
          <span>{top.toLocaleString("ko-KR")}</span>
          <span>{(top / 2).toLocaleString("ko-KR")}</span>
          <span>0</span>
        </div>
        <div
          {...bind}
          className={cn("relative min-w-0 flex-1 cursor-crosshair rounded-control outline-none focus-visible:ring-2 focus-visible:ring-ring", height)}
          role="img"
          aria-label={`${title}: ${categories
            .map((c, i) => `${c.label} ${totals[i]}${unit}`)
            .join(", ")}. 좌우 화살표로 값을 볼 수 있습니다.`}
        >
          <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="absolute inset-0 h-full w-full overflow-visible" aria-hidden>
            {[0, 0.5, 1].map((g) => (
              <line key={g} x1={0} x2={W} y1={y(top * g)} y2={y(top * g)} className={g === 0 ? "stroke-line-strong" : "stroke-line"} strokeWidth={1} vectorEffect="non-scaling-stroke" />
            ))}
            {hi != null && <rect x={hi * band} y={0} width={band} height={H} className="fill-surface-2" />}
            {categories.map((c, ci) => {
              const x0 = ci * band + pad;
              if (stacked) {
                let base = 0;
                return series.map((s, k) => {
                  const v = values[k]?.[ci] ?? 0;
                  if (v <= 0) return null;
                  const y1 = y(base + v);
                  const y0 = y(base);
                  base += v;
                  const h = Math.max(0, y0 - y1 - (base < totals[ci] ? GAP : 0));
                  return <rect key={`${c.key}-${s.key}`} x={x0} y={y1} width={inner} height={h} className={s.tone.fill} />;
                });
              }
              const w = inner / series.length;
              return series.map((s, k) => {
                const v = values[k]?.[ci] ?? 0;
                if (v <= 0) return null;
                return <rect key={`${c.key}-${s.key}`} x={x0 + k * w + 0.5} y={y(v)} width={Math.max(0, w - 1)} height={H - y(v)} className={s.tone.fill} />;
              });
            })}
          </svg>
          {hi != null && (
            <Tip leftPct={((hi + 0.5) / n) * 100}>
              <p className="mb-1 font-medium">
                {categories[hi].label}
                {categories[hi].hint ? <span className="ml-1 font-normal text-fg-subtle">{categories[hi].hint}</span> : null}
              </p>
              {series.map((s, k) => (
                <TipRow key={s.key} label={s.label} swatch={s.tone.bg}>
                  {(values[k]?.[hi] ?? 0).toLocaleString("ko-KR")}
                  {unit}
                </TipRow>
              ))}
              {stacked && series.length > 1 && (
                <TipRow label="합계">
                  {totals[hi].toLocaleString("ko-KR")}
                  {unit}
                </TipRow>
              )}
            </Tip>
          )}
        </div>
      </div>
      <div className="mt-1 flex pl-7 text-[10px] text-fg-subtle tabular-nums" aria-hidden>
        {categories.map((c, i) => (
          <span key={c.key} className="min-w-0 flex-1 truncate text-center">
            {i % xLabelEvery === 0 ? c.label : ""}
          </span>
        ))}
      </div>
    </div>
  );
}

export function Legend({ series, className }: { series: { key: string; label: string; tone: Tone; value?: React.ReactNode }[]; className?: string }) {
  return (
    <ul className={cn("flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-fg-muted", className)} aria-label="범례">
      {series.map((s) => (
        <li key={s.key} className="flex items-center gap-1.5 tabular-nums">
          <span className={cn("inline-block h-2.5 w-2.5 rounded-sm", s.tone.bg)} aria-hidden />
          {s.label}
          {s.value != null && <span className="text-fg">{s.value}</span>}
        </li>
      ))}
    </ul>
  );
}

// ── 0 기준 위아래 막대 (수익률) ─────────────────────────────────────────────────

/**
 * 범주별 값 하나 (음수 가능). 상승 빨강 / 하락 파랑 (국내 관례), 값은 막대 끝에 직접 쓴다.
 */
export function SignedBars({
  items,
  title,
  height = "h-32",
}: {
  items: { key: string; label: string; value: number | null; display: string; detail?: React.ReactNode }[];
  title: string;
  height?: string;
}) {
  const n = items.length;
  const [hi, bind] = useBandHover(n);
  const vals = items.map((it) => it.value ?? 0);
  const peak = Math.max(1e-9, ...vals.map((v) => Math.abs(v)));
  const hasNeg = vals.some((v) => v < 0);
  const hasPos = vals.some((v) => v > 0);
  // 한쪽만 있으면 그쪽에 공간을 몰아준다
  const zero = hasNeg && hasPos ? 50 : hasNeg ? 12 : 88;
  const span = hasNeg && hasPos ? 34 : 70;
  const W = 100 * n;
  const H = 100;
  const pad = 26;
  return (
    <div
      {...bind}
      className={cn("relative min-w-0 cursor-crosshair rounded-control outline-none focus-visible:ring-2 focus-visible:ring-ring", height)}
      role="img"
      aria-label={`${title}: ${items.map((it) => `${it.label} ${it.display}`).join(", ")}. 좌우 화살표로 값을 볼 수 있습니다.`}
    >
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="absolute inset-0 h-full w-full" aria-hidden>
        {hi != null && <rect x={hi * 100} y={0} width={100} height={H} className="fill-surface-2" />}
        <line x1={0} x2={W} y1={zero} y2={zero} className="stroke-line-strong" strokeWidth={1} vectorEffect="non-scaling-stroke" />
        {items.map((it, i) => {
          if (it.value == null || it.value === 0) return null;
          const h = (Math.abs(it.value) / peak) * span;
          const up = it.value > 0;
          return (
            <rect key={it.key} x={i * 100 + pad} y={up ? zero - h : zero} width={100 - 2 * pad} height={h} rx={0} className={up ? "fill-danger" : "fill-info"} />
          );
        })}
      </svg>
      {/* 값·이름은 HTML 로 (SVG 가 늘어나므로) */}
      {items.map((it, i) => {
        const v = it.value ?? 0;
        const h = it.value == null ? 0 : (Math.abs(v) / peak) * span;
        const labelTop = v > 0 ? zero - h - 2 : zero + h + 2;
        return (
          <span
            key={it.key}
            className={cn(
              "pointer-events-none absolute -translate-x-1/2 text-[10px] font-medium tabular-nums",
              it.value == null ? "text-fg-subtle" : v > 0 ? "text-danger" : v < 0 ? "text-info" : "text-fg-muted",
              v > 0 ? "-translate-y-full" : ""
            )}
            style={{ left: `${((i + 0.5) / n) * 100}%`, top: `${labelTop}%` }}
          >
            {it.display}
          </span>
        );
      })}
      <div className="absolute inset-x-0 -bottom-4 flex text-[10px] text-fg-subtle" aria-hidden>
        {items.map((it) => (
          <span key={it.key} className="min-w-0 flex-1 truncate text-center">
            {it.label}
          </span>
        ))}
      </div>
      {hi != null && items[hi].detail && (
        <Tip leftPct={((hi + 0.5) / n) * 100}>
          <p className="mb-1 font-medium">{items[hi].label}</p>
          {items[hi].detail}
        </Tip>
      )}
    </div>
  );
}

// ── 작은 추이선 (숫자 카드 안) ───────────────────────────────────────────────

export function Sparkline({ values, label, className }: { values: number[]; label: string; className?: string }) {
  const n = values.length;
  if (n < 2) return null;
  const W = 100;
  const H = 28;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || Math.max(1, Math.abs(max) * 0.001);
  const pts = values.map((v, i) => [(i / (n - 1)) * W, H - 2 - ((v - min) / span) * (H - 4)] as const);
  const line = pts.map(([x, yv], i) => `${i ? "L" : "M"}${x.toFixed(2)},${yv.toFixed(2)}`).join(" ");
  const area = `${line} L${W},${H} L0,${H} Z`;
  const [lx, ly] = pts[n - 1];
  return (
    <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className={cn("h-7 w-full", className)} role="img" aria-label={label}>
      <path d={area} className="fill-accent-soft" />
      <path d={line} className="fill-none stroke-accent" strokeWidth={1.5} vectorEffect="non-scaling-stroke" />
      <circle cx={lx} cy={ly} r={1.8} className="fill-accent" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}
