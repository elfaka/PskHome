import { describe, it, expect, beforeEach, vi } from "vitest";
import request from "supertest";

import { createFakePrisma } from "../../testing/fakePrisma.js";

/**
 * 기존 `PsPostControllerTest.java` (MockMvc + H2) 이식.
 * H2 인메모리 DB → 인메모리 fake Prisma client 로, 실제 저장/조회까지 도는 통합 테스트를 유지한다.
 */
const holder = vi.hoisted(() => ({
  prisma: null as unknown,
  user: undefined as Express.User | undefined,
}));

vi.mock("../../lib/prisma.js", () => ({
  getPrisma: () => holder.prisma,
  disconnectPrisma: async () => {},
}));

// 실제 Google 로그인 대신, passport 가 읽는 세션 값을 직접 넣는다 (권한 미들웨어는 진짜가 돈다)
vi.mock("../../config/session.js", () => ({
  createSessionMiddleware: () => (req: Record<string, unknown>, _res: unknown, next: () => void) => {
    req.session = { passport: holder.user ? { user: holder.user } : {} };
    next();
  },
}));

const { env } = await import("../../config/env.js");
const { createApp } = await import("../../app.js");

const editor: Express.User = {
  id: "1",
  name: "Owner",
  email: "Owner@example.com",
  emailVerified: true,
  accessToken: "t",
};

const app = createApp();

const testPost = {
  title: "테스트 제목",
  site: "BOJ",
  problemNumber: "1001",
  link: "https://boj.kr/1001",
  level: "Silver",
  language: "Java",
  solution: "A + B",
  contentMd: "# 두 수의 합",
};

async function createTestPost(): Promise<number> {
  const res = await request(app).post("/api/posts").send(testPost);

  expect(res.status).toBe(200);
  return res.body as number;
}

describe("pspost routes", () => {
  beforeEach(() => {
    holder.prisma = createFakePrisma();
    holder.user = editor;
    env.PSPOST_ADMIN_EMAILS = "someone@example.com, owner@example.com";
  });

  describe("쓰기 권한", () => {
    const writes = [
      ["POST", () => request(app).post("/api/posts").send(testPost)],
      ["PUT", () => request(app).put("/api/posts/1").send(testPost)],
      ["DELETE", () => request(app).delete("/api/posts/1")],
    ] as const;

    async function expectAllRejected(status: number, code: string) {
      for (const [, send] of writes) {
        const res = await send();
        expect(res.status).toBe(status);
        expect(res.body.error.code).toBe(code);
      }
      // 거부된 요청이 데이터를 바꾸지 않았다
      const after = await request(app).get("/api/posts/1");
      expect(after.status).toBe(200);
      expect(after.body.title).toBe(testPost.title);
      expect((await request(app).get("/api/posts")).body.totalElements).toBe(1);
    }

    beforeEach(async () => {
      await createTestPost();
    });

    it("비로그인은 401, 조회는 가능", async () => {
      holder.user = undefined;
      await expectAllRejected(401, "UNAUTHORIZED");
    });

    it("허용되지 않은 계정은 403", async () => {
      holder.user = { ...editor, email: "other@example.com" };
      await expectAllRejected(403, "FORBIDDEN");
    });

    it("이메일이 확인되지 않았거나 없으면 403", async () => {
      holder.user = { ...editor, emailVerified: false };
      await expectAllRejected(403, "FORBIDDEN");
      holder.user = { ...editor, email: undefined };
      await expectAllRejected(403, "FORBIDDEN");
    });

    it("허용 목록이 비어 있으면 아무도 쓸 수 없다", async () => {
      for (const list of [undefined, "", " , "]) {
        env.PSPOST_ADMIN_EMAILS = list;
        await expectAllRejected(403, "FORBIDDEN");
      }
    });

    it("/api/auth/me 가 쓰기 가능 여부를 알려 준다", async () => {
      expect((await request(app).get("/api/auth/me")).body).toMatchObject({ authenticated: true, canEditPosts: true });
      holder.user = { ...editor, email: "other@example.com" };
      expect((await request(app).get("/api/auth/me")).body).toMatchObject({ authenticated: true, canEditPosts: false });
    });
  });

  describe("입력 검증", () => {
    it.each([
      ["제목 없음", { title: undefined }],
      ["제목 공백", { title: "   " }],
      ["사이트 없음", { site: "" }],
      ["문제 번호 없음", { problemNumber: null }],
      ["제목 256자", { title: "a".repeat(256) }],
      ["요약 256자", { solution: "a".repeat(256) }],
      ["문자열이 아닌 값", { level: 3 }],
      ["Prisma 연산자 객체", { title: { set: "x" } }],
      ["본문 초과", { contentMd: "a".repeat(200_001) }],
      ["isSolved 문자열", { isSolved: "true" }],
      ["javascript 링크", { link: "javascript:alert(1)" }],
      ["data 링크", { link: "data:text/html,x" }],
      ["주소가 아닌 링크", { link: "https://" }],
      ["링크 초과", { link: `https://a.kr/${"a".repeat(2_048)}` }],
    ])("%s → 400", async (_name, change) => {
      const id = await createTestPost();
      const body = { ...testPost, ...change };
      for (const res of [
        await request(app).post("/api/posts").send(body),
        await request(app).put(`/api/posts/${id}`).send(body),
      ]) {
        expect(res.status).toBe(400);
        expect(res.body.error.code).toBe("INVALID_POST");
      }
    });

    it("선택 항목은 비우거나 null 이어도 되고, 최대 길이까지 받는다", async () => {
      const res = await request(app).post("/api/posts").send({
        title: "a".repeat(255), site: "BOJ", problemNumber: "1", link: "", level: null, contentMd: "a".repeat(200_000),
      });
      expect(res.status).toBe(200);
    });

    it("정의하지 않은 필드(id)는 무시한다", async () => {
      const res = await request(app).post("/api/posts").send({ ...testPost, id: 999 });
      expect(res.body).toBe(1);
    });

    it.each(["size=0", "size=101", "size=abc", "size=1e1", "size=", "page=-1", "page=1000001", "page=1&page=2"])(
      "GET /api/posts?%s → 400",
      async (query) => {
        const res = await request(app).get(`/api/posts?${query}`);
        expect(res.status).toBe(400);
        expect(res.body.error.code).toBe("INVALID_PARAM");
      }
    );

    it("size=100 은 허용, 안전한 정수를 넘는 id 는 400", async () => {
      expect((await request(app).get("/api/posts?size=100")).status).toBe(200);
      expect((await request(app).get("/api/posts/9007199254740993")).status).toBe(400);
      expect((await request(app).get("/api/posts/0x10")).status).toBe(400);
    });
  });

  it("GET /api/posts returns 200 with the page structure", async () => {
    const res = await request(app).get("/api/posts?page=0&size=10");

    expect(res.status).toBe(200);
    expect(Array.isArray(res.body.content)).toBe(true);
    expect(res.body).toHaveProperty("totalElements");
    expect(res.body).toHaveProperty("totalPages");
    expect(res.body).toHaveProperty("number");
    expect(res.body).toHaveProperty("size");
    expect(res.body).toHaveProperty("first");
    expect(res.body).toHaveProperty("last");
    expect(res.body).toHaveProperty("empty");
  });

  it("GET /api/posts defaults to page=0 size=10", async () => {
    const res = await request(app).get("/api/posts");

    expect(res.status).toBe(200);
    expect(res.body.number).toBe(0);
    expect(res.body.size).toBe(10);
  });

  it("POST /api/posts returns 200 with a raw numeric id", async () => {
    const res = await request(app).post("/api/posts").send({
      title: "새 게시글",
      site: "Programmers",
      problemNumber: "42587",
      link: "https://programmers.co.kr/42587",
      level: "Level2",
      language: "Java",
      solution: "queue",
      contentMd: "# 프린터",
    });

    expect(res.status).toBe(200);
    expect(res.text).toMatch(/^\d+$/);
    expect(typeof res.body).toBe("number");
  });

  it("GET /api/posts/:id returns 200 after creating a post", async () => {
    const id = await createTestPost();

    const res = await request(app).get(`/api/posts/${id}`);

    expect(res.status).toBe(200);
    expect(res.body.id).toBe(id);
    expect(res.body.site).toBe("BOJ");
    expect(typeof res.body.createdAt).toBe("string");
    expect(Number.isNaN(new Date(res.body.createdAt).getTime())).toBe(false);
  });

  it("GET /api/posts/:id returns 404 for a missing post", async () => {
    const res = await request(app).get("/api/posts/999");

    expect(res.status).toBe(404);
    expect(res.body.error.code).toBe("NOT_FOUND");
  });

  it("GET /api/posts/:id returns 400 for a non-numeric id", async () => {
    const res = await request(app).get("/api/posts/abc");

    expect(res.status).toBe(400);
    expect(res.body.error.code).toBe("INVALID_ID");
  });

  it("PUT /api/posts/:id returns 200 with the same id", async () => {
    const id = await createTestPost();

    const res = await request(app)
      .put(`/api/posts/${id}`)
      .send({
        title: "수정된 제목",
        site: "BOJ",
        problemNumber: "1001",
        link: "https://boj.kr/1001",
        level: "Gold",
        language: "Kotlin",
        solution: "updated",
        contentMd: "# updated",
      });

    expect(res.status).toBe(200);
    expect(res.body).toBe(id);

    const after = await request(app).get(`/api/posts/${id}`);
    expect(after.body.title).toBe("수정된 제목");
    expect(after.body.level).toBe("Gold");
  });

  it("DELETE /api/posts/:id returns 200", async () => {
    const id = await createTestPost();

    const res = await request(app).delete(`/api/posts/${id}`);

    expect(res.status).toBe(200);

    const after = await request(app).get(`/api/posts/${id}`);
    expect(after.status).toBe(404);
  });
});
