import Button, { buttonClass } from "@/components/ui/Button";

/** 게시글용 로그인 시작 — 이름·이메일만 요청하고 /pspost 로 돌아온다 */
const LOGIN_URL = "/api/oauth2/authorization/google?for=pspost";

export function PostLoginLink() {
  // Next 페이지가 아니라 백엔드 리다이렉트라 <Link> 를 쓰지 않는다 (prefetch 금지)
  return (
    <a href={LOGIN_URL} className={buttonClass()}>
      로그인
    </a>
  );
}

export function PostLogoutButton({
  name,
  onLogout,
}: {
  name?: string;
  onLogout: () => void;
}) {
  return (
    <Button onClick={onLogout} title={name ? `${name} 로그아웃` : undefined}>
      로그아웃
    </Button>
  );
}
