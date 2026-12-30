import { z } from "zod";

import { HttpError } from "../../lib/httpError.js";
import type { PsPostRequest } from "./psPost.types.js";

/** 게시글 입력 규칙. 255자는 DB 컬럼(VARCHAR(255)) 길이다. */
export const MAX_TEXT = 255;
export const MAX_LINK = 2_048;
export const MAX_CONTENT = 200_000;

const text = (label: string, max = MAX_TEXT) =>
  z
    .string({ error: `${label}: 문자열이어야 합니다.` })
    .max(max, { error: `${label}: ${max.toLocaleString("en-US")}자 이하여야 합니다.` });

const required = (label: string) =>
  text(label).refine((v) => v.trim() !== "", { error: `${label}: 필수입니다.` });

/** 링크는 화면에서 그대로 href 가 되므로 javascript: 같은 주소를 막는다 */
function isHttpUrl(value: string): boolean {
  if (!/^https?:\/\//i.test(value)) return false;
  return URL.canParse(value);
}

const postSchema = z.object({
  title: required("제목"),
  site: required("사이트"),
  problemNumber: required("문제 번호"),
  link: text("문제 링크", MAX_LINK)
    .refine((v) => v === "" || isHttpUrl(v), {
      error: "문제 링크: http:// 또는 https:// 주소여야 합니다.",
    })
    .nullish(),
  level: text("난이도").nullish(),
  language: text("언어").nullish(),
  solution: text("한 줄 요약").nullish(),
  contentMd: text("본문", MAX_CONTENT).nullish(),
  isSolved: z.boolean({ error: "isSolved: true 또는 false 여야 합니다." }).nullish(),
});

/** 본문을 검증한다. 정의하지 않은 필드는 버린다. */
export function parsePost(body: unknown): PsPostRequest {
  const parsed = postSchema.safeParse(body ?? {});

  if (!parsed.success) {
    throw HttpError.badRequest(
      parsed.error.issues[0]?.message ?? "잘못된 요청입니다.",
      "INVALID_POST"
    );
  }

  return parsed.data;
}
