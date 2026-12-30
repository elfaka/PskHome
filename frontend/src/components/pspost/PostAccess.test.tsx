import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import PostDetailPage from "@/app/(home)/pspost/[id]/page";
import PostsListPage from "@/app/(home)/pspost/page";
import { server } from "@/test/mocks/server";

import PostForm from "./PostForm";

const nav = vi.hoisted(() => ({ params: {} as { id?: string } }));
vi.mock("next/navigation", () => ({
  useParams: () => nav.params,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

function loginAs(me: object) {
  server.use(http.get("/api/auth/me", () => HttpResponse.json(me)));
}
const OWNER = { authenticated: true, name: "Owner", canEditPosts: true, formsAccess: false };
const VISITOR = { authenticated: true, name: "Visitor", canEditPosts: false, formsAccess: false };

describe("게시글 화면의 쓰기 권한", () => {
  beforeEach(() => {
    nav.params = {};
  });

  it("비로그인: 목록은 보이고 로그인 링크만 있다", async () => {
    render(<PostsListPage />);
    expect(await screen.findByText("테스트 제목")).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "로그인" })).toHaveAttribute(
      "href",
      "/api/oauth2/authorization/google?for=pspost"
    );
    expect(screen.queryByRole("link", { name: "새 글 작성" })).not.toBeInTheDocument();
  });

  it("허용된 계정: 새 글 작성이 보이고, 로그아웃하면 사라진다", async () => {
    let me: object = OWNER;
    server.use(
      http.get("/api/auth/me", () => HttpResponse.json(me)),
      http.post("/api/auth/logout", () => {
        me = { authenticated: false };
        return new HttpResponse(null, { status: 200 });
      })
    );
    render(<PostsListPage />);
    expect(await screen.findByRole("link", { name: "새 글 작성" })).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "로그아웃" }));
    expect(await screen.findByRole("link", { name: "로그인" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "새 글 작성" })).not.toBeInTheDocument();
  });

  it("허용되지 않은 계정: 읽기만 가능하다고 알린다", async () => {
    loginAs(VISITOR);
    render(<PostsListPage />);
    expect(await screen.findByText(/글을 쓸 권한이 없습니다/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "새 글 작성" })).not.toBeInTheDocument();
  });

  it("상세: 허용된 계정에만 수정·삭제가 보인다", async () => {
    nav.params = { id: "1" };
    const { unmount } = render(<PostDetailPage />);
    expect(await screen.findByRole("heading", { name: "테스트 제목" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "삭제" })).not.toBeInTheDocument();
    unmount();

    loginAs(OWNER);
    render(<PostDetailPage />);
    expect(await screen.findByRole("button", { name: "삭제" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "수정" })).toHaveAttribute("href", "/pspost/1/edit");
  });

  it("상세: 저장된 javascript: 링크는 클릭할 수 없다", async () => {
    nav.params = { id: "1" };
    server.use(
      http.get("/api/posts/:id", () => HttpResponse.json({ id: 1, title: "나쁜 링크", link: "javascript:alert(1)" }))
    );
    render(<PostDetailPage />);
    expect(await screen.findByRole("heading", { name: "나쁜 링크" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /문제 링크/ })).not.toBeInTheDocument();
  });

  it("작성 화면: 로그인·권한이 없으면 폼 대신 안내가 나온다", async () => {
    const { unmount } = render(<PostForm />);
    expect(await screen.findByText("로그인이 필요합니다")).toBeInTheDocument();
    expect(screen.queryByLabelText("제목")).not.toBeInTheDocument();
    unmount();

    loginAs(VISITOR);
    const second = render(<PostForm />);
    expect(await screen.findByText("글을 쓸 권한이 없는 계정입니다")).toBeInTheDocument();
    second.unmount();

    loginAs(OWNER);
    render(<PostForm />);
    expect(await screen.findByLabelText("제목")).toBeInTheDocument();
  });
});
