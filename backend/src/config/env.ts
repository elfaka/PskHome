import "dotenv/config";
import { z } from "zod";

/**
 * 환경변수 스키마
 *
 * [설계 의도]
 * - 기존 Spring 의 application-{local,prod,test}.yaml 프로파일 분기를 .env 하나로 통합한다.
 * - 시크릿(Google OAuth, DB URL)은 **optional** 로 둔다.
 *   값이 없다고 프로세스 부팅 자체를 막으면, 예를 들어 Google 시크릿 하나 때문에
 *   JSON Prettier / PS Post 같은 무관한 기능까지 죽는다.
 *   → 부팅은 항상 되고, 실제로 그 시크릿을 쓰는 엔드포인트만 런타임에 실패한다.
 */
const envSchema = z.object({
  NODE_ENV: z
    .enum(["development", "production", "test"])
    .default("development"),
  PORT: z.coerce.number().int().positive().default(8080),

  // --- MySQL (Prisma) ---
  DATABASE_URL: z.string().optional(),

  // --- 세션 ---
  SESSION_SECRET: z.string().default("psk-home-dev-session-secret"),
  SESSION_COOKIE_NAME: z.string().default("psk.sid"),

  // --- Google OAuth2 ---
  GOOGLE_CLIENT_ID: z.string().optional(),
  GOOGLE_CLIENT_SECRET: z.string().optional(),
  /**
   * Spring Security 시절의 redirect-uri 와 **동일한 경로**를 유지한다.
   * (Google Console 에 등록된 승인 리디렉션 URI 를 다시 등록하지 않기 위함)
   */
  GOOGLE_CALLBACK_URL: z
    .string()
    .default("http://localhost:8080/api/login/oauth2/code/google"),

  // 로그인 성공 후 이동할 프론트 라우트 (기존 app.login-success-redirect)
  APP_LOGIN_SUCCESS_REDIRECT: z
    .string()
    .default("http://localhost:5173/googleform/forms"),

  // --- 게시글(/pspost) 쓰기 권한 ---
  // 등록·수정·삭제를 허용할 Google 계정 이메일 (쉼표 구분). 없으면 아무도 쓸 수 없다. 조회는 공개.
  PSPOST_ADMIN_EMAILS: z.string().optional(),

  // --- 토스증권 Open API (모의투자 시세) ---
  // WTS 설정 > Open API 에서 발급. 호출하는 서버 IP 를 허용 IP 로 등록해야 한다.
  TOSS_CLIENT_ID: z.string().optional(),
  TOSS_CLIENT_SECRET: z.string().optional(),
  TOSS_API_BASE_URL: z.string().default("https://openapi.tossinvest.com"),

  // --- OpenDART (모의투자 재무 지표: PER·EPS·PBR 등) ---
  // https://opendart.fss.or.kr 에서 발급. 없으면 재무 지표만 빠지고 나머지는 동작한다.
  DART_API_KEY: z.string().optional(),
  DART_API_BASE_URL: z.string().default("https://opendart.fss.or.kr/api"),

  // --- Cboe 공개 데이터 (모의투자 VIX 지수, 키 불필요) ---
  CBOE_API_BASE_URL: z.string().default("https://cdn-api.cboe.com/api/global"),

  // --- 자동매매(/trader) 본인 전용 로그인 ---
  // 둘 중 하나라도 없으면 로그인은 항상 실패한다. 해시는 `npm run trader:hash-password` 로 만든다.
  TRADER_ADMIN_USERNAME: z.string().optional(),
  TRADER_ADMIN_PASSWORD_HASH: z.string().optional(),
  // 2단계 인증 (Google Authenticator, base32). 있으면 로그인·재개·전략 켜기·설정 변경에 6자리 코드가 필요하다.
  // 없으면 로그인은 비밀번호만, 위험이 커지는 조작은 거부된다. 만들기: `npm run trader:totp-setup`
  TRADER_TOTP_SECRET: z.string().optional(),
  TRADER_SESSION_IDLE_MINUTES: z.coerce.number().int().positive().default(30),
  TRADER_SESSION_MAX_HOURS: z.coerce.number().int().positive().default(12),
  // 자동매매 대시보드: 엔진 DB(trader)에 읽기 전용 계정(trader_web, SELECT 만)으로 붙는다. 없으면 대시보드 API 만 503
  TRADER_DATABASE_URL: z.string().optional(),
  TRADER_ACCOUNT_NAME: z.string().default("paper-default"),
});

export type Env = z.infer<typeof envSchema>;

/**
 * 환경변수를 읽어 검증한다.
 *
 * [빈 문자열을 "미설정"으로 취급하는 이유]
 * CD 파이프라인은 `.env` 를 `echo "SESSION_SECRET=${{ secrets.SESSION_SECRET }}"` 로 만든다.
 * 시크릿이 등록돼 있지 않으면 값이 비어 있는 `SESSION_SECRET=` 줄이 생기는데,
 * 빈 문자열도 엄연한 string 이라 zod 의 default/optional 이 적용되지 않는다.
 * 그대로 두면 express-session 이 "secret option required" 로 죽어 컨테이너가 재시작을 반복한다.
 * → 값이 빈 문자열이면 아예 없는 것으로 보고 기본값/optional 처리에 맡긴다.
 */
export function parseEnv(source: NodeJS.ProcessEnv): Env {
  const provided = Object.fromEntries(
    Object.entries(source).filter(([, value]) => value !== undefined && value !== "")
  );

  const parsed = envSchema.safeParse(provided);

  if (!parsed.success) {
    const detail = parsed.error.issues
      .map((i) => `  - ${i.path.join(".")}: ${i.message}`)
      .join("\n");
    throw new Error(`Invalid environment variables:\n${detail}`);
  }

  return parsed.data;
}

export const env = parseEnv(process.env);

export const isTest = env.NODE_ENV === "test";
export const isProduction = env.NODE_ENV === "production";
