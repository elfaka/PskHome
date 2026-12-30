import { Router } from "express";

import { HttpError } from "../../lib/httpError.js";
import { requirePostEditor } from "../../middleware/requirePostEditor.js";
import { parsePost } from "./psPost.schema.js";
import * as psPostService from "./psPost.service.js";

/**
 * PS 문제풀이 게시글 — 기존 `pspost/controller/PsPostController.java`
 *
 * 조회는 공개, 쓰기(등록·수정·삭제)는 PSPOST_ADMIN_EMAILS 계정만 (`requirePostEditor`).
 * 컨트롤러는 얇게 유지하고 비즈니스 로직은 서비스에 위임한다.
 */
export const psPostRouter: Router = Router();

const MAX_PAGE = 1_000_000;
const MAX_PAGE_SIZE = 100;

/** 10진수 숫자만 받는다 ("1e3"·"0x10"·배열 등은 거부) */
function toInteger(raw: unknown): number | null {
  if (typeof raw !== "string" || !/^\d+$/.test(raw)) return null;

  const value = Number(raw);
  return Number.isSafeInteger(value) ? value : null;
}

function parseId(raw: unknown): number {
  const id = toInteger(raw);

  if (id == null || id <= 0) {
    throw HttpError.badRequest(`Invalid post id: ${String(raw)}`, "INVALID_ID");
  }

  return id;
}

function parsePagingParam(
  raw: unknown,
  fallback: number,
  name: string,
  min: number,
  max: number
): number {
  if (raw == null) return fallback;

  const value = toInteger(raw);
  if (value == null || value < min || value > max) {
    throw HttpError.badRequest(
      `${name}: ${min}~${max} 사이의 정수여야 합니다.`,
      "INVALID_PARAM"
    );
  }

  return value;
}

// 게시글 등록 — 생성된 id 를 raw number 로 반환한다 (기존 계약)
psPostRouter.post("/posts", requirePostEditor, async (req, res) => {
  const id = await psPostService.createPost(parsePost(req.body));
  res.json(id);
});

// 게시글 목록 조회 (Spring Data Page 형태)
psPostRouter.get("/posts", async (req, res) => {
  const page = parsePagingParam(req.query.page, 0, "page", 0, MAX_PAGE);
  const size = parsePagingParam(req.query.size, 10, "size", 1, MAX_PAGE_SIZE);

  res.json(await psPostService.getPosts(page, size));
});

// 게시글 상세 조회
psPostRouter.get("/posts/:id", async (req, res) => {
  res.json(await psPostService.getPostById(parseId(req.params.id)));
});

// 게시글 수정 — 수정된 id 를 raw number 로 반환한다 (기존 계약)
psPostRouter.put("/posts/:id", requirePostEditor, async (req, res) => {
  const id = await psPostService.updatePost(
    parseId(req.params.id),
    parsePost(req.body)
  );

  res.json(id);
});

// 게시글 삭제 — 본문 없이 200
psPostRouter.delete("/posts/:id", requirePostEditor, async (req, res) => {
  await psPostService.deletePost(parseId(req.params.id));
  res.status(200).end();
});
