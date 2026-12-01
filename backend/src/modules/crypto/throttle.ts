/**
 * 업비트 공개 시세 호출 간격 — 모든 crypto 조회가 함께 쓴다.
 * 업비트 시세 조회 한도(초당 10회 안팎, 이 서버의 공인 IP 기준)를 넘지 않게 호출 사이를 띄운다 (테스트는 0).
 */
export const upbitThrottle = { intervalMs: 120 };

let nextSlot = 0;

export function resetUpbitThrottle(): void {
  nextSlot = 0;
}

export async function throttled<T>(call: () => Promise<T>): Promise<T> {
  const now = Date.now();
  const wait = Math.max(0, nextSlot - now);
  nextSlot = Math.max(now, nextSlot) + upbitThrottle.intervalMs;
  if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
  return call();
}
