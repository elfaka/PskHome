import { describe, expect, it } from "vitest";

import { safeHttpUrl } from "./safeHttpUrl";

describe("safeHttpUrl", () => {
  it("http(s) 주소만 통과시킨다", () => {
    expect(safeHttpUrl("https://boj.kr/1001")).toBe("https://boj.kr/1001");
    expect(safeHttpUrl(" http://a.kr ")).toBe("http://a.kr");
  });

  it.each([null, undefined, "", "javascript:alert(1)", " JavaScript:alert(1)", "data:text/html,x", "boj.kr", "https://"])(
    "%s 는 null",
    (value) => {
      expect(safeHttpUrl(value)).toBeNull();
    }
  );
});
