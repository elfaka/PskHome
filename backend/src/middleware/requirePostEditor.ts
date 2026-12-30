import type { Request, RequestHandler } from "express";

import { env } from "../config/env.js";
import { HttpError } from "../lib/httpError.js";

/**
 * 게시글 쓰기 권한 — PSPOST_ADMIN_EMAILS 에 있는 Google 계정만.
 *
 * 로그인 여부만으로는 부족하다 (아무 Google 계정이나 로그인할 수 있다).
 * 이메일은 Google 이 소유를 확인한 것만 인정한다. 목록이 비어 있으면 아무도 쓸 수 없다.
 */
export function isPostEditor(user: Express.User | undefined): boolean {
  const email = user?.email?.trim().toLowerCase();
  if (!email || user?.emailVerified !== true) return false;

  return (env.PSPOST_ADMIN_EMAILS ?? "")
    .split(",")
    .map((v) => v.trim().toLowerCase())
    .includes(email);
}

export const requirePostEditor: RequestHandler = (req: Request, _res, next) => {
  if (!req.isAuthenticated?.() || !req.user) {
    next(HttpError.unauthorized("로그인이 필요합니다."));
    return;
  }

  if (!isPostEditor(req.user)) {
    next(new HttpError(403, "FORBIDDEN", "이 계정은 글을 쓸 권한이 없습니다."));
    return;
  }

  next();
};
