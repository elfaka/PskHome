/**
 * 만료 시간이 있는 메모리 캐시 + 같은 키 동시 요청 합치기(single-flight).
 *
 * 외부 API(토스·DART)에 rate limit 이 있어서, 여러 사용자가 같은 종목을 동시에 열어도
 * 실제 호출은 한 번만 나가게 하려는 용도다. 실패한 결과는 캐시하지 않는다.
 *
 * [만료 항목 정리]
 * 키에 날짜·커서(before)가 들어가는 캐시는 같은 키를 다시 부르지 않아, 만료 항목을 지우지 않으면 메모리가 계속 는다.
 * - 조회할 때 만료된 항목은 지운다
 * - 저장할 때 오래된 항목부터 만료된 것을 지운다. 저장할 때마다 지우고 다시 넣어 Map 순서 = 저장 순서(오래된 것부터)로
 *   두므로, 앞에서부터 보다가 아직 유효한 항목을 만나면 멈춘다 → 항목마다 한 번만 지워져 저장 1회당 O(1) (분할 상환)
 * 타이머는 쓰지 않는다 (프로세스 종료를 막지 않고, 테스트에서 시간을 다루기 쉽다).
 */
export class TtlCache<T> {
  private readonly entries = new Map<string, { value: T; at: number }>();
  private readonly inflight = new Map<string, Promise<T>>();

  /** `now` 는 테스트에서 시각을 바꿔 끼우는 용도다 */
  constructor(
    private readonly ttlMs: number,
    private readonly now: () => number = () => Date.now()
  ) {}

  async get(key: string, load: () => Promise<T>): Promise<T> {
    const hit = this.entries.get(key);
    if (hit) {
      if (this.fresh(hit.at)) return hit.value;
      this.entries.delete(key);
    }

    let pending = this.inflight.get(key);
    if (!pending) {
      pending = load()
        .then((value) => {
          this.set(key, value);
          return value;
        })
        .finally(() => this.inflight.delete(key));
      this.inflight.set(key, pending);
    }

    return pending;
  }

  /** 저장된 항목 수 (만료됐지만 아직 정리되지 않은 항목 포함) */
  get size(): number {
    return this.entries.size;
  }

  clear(): void {
    this.entries.clear();
    this.inflight.clear();
  }

  private fresh(at: number): boolean {
    return this.now() - at < this.ttlMs;
  }

  private set(key: string, value: T): void {
    this.sweep();
    // 지우고 다시 넣어 맨 뒤(가장 최근)로 보낸다
    this.entries.delete(key);
    this.entries.set(key, { value, at: this.now() });
  }

  /** 앞(오래된 것)부터 만료 항목을 지우고, 유효한 항목을 만나면 멈춘다 */
  private sweep(): void {
    for (const [key, entry] of this.entries) {
      if (this.fresh(entry.at)) return;
      this.entries.delete(key);
    }
  }
}
