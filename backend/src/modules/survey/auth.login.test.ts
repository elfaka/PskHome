import { beforeAll, describe, expect, it, vi } from "vitest";
import request from "supertest";

/**
 * 로그인 용도(설문 / 게시글)에 따른 요청 권한과 돌아갈 주소.
 * Google 은 가짜 전략으로 바꾸고, 세션·라우터는 실제 코드를 쓴다.
 */
vi.hoisted(() => {
  process.env.GOOGLE_CLIENT_ID = "test-id";
  process.env.GOOGLE_CLIENT_SECRET = "test-secret";
  process.env.APP_LOGIN_SUCCESS_REDIRECT = "http://localhost:5173/googleform/forms";
  process.env.PSPOST_ADMIN_EMAILS = "owner@example.com";
});

const { createApp } = await import("../../app.js");
const { passport } = await import("../../config/passport.js");

type FakeStrategy = {
  authenticate(
    this: { redirect(url: string): void; success(user: Express.User): void },
    req: { path: string },
    options: { scope?: string[] }
  ): void;
};

const app = createApp();

beforeAll(() => {
  const fake: FakeStrategy = {
    authenticate(req, options) {
      if (req.path.includes("/code/")) {
        this.success({ id: "1", name: "Owner", email: "owner@example.com", emailVerified: true, accessToken: "t" });
      } else {
        this.redirect(`https://google.test/?scope=${encodeURIComponent((options.scope ?? []).join(" "))}`);
      }
    },
  };
  passport.use("google", fake as unknown as Parameters<typeof passport.use>[1]);
});

async function login(start: string) {
  const agent = request.agent(app);
  const begin = await agent.get(start);
  const done = await agent.get("/api/login/oauth2/code/google");
  const me = await agent.get("/api/auth/me");
  return { scope: new URL(begin.headers.location).searchParams.get("scope"), to: done.headers.location, me: me.body };
}

describe("Google 로그인 용도", () => {
  it("게시글용은 신원 확인 권한만 요청하고 /pspost 로 돌아온다", async () => {
    const r = await login("/api/oauth2/authorization/google?for=pspost");
    expect(r.scope).toBe("openid profile email");
    expect(r.to).toBe("http://localhost:5173/pspost");
    expect(r.me).toEqual({ authenticated: true, name: "Owner", canEditPosts: true, formsAccess: false });
  });

  it("설문용은 기존 권한과 주소를 유지한다", async () => {
    const r = await login("/api/oauth2/authorization/google");
    expect(r.scope).toContain("drive.readonly");
    expect(r.to).toBe("http://localhost:5173/googleform/forms");
    expect(r.me).toMatchObject({ canEditPosts: true, formsAccess: true });
  });

  it("모르는 용도(외부 주소)로는 보내지 않는다", async () => {
    const r = await login("/api/oauth2/authorization/google?for=https://evil.test");
    expect(r.to).toBe("http://localhost:5173/googleform/forms");
  });

  it("게시글용으로 시작했다가 설문용으로 다시 시작하면 설문으로 간다", async () => {
    const agent = request.agent(app);
    await agent.get("/api/oauth2/authorization/google?for=pspost");
    await agent.get("/api/oauth2/authorization/google");
    const done = await agent.get("/api/login/oauth2/code/google");
    expect(done.headers.location).toBe("http://localhost:5173/googleform/forms");
  });
});
