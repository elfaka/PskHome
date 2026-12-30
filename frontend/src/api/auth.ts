import { api } from "./client";

/** `/api/auth/me` 응답 — 로그인 전에도 200 이다 */
export type Me = {
  authenticated: boolean;
  /** 헤더 표시용 이름 */
  name?: string;
  /** 게시글(/pspost)을 쓸 수 있는 계정인지 */
  canEditPosts?: boolean;
  /** 설문(Drive/Forms) 권한까지 받은 로그인인지. 게시글용 로그인은 false */
  formsAccess?: boolean;
};

export async function getMe(): Promise<Me> {
  const { data } = await api.get<Me>("/api/auth/me");
  return data;
}

export async function logout(): Promise<void> {
  await api.post("/api/auth/logout");
}
