import { describe, expect, it, vi } from "vitest";

import { TtlCache } from "./ttlCache.js";

/** 시각을 직접 움직이는 TtlCache (타이머를 쓰지 않는다) */
function cacheAt(ttlMs: number) {
  const clock = { t: 1_000_000 };
  const cache = new TtlCache<string>(ttlMs, () => clock.t);
  return { cache, clock };
}

describe("TtlCache", () => {
  it("returns the cached value within the TTL and reloads after it expires", async () => {
    const { cache, clock } = cacheAt(1_000);
    const load = vi.fn(async () => `v${load.mock.calls.length}`);

    expect(await cache.get("a", load)).toBe("v1");
    clock.t += 999;
    expect(await cache.get("a", load)).toBe("v1");
    clock.t += 1;
    expect(await cache.get("a", load)).toBe("v2");
    expect(load).toHaveBeenCalledTimes(2);
  });

  it("joins concurrent loads of the same key into one call (single-flight)", async () => {
    const { cache } = cacheAt(1_000);
    let resolve!: (v: string) => void;
    const load = vi.fn(() => new Promise<string>((r) => (resolve = r)));

    const a = cache.get("k", load);
    const b = cache.get("k", load);
    resolve("x");
    expect(await Promise.all([a, b])).toEqual(["x", "x"]);
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("does not cache failures", async () => {
    const { cache } = cacheAt(1_000);
    await expect(cache.get("k", async () => Promise.reject(new Error("boom")))).rejects.toThrow("boom");
    expect(cache.size).toBe(0);
    expect(await cache.get("k", async () => "ok")).toBe("ok");
  });

  it("deletes an expired entry when it is looked up", async () => {
    const { cache, clock } = cacheAt(1_000);
    await cache.get("a", async () => "a");
    clock.t += 1_000;
    let resolve!: (v: string) => void;
    const pending = cache.get("a", () => new Promise<string>((r) => (resolve = r)));
    // 다시 받는 동안 만료된 값은 남아 있지 않다
    expect(cache.size).toBe(0);
    resolve("a2");
    expect(await pending).toBe("a2");
    expect(cache.size).toBe(1);
  });

  it("sweeps expired entries of keys that are never asked again when storing", async () => {
    const { cache, clock } = cacheAt(1_000);
    // 날짜·커서처럼 한 번 쓰고 다시 부르지 않는 키
    for (let i = 0; i < 50; i++) {
      await cache.get(`old-${i}`, async () => "x");
      clock.t += 10;
    }
    expect(cache.size).toBe(50);

    clock.t += 1_000; // 전부 만료
    await cache.get("new", async () => "y");
    expect(cache.size).toBe(1);
  });

  it("keeps entries that are still fresh while sweeping, oldest first", async () => {
    const { cache, clock } = cacheAt(1_000);
    await cache.get("a", async () => "a"); // t0
    clock.t += 600;
    await cache.get("b", async () => "b"); // t0+600
    clock.t += 500; // a 만료, b 는 유효
    await cache.get("c", async () => "c");
    expect(cache.size).toBe(2);

    const reload = vi.fn(async () => "b2");
    expect(await cache.get("b", reload)).toBe("b");
    expect(reload).not.toHaveBeenCalled();
  });

  it("moves a reloaded key to the newest position so the sweep order stays by age", async () => {
    const { cache, clock } = cacheAt(1_000);
    await cache.get("a", async () => "a1"); // t0
    clock.t += 100;
    await cache.get("b", async () => "b"); // t0+100
    clock.t += 950; // a 만료(1050), b 유효(950)
    await cache.get("a", async () => "a2"); // a 를 다시 받아 맨 뒤로
    clock.t += 100; // b 만료(1050), a 유효(100)
    await cache.get("c", async () => "c");
    // b 는 지워지고 a(새 값)·c 만 남는다
    expect(cache.size).toBe(2);
    expect(await cache.get("a", async () => "never")).toBe("a2");
  });

  it("uses Date.now by default (fake timers)", async () => {
    vi.useFakeTimers();
    try {
      const cache = new TtlCache<number>(1_000);
      let n = 0;
      const load = async () => ++n;
      expect(await cache.get("k", load)).toBe(1);
      vi.advanceTimersByTime(1_000);
      expect(await cache.get("k", load)).toBe(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("clear() drops everything", async () => {
    const { cache } = cacheAt(1_000);
    await cache.get("a", async () => "a");
    cache.clear();
    expect(cache.size).toBe(0);
  });
});
