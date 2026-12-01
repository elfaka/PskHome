/**
 * 운영 설정(DB 에 저장, 화면에서 바꿈) — 이름·단위·설명(올리면/내리면).
 * 키는 백엔드 traderControl.service.ts 의 TUNABLE_RULES, 엔진 control.py 의 TUNABLE 과 같아야 한다.
 * 모두 엔진 재시작 없이 약 5초 안에 다음 판단부터 적용된다.
 */

import { formatDec, formatRatioPct } from "./decimal";

export type SettingUnit = "rate" | "krw" | "bps" | "ratio" | "mult" | "enum" | "time" | "count" | "symbols";

export interface SettingMeta {
  key: string;
  label: string;
  unit: SettingUnit;
  meaning: string;
  up: string;
  down: string;
  options?: { value: string; label: string }[];
  /** 비울 수 있는 설정 — 비우면 이 뜻 (예: "제한 없음") */
  emptyLabel?: string;
  placeholder?: string;
}

export interface SettingGroup {
  title: string;
  hint?: string;
  items: SettingMeta[];
}

export const SETTING_GROUPS: SettingGroup[] = [
  {
    title: "수수료·세금",
    hint: "비율로 입력합니다 (0.05% → 0.0005, 업비트 원화 마켓 기본). 실계좌 전에는 실제 요율로 맞춥니다.",
    items: [
      {
        key: "commission_rate_buy",
        label: "매수 수수료율",
        unit: "rate",
        meaning: "매수할 때 붙는 수수료",
        up: "비용 증가 → 손익 악화, 비용 차감 손익비가 낮아져 매수가 더 자주 막힘",
        down: "비용이 작게 잡혀 가상매매 성과가 실제보다 좋게 보임",
      },
      {
        key: "commission_rate_sell",
        label: "매도 수수료율",
        unit: "rate",
        meaning: "매도할 때 붙는 수수료",
        up: "비용 증가 → 손익 악화, 매수가 더 자주 막힘",
        down: "성과가 실제보다 좋게 보임",
      },
      {
        key: "sell_tax_rate",
        label: "매도 세율",
        unit: "rate",
        meaning: "매도할 때만 붙는 세금 (코인 매매는 0)",
        up: "짧게 자주 사고파는 매매에 특히 불리",
        down: "성과가 과대평가됨",
      },
      {
        key: "fee_rounding",
        label: "원 단위 처리",
        unit: "enum",
        meaning: "수수료·세금의 원 미만 처리",
        up: "반올림: 비용이 아주 약간 크게 잡힘",
        down: "절사: 비용이 아주 약간 작게 잡힘 (1건당 1원 미만 차이)",
        options: [
          { value: "down", label: "절사 (down)" },
          { value: "half_up", label: "반올림 (half_up)" },
        ],
      },
    ],
  },
  {
    title: "가상 체결 모델",
    items: [
      {
        key: "slippage_bps",
        label: "슬리피지",
        unit: "bps",
        meaning: "시장가 체결이 현재가보다 불리하게 체결되는 폭 (1bp = 0.01%)",
        up: "성과가 보수적으로 나오고 손익비가 낮아져 매수가 줄어듦",
        down: "실제보다 유리하게 체결된 것으로 보여 성과가 부풀려짐",
      },
      {
        key: "participation_rate",
        label: "체결 비율",
        unit: "ratio",
        meaning: "체결 1건의 거래량 중 내 주문이 가져가는 비율 (0 초과 1 이하)",
        up: "빨리 다 체결됨 (1 이면 시장 거래량을 전부 가져가는 비현실적 가정)",
        down: "부분 체결·미체결이 늘어남 (보수적)",
      },
    ],
  },
  {
    title: "위험 한도",
    hint:
      "1회 매수 금액 ≤ 1회 주문 한도 ≤ 종목 보유 한도 여야 합니다. 보유분을 줄이는 매도는 한도로 막지 않습니다. " +
      "주간 리밸런싱(C2) 매수 1건은 종목 칸(총자산 ÷ 종목 수)까지 커지므로 1회 주문 한도·종목 보유 한도를 칸 크기 이상으로 둡니다 (작으면 매수가 거부됨).",
    items: [
      {
        key: "strategy_order_value",
        label: "1회 매수 금액",
        unit: "krw",
        meaning: "1분봉 신호 전략의 매수 1회 금액. 수량 = 금액 ÷ 현재가 (소수 8자리 버림). 주간 리밸런싱(C2)은 이 값을 쓰지 않음",
        up: "손익 폭 증가. 1회 주문 한도보다 크면 매수가 전부 거부됨",
        down: "최소 주문 금액(5,000원)보다 작으면 사지 못함",
      },
      {
        key: "risk_max_order_value",
        label: "1회 주문 한도",
        unit: "krw",
        meaning: "주문 1건의 최대 금액 (전략 버그 방지)",
        up: "안전장치가 느슨해짐",
        down: "1회 매수 금액이나 주간 리밸런싱 칸 크기보다 작으면 매수가 거부됨",
      },
      {
        key: "risk_max_position_value",
        label: "종목 보유 한도",
        unit: "krw",
        meaning: "한 종목에 보유할 수 있는 최대 금액 (보유 + 미체결 매수 + 이번 주문)",
        up: "한 종목에 몰릴 위험 증가",
        down: "추가 매수가 막힘",
      },
      {
        key: "risk_max_open_positions",
        label: "동시 보유 종목 수",
        unit: "count",
        meaning: "동시에 들고 있을 수 있는(미체결 매수 포함) 종목 수. 이미 가진 종목을 더 사는 것은 세지 않음",
        up: "여러 종목에 나눠 들어가 현금이 빨리 소진됨",
        down: "좋은 신호가 와도 이미 다른 종목을 들고 있으면 사지 않음",
        emptyLabel: "제한 없음",
        placeholder: "비우면 제한 없음",
      },
      {
        key: "risk_daily_loss_limit",
        label: "하루 손실 한도",
        unit: "krw",
        meaning: "오늘 시작 평가금액 대비 이만큼 잃으면 그날 신규 매수 중단",
        up: "나쁜 날 손실이 커질 수 있음",
        down: "정상적인 등락에도 매매가 멈춤",
      },
    ],
  },
  {
    title: "주간 리밸런싱 비중 한도",
    hint:
      "주간 목표 비중 전략(C2)의 매수는 손익비 대신 이 한도로 검사합니다 (총자산 대비, 0 초과 1 이하). " +
      "종목마다 총자산 ÷ 종목 수 를 담으므로 종목별 한도는 그 이상(2종목이면 0.5 이상), 전체는 1 로 둡니다. 종목별 ≤ 전체.",
    items: [
      {
        key: "risk_max_symbol_weight",
        label: "종목별 최대 비중",
        unit: "ratio",
        meaning: "한 종목의 보유 + 미체결 매수 + 이번 주문이 총자산에서 차지할 수 있는 최대 비율",
        up: "한 종목에 더 많이 담길 수 있음",
        down: "종목 칸(총자산 ÷ 종목 수)보다 작으면 칸을 다 채우지 못하고 매수가 거부됨",
      },
      {
        key: "risk_max_total_weight",
        label: "전체 최대 비중",
        unit: "ratio",
        meaning: "모든 보유 + 미체결 매수 + 이번 주문이 총자산에서 차지할 수 있는 최대 비율",
        up: "1 이면 현금을 다 쓸 수 있음 (최대)",
        down: "1 보다 작으면 두 종목이 모두 보유 신호일 때 뒤 종목 매수가 거부될 수 있음",
      },
    ],
  },
  {
    title: "손절·목표가와 손익비 (1분봉 신호 전략)",
    hint:
      "1분봉 신호 전략 매수에만 적용합니다. 손절가 = 진입가 − ATR × 손절 배수, 목표가 = 진입가 + ATR × 목표 배수 (ATR = 1분봉 14개 평균 변동폭). " +
      "주간 리밸런싱(C2)은 손절·목표가가 없습니다.",
    items: [
      {
        key: "risk_atr_stop_mult",
        label: "손절 배수",
        unit: "mult",
        meaning: "손절가까지의 거리 (ATR 배수)",
        up: "손절이 멀어져 한 번 잃을 때 크게 잃고, 손익비가 낮아짐",
        down: "손절이 가까워져 작은 흔들림에도 청산됨",
      },
      {
        key: "risk_atr_take_mult",
        label: "목표 배수",
        unit: "mult",
        meaning: "목표가까지의 거리 (ATR 배수)",
        up: "손익비가 높아지지만 목표가에 덜 닿음",
        down: "자주 닿지만 한 번에 버는 폭이 작음",
      },
      {
        key: "risk_min_risk_reward",
        label: "최소 손익비",
        unit: "mult",
        meaning: "비용 차감 (기대 이익 ÷ 감수 손실) 이 이보다 작으면 매수하지 않음. 1분봉 기준 보통 0.8~1.1",
        up: "매수가 더 드물어지고 기대 이익이 큰 자리만 들어감",
        down: "매수가 늘지만 비용을 빼면 본전도 안 되는 자리에도 들어갈 수 있음",
      },
      {
        key: "risk_max_spread_bps",
        label: "최대 스프레드",
        unit: "bps",
        meaning: "매도·매수 호가 차이가 이보다 크면 매수하지 않음",
        up: "호가가 벌어진(유동성 낮은) 순간에도 매수함",
        down: "매수 기회가 줄어듦",
      },
    ],
  },
];

export const SETTING_KEYS = SETTING_GROUPS.flatMap((g) => g.items.map((i) => i.key));

export const UNIT_SUFFIX: Record<SettingUnit, string> = {
  rate: "",
  krw: "원",
  bps: "bp",
  ratio: "",
  mult: "배",
  enum: "",
  time: "",
  count: "개",
  symbols: "",
};

/** 입력값 형식만 확인한다 (범위·관계는 서버와 엔진이 다시 검증한다). */
export function looksLikeDecimal(v: string): boolean {
  return /^\d{1,14}(\.\d{1,8})?$/.test(v.trim());
}

/** "15:00" · "15:00:00" (KST) */
export function looksLikeTime(v: string): boolean {
  return /^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$/.test(v.trim());
}

export function looksLikeCount(v: string): boolean {
  return /^\d{1,3}$/.test(v.trim());
}

/** "005930, 000660" (쉼표 구분 종목 코드) */
export function looksLikeSymbols(v: string): boolean {
  const parts = v.split(",").map((x) => x.trim()).filter(Boolean);
  return parts.every((x) => /^[A-Za-z0-9]{1,16}$/.test(x));
}

const META_BY_KEY = new Map(SETTING_GROUPS.flatMap((g) => g.items.map((i) => [i.key, i] as const)));

export function settingMeta(key: string): SettingMeta | undefined {
  return META_BY_KEY.get(key);
}

/** 설정 값을 화면 표기로 ("0.00015" → "0.015%", "2000000" → "2,000,000원", 시각 "15:00", 빈 값 → "끔"·"제한 없음") */
export function formatSettingValue(meta: SettingMeta | undefined, v: string | null | undefined): string {
  if (!meta) return v ?? "—";
  if (meta.unit === "time") return v ? v.slice(0, 5) : "끔";
  if (v == null || v === "") return meta.emptyLabel ?? "—";
  if (meta.unit === "symbols") return v.split(",").join(", ");
  if (meta.unit === "count") return `${v}개`;
  if (meta.unit === "rate") return formatRatioPct(v, 3, false);
  if (meta.unit === "krw") return `${formatDec(v)}원`;
  if (meta.unit === "enum") return meta.options?.find((o) => o.value === v)?.label ?? v;
  return `${v}${UNIT_SUFFIX[meta.unit]}`;
}
