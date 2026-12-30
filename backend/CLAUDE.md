# Backend CLAUDE.md

Express 5 + TypeScript 백엔드 개발 가이드. 루트 [`CLAUDE.md`](../CLAUDE.md)의 명령어와 함께 참고할 것.

## 스택

| 기술 | 용도 |
|------|------|
| Express 5 | HTTP 프레임워크 |
| TypeScript (NodeNext ESM) | 언어 |
| Prisma 7 + `@prisma/adapter-mariadb` | MySQL ORM |
| express-session | 세션 (프로세스 메모리) |
| Passport (`passport-google-oauth20`) | Google OAuth2 로그인 |
| googleapis | Google Drive v3 / Forms v1 |
| zod | 환경변수 스키마 검증 |
| Vitest + Supertest | 테스트 |

> **ESM 주의:** `"type": "module"` + `moduleResolution: NodeNext` 이므로
> 상대 경로 import 에 **`.js` 확장자를 반드시** 붙인다 (`./foo.service.js`).
> TypeScript 파일을 가리키더라도 확장자는 `.js` 다.

## 모듈 구조

```
src/
├── index.ts                    # 부트스트랩 (listen, graceful shutdown)
├── app.ts                      # createApp() — 미들웨어/라우터 조립
├── config/
│   ├── env.ts                  # zod 환경변수 스키마
│   ├── session.ts              # express-session (MemoryStore)
│   └── passport.ts             # Google OAuth2 전략, scope 정의
├── middleware/
│   ├── requireAuth.ts          # 인증 게이트 (401 JSON)
│   ├── requirePostEditor.ts    # 게시글 쓰기: PSPOST_ADMIN_EMAILS 계정만 (401 / 403)
│   └── errorHandler.ts         # 전역 에러 → JSON, 404 핸들러
├── lib/
│   ├── httpError.ts            # 상태코드를 가진 예외
│   ├── page.ts                 # Spring Data Page 형태 헬퍼
│   ├── prisma.ts               # Prisma client (지연 초기화)
│   └── ttlCache.ts             # 만료 시간 메모리 캐시 + 같은 키 동시 요청 합치기 (만료 항목은 조회·저장 때 지운다)
├── testing/
│   ├── fakePrisma.ts           # 테스트용 인메모리 psPost 저장소
│   └── fakeTossClient.ts       # 테스트용 가짜 토스 클라이언트 (호출 기록)
├── types/
│   ├── express.d.ts            # req.user 타입 확장
│   └── session.d.ts            # express-session 세션 값 타입 (stocksim 포트폴리오, trader 로그인 등)
└── modules/
    ├── ping/                   # GET /api/ping
    ├── jsonprettier/           # /api/json/**       (공개)
    ├── pspost/                 # /api/posts/**      (조회 공개, 쓰기는 requirePostEditor)
    ├── stocksim/               # /api/stocksim/**   (공개) 모의투자 — 아래 '모의투자 모듈' 참고
    ├── trader/                 # /api/trader/**     자동매매 본인 전용 (ID/비밀번호) — 아래 '자동매매 로그인' 참고
    └── survey/                 # /api/auth/**, /api/oauth2/**, /api/forms/**
```

모듈 내부 구조: `*.router.ts` → `*.service.ts` → `*.types.ts` (+ 필요 시 클라이언트/팩토리)

## 새 모듈 추가 패턴

```
src/modules/newmodule/
├── newModule.router.ts    # Router, 경로만 정의하고 로직은 서비스에 위임
├── newModule.service.ts   # 비즈니스 로직
├── newModule.types.ts     # 요청/응답 DTO 타입
├── newModule.service.test.ts
└── newModule.router.test.ts
```

`src/app.ts` 의 `createApp()` 에서 mount 한다. **공개/인증 구분이 여기서 결정된다:**

```ts
// --- 공개 (인증 불필요) ---
api.use(newModuleRouter);

// --- 인증 필요 ---
api.use(newModuleRouter);   // 라우터 안에서 router.use("/newmodule", requireAuth)
```

## 보안 경계

기존 Spring `SecurityConfig` 의 `permitAll` / `authenticated` 를 그대로 옮긴 것이다.

**공개 (인증 불필요)**
- `GET /api/ping`
- `GET /api/auth/me` — 로그인 전에도 프론트가 호출한다. **절대 401 을 내면 안 된다.**
- `POST /api/auth/logout`
- `/api/json/**`
- `GET /api/posts/**`
- `/api/stocksim/**` (포트폴리오는 브라우저 세션 단위)
- `/api/oauth2/**`, `/api/login/oauth2/**` (OAuth2 플로우)

**인증 필요 (`requireAuth`)**
- `/api/forms/**`

**게시글 쓰기 권한 필요 (`requirePostEditor`)**
- `POST·PUT·DELETE /api/posts/**` — `PSPOST_ADMIN_EMAILS` 에 있고 Google 이 이메일을 확인한 계정만.
  비로그인 401, 그 밖의 계정 403. 아무 Google 계정이나 로그인할 수 있으므로 `requireAuth` 로는 부족하다.

**자동매매 로그인 필요 (`requireTraderAuth`, Google 로그인과 별개)**
- `/api/trader/**` — 단 `POST /api/trader/auth/login`, `POST /api/trader/auth/logout`,
  `GET /api/trader/auth/me`(비로그인에도 200)는 공개

미인증 요청은 Google 로 리다이렉트하지 않고 **401 JSON** (`{ error: { code: "UNAUTHORIZED" } }`) 을 반환한다.

## OAuth2 경로 (변경 금지)

Google Cloud Console 의 "승인된 리디렉션 URI" 와 묶여 있어서 마음대로 바꾸면 로그인이 깨진다.

| 경로 | 역할 |
|------|------|
| `GET /api/oauth2/authorization/google` | 로그인 시작 (프론트가 `window.location.href` 로 이동) |
| `GET /api/login/oauth2/code/google` | Google 콜백 (인가코드 수신) |

로그인 성공 시 `APP_LOGIN_SUCCESS_REDIRECT` 로 리다이렉트한다.

게시글용 로그인은 `?for=pspost` 로 시작한다. 이름·이메일만 요청하고(Drive/Forms 권한 없음) 같은 출처의 `/pspost` 로 돌아온다.
돌아갈 주소를 요청에서 직접 받지 않는다 (오픈 리다이렉트 방지).

## 환경변수

`.env` (git 제외). 템플릿은 [`.env.example`](.env.example).

| 변수 | 기본값 | 비고 |
|------|--------|------|
| `NODE_ENV` | `development` | `production` 이면 세션 쿠키에 secure 플래그 |
| `PORT` | `8080` | |
| `DATABASE_URL` | (없음) | `mysql://user:pass@host:3306/page` |
| `SESSION_SECRET` | 개발용 기본값 | **운영에서는 반드시 지정** |
| `SESSION_COOKIE_NAME` | `psk.sid` | |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | (없음) | 없으면 로그인 경로만 503 |
| `GOOGLE_CALLBACK_URL` | `http://localhost:8080/api/login/oauth2/code/google` | Console 등록값과 일치해야 함 |
| `APP_LOGIN_SUCCESS_REDIRECT` | `http://localhost:5173/googleform/forms` | |
| `PSPOST_ADMIN_EMAILS` | (없음) | 게시글 쓰기를 허용할 Google 계정 (쉼표 구분). 없으면 아무도 쓸 수 없다 |
| `TOSS_CLIENT_ID` / `TOSS_CLIENT_SECRET` | (없음) | 토스증권 Open API. 없으면 `/api/stocksim` 시세 요청만 503 |
| `TOSS_API_BASE_URL` | `https://openapi.tossinvest.com` | |
| `DART_API_KEY` | (없음) | OpenDART. 없으면 재무 지표(PER·PBR 등)만 빠지고 나머지는 동작 |
| `DART_API_BASE_URL` | `https://opendart.fss.or.kr/api` | |
| `CBOE_API_BASE_URL` | `https://cdn-api.cboe.com/api/global` | Cboe 공개 데이터 (VIX). 키 불필요. 로컬 확인 때 가짜 서버로 바꿀 수 있다 |
| `TRADER_ADMIN_USERNAME` / `TRADER_ADMIN_PASSWORD_HASH` | (없음) | `/trader` 본인 계정. 없으면 로그인 항상 실패. 해시는 `npm run trader:hash-password` |
| `TRADER_TOTP_SECRET` | (없음) | 2단계 인증 비밀키(base32). 있으면 로그인·재개·전략 켜기·설정 변경에 6자리 코드. 만들기 `npm run trader:totp-setup` |
| `TRADER_SESSION_IDLE_MINUTES` / `TRADER_SESSION_MAX_HOURS` | `30` / `12` | trader 로그인 유휴·절대 만료 |
| `TRADER_DATABASE_URL` | (없음) | 엔진 DB(`trader_web` 계정) `mysql://trader_web:pass@host:3306/trader`. 없으면 `/api/trader` 대시보드·조작 API 만 503 `TRADER_DB_NOT_CONFIGURED` |
| `TRADER_ACCOUNT_NAME` | `paper-default` | 대시보드가 보는 엔진 계좌 이름 (`accounts.name`) |

**시크릿은 전부 optional 이다.** 하나가 없다고 프로세스 부팅을 막지 않고,
해당 시크릿을 쓰는 엔드포인트만 런타임에 실패한다.
(예: Google 시크릿이 없어도 JSON Prettier / PS Post 는 동작한다)

## 모의투자 모듈 (`modules/stocksim/`)

| 파일 | 역할 |
|---|---|
| `toss/tossClient.ts` | 토스증권 Open API — **조회 전용**. 주문 API(실계좌 체결)는 노출하지 않는다. 토큰은 client 당 1개라 캐시·단일 발급 |
| `cboe/cboeClient.ts` | Cboe 공개 데이터 — VIX 현재값(15분 지연)·일별 기록(CSV). 토스 시장 지표에 VIX 가 없어서 쓴다 |
| `dart/dartClient.ts` | OpenDART — 종목코드→고유번호(zip), 사업보고서 주요계정·배당. 회사별 하루 캐시 |
| `marketData.service.ts` | 시세·캔들·호가·체결·수급·검색. `TtlCache` 로 토스 rate limit 보호 |
| `candleSeries.ts` | 봉 묶음 캐시 — 처음엔 200개씩 이어 받고, 만료되면 최신 1페이지만 받아 이어 붙인다. 이어지지 않거나 KST 날짜가 바뀌면 전체를 다시 받는다. 종목·지수 캔들이 같이 쓴다 |
| `indicators.ts` | 이동평균·EMA·RSI·MACD·볼린저·최대낙폭·봉 묶기(5/15분, 주, 월) — 순수 함수 |
| `valuation.ts` | DART 값 + 발행주식수 + 현재가 → EPS·BPS·PER·PBR·ROE·배당수익률 |
| `overview.service.ts` | 종목 헤더용 개요 (부분 실패해도 나머지는 보여준다) |
| `analysis.service.ts` | 규칙 기반 매수·매도 점수표. 항목마다 점수·사유·계산값, 합계로 5단계 등급 |
| `analysis.guide.ts` | 매매 신호 항목별 설명·점수 기준표·주의점 (화면 상세 설명용) |
| `investorFlow.service.ts` | 투자자 동향 확장 — 장중 외국인·기관 수급 스냅샷(서버가 모음), 투자자별 순매수·순매도 상위 종목 |
| `market.service.ts` | 코스피·코스닥 지수(토스 시장 지표 API), 시장 투자자별 매매대금, 자체 계산 공포·탐욕 지수 |
| `stockSim.service.ts` | 가상 매매 규칙 (시장가, 체결가=서버가 조회한 현재가) |
| `flowHistory.service.ts` | 투자자 동향·공매도 일별 과거 기록 한 페이지(`/stocks/:symbol/investors/history`·`/short-selling/history`, `until=YYYY-MM-DD`, 최대 100일, 오래된 것부터, 값은 문자열) — 자동매매 일봉 팩터 ML 수집용 (12-09 에 지웠다가 12-11 되살림). 매매동향 한도를 화면·장중 수집과 나눠 쓰므로 `flowHistoryThrottle`(300ms). 최신 페이지만 60초 캐시, 과거 페이지는 남기지 않는다 |
| `history.service.ts` | 1분봉·일봉(`interval=1m|1d`, 기본 1m) 과거 기록 한 페이지(`before`, 최대 200개, 값은 문자열) — 자동매매 학습·스윙 검증 데이터 수집용. 종목은 `historyThrottle`, 지수는 `marketThrottle`, 과거 페이지 1시간 캐시(만료된 페이지는 `TtlCache` 가 저장 때 지운다) |

- 추천은 교육용 신호다. 응답의 `disclaimer` 를 화면에 항상 보여준다.
- 지표·점수 규칙을 바꾸면 `analysis.service.ts` 상단 표, 항목 설명·점수 기준표(`analysis.guide.ts`), `analysis.service.test.ts` 를 함께 고친다.
  테스트가 "기준표에서 matched 인 줄의 점수 = 실제 점수"를 검사하므로 기준표만 어긋나도 실패한다.
- 재무 지표는 실패해도 예외를 던지지 않고 `valuationNote` 에 이유를 남긴다 (키 미설정, ETF 등).
- 공포·탐욕 지수는 공식 지수가 아니다. 항목·구간을 바꾸면 `market.service.ts` 상단 표와 `market.service.test.ts` 를 함께 고친다.
  계산하지 못하면 `fearGreed: null` + `fearGreedNote` 로 이유를 주고 지수는 그대로 보여준다.
- 토스는 종목별 투자자 매매동향을 **일별로만** 준다. 장중 흐름은 `investorFlow.service.ts` 가 당일 잠정치를 `updatedAt` 별로 메모리에 쌓은 것이다.
  오늘 조회된 종목(최대 20개)만 장중(평일 09:00~15:40 KST) 5분마다 백그라운드로 받는다(`startIntradaySampler`, `index.ts` 에서 시작).
  매매동향 한도(초당 10회)를 수집이 다 쓰지 않도록 종목 사이를 250ms 띄운다 (`samplerThrottle`, 테스트는 0).
  수집도 화면 조회와 같은 60초 캐시를 거치므로 방금 화면이 받은 종목은 다시 부르지 않는다.
  처음 조회하기 전 시간은 채울 수 없고, 재배포하면 그날 모은 기록이 사라진다.
- 투자자 동향 화면은 60거래일을 받지만 매매 신호의 수급 점수는 최근 20거래일만 쓴다 (`FLOW_SCORE_DAYS`).
- 등락률(관심종목 줄·투자자별 순위)의 전일 종가는 종목마다 일봉 2개로 구한다. 차트 일봉과 같은 한도(초당 20회)라
  `종목:시세 날짜` 키로 하루 캐시하고(장이 시작돼 시세 날짜가 바뀔 때만 다시 받는다), 순위는 5개씩 500ms 간격으로 받는다 (`rankingThrottle`, 테스트는 0).
- 현재가는 받는 중인 종목을 다시 부르지 않고(single-flight), 받을 때 최근 15초 안에 물어본 다른 종목도 한 번에 같이 받는다.
  시세 개요와 관심종목 줄이 5초마다 엇갈려 폴링해도 토스 호출은 5초에 1회다. 상·하한가는 KST 날짜 키로 1시간 캐시한다.
- **같은 데이터를 다시 받는 호출을 늘리지 않는다.** 캔들을 새로 쓰면 `CandleSeries` 를, 하루 동안 같은 값이면 날짜를 키에 넣은 캐시를 쓴다.
- 토스가 429 를 주면 `[toss] 429 rate limited: <경로>` 를 콘솔에 남긴다 (`docker logs pskhome-be-1`). 어느 한도 묶음이 넘쳤는지 이걸로 본다.
- 시장 지표 캔들은 토스 한도가 초당 5회라 `marketThrottle` 로 호출 간격을 벌린다 (테스트는 0 으로 둔다).
- 토스 토큰은 client 당 1개다. **로컬에서 운영과 같은 키로 서버를 오래 띄워 두면 운영 토큰이 계속 밀려난다** (401 `token-revoked`).
  클라이언트가 한 번은 새로 받아 재시도하지만, 두 프로세스가 번갈아 발급하면 요청마다 토큰을 새로 받게 된다.
  로컬 화면 확인은 가능하면 가짜 토스 서버(`TOSS_API_BASE_URL`)로 한다.

## 자동매매 로그인 (`modules/trader/`)

본인만 쓰는 비공개 영역이다. 사이트 어디에도 링크하지 않고, 응답에 `X-Robots-Tag: noindex` · `Cache-Control: no-store` 를 붙인다.
저장소가 공개라 경로는 숨겨지지 않는다 — **보호는 로그인으로만 한다.**

- 계정은 `.env` 의 아이디 + scrypt 해시 하나. 평문 비밀번호는 어디에도 두지 않는다.
  해시 형식은 `scrypt:N:r:p:salt:hash` — `$` 를 쓰면 compose `.env` 가 변수로 치환한다
- 실패 응답은 아이디·비밀번호 구분 없이 같은 401 `LOGIN_FAILED`. 계정 미설정·해시 손상도 같은 계산을 거쳐 실패한다
- IP 별 15분 5회, 전체 15분 20회 실패하면 429. `trust proxy` 라 IP 는 위조될 수 있어 전체 제한을 둔다 (카운터는 프로세스 메모리)
- 로그인 시 세션 ID 를 재발급한다(세션 고정 방지). 같은 쿠키의 Google 로그인(`session.passport`)은 옮겨 담는다
- trader 로그인은 `session.trader` 에만 있다. Google 로그인으로는 `/api/trader/**` 를 통과할 수 없다
- 매매 엔진은 Python(`../trader/`)이다. 엔진은 이 백엔드의 **stocksim 공개 GET 엔드포인트로 실시세를 읽는다**
  (`/api/stocksim/trades/:symbol`, `/orderbook/:symbol`, `/stocks/:symbol/investors/intraday`, `/stocks/:symbol/overview`, `/market`,
  `/rankings/investors`, `/chart/:symbol`, 학습 데이터 수집용 `/history/:symbol`·`/market/:symbol/history`, 스윙 검증 종목군 `/universe`).
  목록은 엔진 `trader/src/trader/marketdata/stocksim_client.py` 의 `ALLOWED_PATHS` 와 같다.
  **이 응답 형태(필드 이름·시각의 오프셋 포함 ISO 형식)를 바꾸면 엔진이 깨진다** — `trader/src/trader/marketdata/` 와 그 테스트를 함께 고친다.
  엔진은 토스 키를 갖지 않으므로 토스 호출 한도는 이 백엔드의 캐시가 함께 지킨다. stocksim 주문 API 는 엔진이 쓰지 않는다.
- **2단계 인증 (TOTP, `totp.ts`)**: RFC 6238 (SHA1·6자리·30초, ±1스텝, 같은 스텝 재사용 금지). 라이브러리 없이 node:crypto 로 구현.
  - `TRADER_TOTP_SECRET` 이 있으면 로그인에 `code` 필요 (실패 응답은 비밀번호 오류와 같은 `LOGIN_FAILED`). 로그인 직후 5분은 step-up 으로 친다
  - `POST /api/trader/auth/step-up {code}` → 5분 동안 위험이 커지는 조작 허용 (`session.trader.stepUpAt`). 틀린 코드도 로그인 실패 제한에 들어간다
  - 비밀키가 없으면 재개·전략 켜기·설정 변경은 403 `TOTP_NOT_CONFIGURED`. 긴급 정지·전략 끄기는 된다
  - `/api/trader/auth/me`: 비로그인 `{authenticated:false, totpRequired}`, 로그인 `{authenticated, username, totpEnabled, stepUpUntil}`
  - 기동 로그 `[trader] login configured (2FA on|off)` / `login disabled: <이유>` 로 설정이 들어왔는지 본다 (값은 남기지 않음)
- **조작 API** (`traderControl.service.ts`, 같은 출처의 JSON 요청만 — `requireSameOrigin`):
  `POST control/halt`(코드 없이) · `POST control/resume`(step-up) · `POST control/strategies/:id {enabled}`(켜기만 step-up) ·
  `PUT control/settings {values}`(step-up, 바꾼 항목만) · `POST control/settings/revert`(step-up, 직전 버전 값으로).
  엔진 DB 의 `engine_state` 에만 쓰고 `risk_events` 에 기록한다. 엔진이 약 5초 안에 읽어 반영한다 (형식은 `trader/src/trader/control.py`).
  **운영 설정의 원본은 engine_state `settings`** (`{version, values, by, at, previous}`, trader.env 아님). 서버가 지금 값에 바꾼 항목을 합쳐
  전체를 검증(`validateSettings` — 문자열 Decimal `cmpDec`, 시각 HH:MM:SS, 범위·값 사이 관계·장 시간)하고 새 버전으로 저장한다. 엔진이 한 번 더 검증한다.
  `settings` 가 아직 없으면(엔진이 trader.env 값을 옮기기 전) 409 `ENGINE_NOT_READY`, 바뀐 값이 없으면 400 `NO_CHANGE`, 직전 값이 없으면 409 `NO_PREVIOUS`.
  `trader_web` 에 쓰기 권한이 없으면 503 `TRADER_DB_NO_WRITE` (`trader/db/grant_web_control.sql`).
  같은 출처로 인정하는 값(`allowedOrigins`): 요청 Host·X-Forwarded-Host, `GOOGLE_CALLBACK_URL`(운영 공개 주소 `https://elfaka.kr`), `APP_LOGIN_SUCCESS_REDIRECT`.
  운영은 Cloudflare → traefik 을 거쳐 Host 가 그대로 오지 않을 수 있다 (요청 주소만 비교하면 운영에서 step-up·조작이 전부 403 이었다).
  막히면 `[trader] BAD_ORIGIN {...}` 로그에 Origin·Host·X-Forwarded-*·Content-Type 이 남는다.
- **조회 API** (`traderStatus.service.ts`): `status`(상태 신호·킬스위치·스위치·설정·알림) · `equity`(일별 추이 + MDD, SQL 창 함수 한 번. 지금 총자산은 요약 전체가 아니라 `getCurrentEquity` 로만 구한다) ·
  `strategies`(오늘 집계·최근 판단 40개 — 최근 `RECENT_DAYS`(14)일 안에서만 찾는다) · `activity`(체결·주문 실패·위험 이벤트를 시간순으로. 위험 이벤트는 여기로만 본다).
  활동 항목은 `category`·한글 `title`·`detail`·`code`(위험 관리 거부)·`strategyId`·`by`·`diff`(설정 키·전·후)·`groupKey`(연달아 같은 내용 묶기)를 준다 (`describeEvent`).
  새 위험 이벤트 종류를 엔진에 추가하면 `describeEvent` 에 한글 설명을 넣는다. `decisions` 는 점수 항목(`parts`)·이동평균(`ma`)·무효 조건(`invalidation`)도 준다.
  장 구간 `marketPhase`: 09:00~15:20 정규장 · 15:20~15:30 마감 동시호가(체결이 없다) · 그 밖. 시세 끊김 경고(`QUOTE_STALE`)는 정규장에서만 낸다.
  `status.universe`: 엔진의 오늘 볼 종목(engine_state `universe` — 자동 선정 결과·제외 사유) + `watching`(지금 시세를 보는 종목, 목록 밖 보유 포함).
  운영 설정에 종목 선정(`universe_mode`·`universe_max_symbols`·`universe_pinned`)과 `risk_max_open_positions` 가 있다 — DB 설정에 없는 새 키는 엔진 적용값으로 채워 검증한다.
  `status.voltarget`: 변동성 타깃 그림자 기록(engine_state `voltarget`, 엔진 `trader/src/trader/voltarget.py`, 평일 20:30 이후 하루 한 번) — 코스피200 ETF(069500) 비중·
  조정 예정(`pending`)·조정 기록·일별 그림자 가치/단순 보유(`series`, 최근 400점)·구간 성과(`stats.reference` 참고 구간 / `live` 그림자 기록). 키는 camelCase 로 바꾸고 값은 문자열 그대로,
  형식이 틀린 칸은 null·틀린 점은 뺀다(`volTargetState`). 시작일·`latest` 가 없으면 전체 null. 조정 결정은 위험 이벤트 `VOLTARGET_REBALANCE`(활동 로그 system·정보).
  활동 로그 퍼센트는 `pctOf`(BigInt 문자열 연산)로 만든다 — `Number()` 로 반올림하지 않는다.
  `status.breadth`: 시장 폭 그림자 기록(engine_state `breadth`) — 최근 비율·기준·신호일별 5·40거래일 뒤 성과(`outcomes`, 최근 30개, `trades` 는 보유일 → {status, exitDate, ret})·아무 날 비교(`baseline`). 400일 `history` 는 내려보내지 않는다 (`breadthState`).
  `status.universePerf`: 종목 선정 효과(engine_state `universe_perf`) — 날짜별 선정 평균·069500·초과·종목별(최근 20일)과 통계(`universePerfState`).
- **그래프·지표 API** (`traderCharts.service.ts`, 조회만):
  `chart?symbol=&interval=60|300`(그 종목 봉이 있는 마지막 KST 거래일의 봉·VWAP/SMA20 선·체결·신호·보유 시 손절/목표가·최신 지표와 VWAP 괴리) ·
  `scores?symbol=`(점수 전략 합계·가격/맥락/이슈 점수 추이, 기준선, 최신 항목별 점수) ·
  `stats`(오늘 체결·비용, 청산된 거래(보유 0→0)의 승률·평균 손익, 실현/평가 손익, 계획 손익비, 오늘 위험 관리 거부 사유별 건수).
  symbol 은 영숫자 16자, interval 은 60·300 만 받는다(그 외 400). 봉 구간은 `TIMESTAMPDIFF` 로 나눈다 (`UNIX_TIMESTAMP` 는 세션 시간대를 탄다).
  기준선 `SCORE_THRESHOLDS` 는 엔진 `scoring/combine.py` 의 `CombinationRule` 기본값과 같아야 한다. `equity` 는 점마다 `drawdown` 과 `current` 를 준다.
- **대시보드 API** (`/api/trader/summary|orders|fills|decisions|performance`, 모두 trader 로그인 필요):
  엔진 DB 를 `trader_web` 계정으로 조회한다 (`traderDb.ts`, mariadb 풀 3개, `TRADER_DATABASE_URL`). 풀은 그레이스풀 셧다운에서 닫는다 (`closeTraderPool`).
  - 조회 서비스(`traderDashboard`·`traderStatus`·`traderCharts`)는 SELECT(·WITH) 만 쓴다 (테스트가 검사한다). 쓰기는 `withTraderTx` 를 쓰는 `traderControl` 에만 둔다
  - 한 요청 안에서 서로 의존하지 않는 조회는 `Promise.all` 로 한 번에 보낸다 (`getSummary`·`getChart`·`getStats`). 풀이 3개라 한 번에 3~4개를 넘기지 않는다 (넘치면 풀에서 기다린다)
  - 비율(누적 수익률·손실 한도 사용률·비중·MDD)도 SQL DECIMAL 로 나눈다 (`ratios()`)
  - 금액 계산(평가금액·손익)은 SQL DECIMAL 로 하고 **문자열**로 내려보낸다. JS number 로 바꾸지 않는다
  - DATETIME 은 엔진이 UTC 로 저장한다 → `utcIso()` 로 `...Z` 문자열
  - **신호 성과** `performance?days=5|20`(없으면 전체, 그 밖은 400): 전략 × 신호 × 기간(5m·15m·30m·close·rule) 줄마다 건수·평균·승률·최대 유리/불리에 더해
    `costPct`(왕복 비용 = 매수·매도 수수료 + 매도 세금 + 슬리피지 bps × 2 / 10000, `settings_effective` 현재값) · `netAvgReturnPct`·`netWinRate`(비용 뒤) ·
    `stdevPct`·`worstPct`·`tStat`(평균 / (표준편차/√n), 2건 미만·표준편차 0 이면 null) · `baselinePct`·`baselineCount`·`edgePct`(평균 − 기준선) 를 준다. 모두 문자열.
    `days`(평가된 KST 거래일 수, number)·`dayTStat`(날짜 묶음 t값 — 거래일별 평균 순수익의 평균 / (표준편차/√거래일), 2일 미만·표준편차 0 이면 null)도 준다. 판단 기준은 이 값이다 (`trader/CLAUDE.md` "판단 기준").
    매수 5분~장마감만 비용을 뺀다. **rule(규칙대로 거래했다면)은 엔진이 이미 비용을 뺀 값이라 다시 빼지 않는다.** 매도·청산은 "판 뒤 피한 손실"이라 net 이 null (t값은 그대로 평균).
    기준선 = 그 전략이 매수 신호를 낸 종목·KST 거래일의 모든 1분봉(`bars` interval_s=60)에서 샀다면 N분 뒤(같은 날 봉이 있을 때만)·그날 마지막 봉 종가까지의 평균 수익률 (매수 5분~장마감만).
    기간은 signal_performance 에 있는 최근 N 개 KST 거래일(`DATE(signal_ts + INTERVAL 9 HOUR)`). 한 번의 `WITH … SELECT` 로 계산하고 기간별로 60초 캐시한다 (`TtlCache`)
  - **비용 실측** `costs?days=5|20`(신호 성과와 같은 기간 규칙, 매수 판단의 최근 N 거래일): `{slippageBps, rows}` — 전략별 매수 신호(그림자 포함) 수·`withBook`(엔진 판단 기록 `inputs.book` 있음)·
    `quoteOnly`(기록 전 신호를 그 봉 안 마지막 quotes 최우선 호가로 반 스프레드만)·`halfSpreadBp`·`sweepBp`(신호 수량 × 종가만큼 매도호가를 먹은 평균가 − 중간가)·`worstSweepBp`·
    `overSlippageRate`(호가 소진 > 설정 슬리피지)·`fullRate`·`level1Rate`·`avgAgeS`. bp 는 중간가 대비, 모두 문자열(SQL DECIMAL). 기간별 5분 캐시.
    quotes 조회는 종목을 **범위 조건**(`q.symbol >= b.symbol AND q.symbol <= b.symbol`)으로 쓰고 `/*+ NO_MERGE(b) JOIN_ORDER(b, q) NO_BNL(q) */` 힌트를 붙인다 —
    등호면 MySQL 이 종목만으로 찾고 시각은 그 종목 전체를 걸러 내 운영에서 5초 한도(`max_execution_time`)를 넘었다 (2026-12-14, 로컬 117만 행 14.6초 → 0.09초)
  - 엔진 DB 스키마(`trader/migrations`)나 판단 기록(`inputs` JSON)이 바뀌면 `traderDashboard`·`traderStatus`·`traderCharts` 서비스를 함께 고친다

## 데이터베이스

`prisma/schema.prisma` 는 **기존 MySQL 테이블을 매핑만** 한다.
운영 DB 는 기존에 Hibernate `ddl-auto: validate` 로 운영되었고 테이블이 이미 존재하므로,
여기서 마이그레이션을 만들어 적용하지 않는다.

```bash
# 실제 DB 와 스키마가 어긋나는지 확인 (introspect)
cd backend && npm run prisma:pull

# 클라이언트 재생성 (schema.prisma 를 고쳤을 때)
cd backend && npm run prisma:generate
```

> Prisma 7 부터 접속 URL 은 `schema.prisma` 가 아니라 `prisma.config.ts` 에서 관리한다.
> 런타임 접속은 `src/lib/prisma.ts` 의 MariaDB driver adapter 가 담당한다.

**`DATABASE_URL` 의 사용자명/비밀번호에 `@ : / ? #` 가 들어가면 퍼센트 인코딩해야 한다**
(`p@ss` → `p%40ss`). 안 하면 host 를 잘못 잘라내 엉뚱한 곳에 붙으려 한다.

### MySQL 8 인증 (`allowPublicKeyRetrieval`)

MySQL 8 의 기본 인증 플러그인은 `caching_sha2_password` 다.
서버에 자격증명이 캐시돼 있지 않으면(MySQL 재시작 직후 등) full authentication 이 필요하고,
평문 연결에서는 서버의 RSA 공개키를 받아와야 한다.

`mariadb` 커넥터의 `allowPublicKeyRetrieval` 기본값은 **false** 라서,
끄면 handshake 가 치명적 오류로 끊기고 **커넥션이 하나도 만들어지지 않는다.**
이때 겉으로 드러나는 증상은 엉뚱하게도 이것뿐이다:

```
pool timeout: failed to retrieve a connection from pool after 10001ms
(pool connections: active=0 idle=0 limit=10)
```

`active=0 idle=0` 은 **풀 고갈이 아니라 연결이 아예 안 된다**는 신호로 읽어야 한다.
`src/lib/prisma.ts` 에서 이 옵션을 켜 두었으니 지우지 말 것.

## 테스트

```bash
# 전체 (외부 의존 없음 — MySQL/Google 불필요)
# pretest 훅이 prisma generate 를 먼저 돌리므로 클린 체크아웃에서도 바로 동작한다.
cd backend && npm test

# 모듈별 빠른 테스트
cd backend && npx vitest run src/modules/jsonprettier
cd backend && npx vitest run src/modules/pspost

# 단일 파일
cd backend && npx vitest run src/modules/pspost/psPost.service.test.ts

# watch 모드
cd backend && npm run test:watch
```

**테스트는 반드시 외부 의존 없이 돌아야 한다.**
- DB: `vi.mock("../../lib/prisma.js")` + `src/testing/fakePrisma.ts` (기존 H2 역할)
- Google: `vi.mock("./google/googleClientFactory.js")`
- 토스: `vi.mock("./toss/tossClient.js")` + `src/testing/fakeTossClient.ts`
- DART: `vi.mock("./dart/dartClient.js", () => ({ getDartClient: () => null }))` (클라이언트 자체 테스트는 fetch 주입)
- Cboe: `vi.mock("./cboe/cboeClient.js", () => ({ getCboeClient: () => fake }))` (시장 요약을 부르는 테스트만 필요)
  (`backend/.env` 에 실제 키가 있어도 테스트가 토스를 부르지 않도록 반드시 mock 한다)
- 세션: 저장소가 프로세스 메모리라 별도 준비가 필요 없다

## 공통 실수 패턴

### 1. 상대 경로 import 에 `.js` 확장자 누락

ESM + NodeNext 이므로 확장자가 없으면 런타임에 모듈을 못 찾는다.
`import { foo } from "./foo.service"` (X) → `"./foo.service.js"` (O)

### 2. `vi.mock` 대상 경로도 `.js`

```ts
vi.mock("../../lib/prisma.js", () => ({ getPrisma: () => fake }));
```
`.js` 를 빼면 mock 이 적용되지 않고 실제 DB 에 붙으려 한다.

### 3. `vi.mock` 은 hoist 된다

mock 팩토리에서 바깥 변수를 참조하려면 `vi.hoisted` 로 만든 홀더를 쓰고,
대상 모듈은 `await import(...)` 로 가져온다.

```ts
const holder = vi.hoisted(() => ({ prisma: null as unknown }));
vi.mock("../../lib/prisma.js", () => ({ getPrisma: () => holder.prisma }));
const { createPost } = await import("./psPost.service.js");
```

### 4. 새 엔드포인트의 인증 구분 누락

`createApp()` 에서 공개/인증 중 어디에 mount 할지 반드시 결정한다.
인증이 필요하면 라우터 내부에 `router.use("/경로", requireAuth)` 를 넣는다.

### 5. 프론트가 의존하는 응답 형태 변경

프론트 `src/api/*.ts` 의 타입과 계약이 묶여 있다. 특히:
- `GET /api/posts` 는 Spring Data `Page<T>` 형태 (`lib/page.ts` 의 `toPage`)
- `POST/PUT /api/posts` 는 **raw number** 를 반환한다 (객체로 감싸지 말 것)
- `GET /api/auth/me` 는 비로그인 시에도 200 + `{ authenticated: false }`.
  로그인하면 `canEditPosts`(게시글 쓰기 가능)·`formsAccess`(설문 권한까지 받은 로그인)를 함께 준다

### 6. Prisma Client 미생성 상태에서 테스트 실행

`lib/prisma.ts` 는 `@prisma/client` 를 import 하고, 이 패키지는 `prisma generate` 로 만들어지는
`.prisma/client` 를 재export한다. 생성 전에는 `Cannot find module '.prisma/client/default'` 로
**`createApp()` 을 import 하는 테스트 파일 전체가 죽는다.**

`npm test` 는 `pretest` 훅이 알아서 생성하지만,
`npx vitest run <파일>` 로 바로 실행할 때는 한 번은 `npm run prisma:generate` 가 필요하다.

### 7. Express 5 와일드카드 문법

Express 5(path-to-regexp v8)에서는 `/api/*` 가 유효하지 않다.
필요하면 `/api/*splat` 또는 `{*splat}` 형태를 쓴다.

### 8. 5xx 상태코드로 502 / 504 를 쓰지 않는다

운영(elfaka.kr)은 Cloudflare 뒤에 있다. Cloudflare 는 원본이 **502·504** 를 돌려주면 본문을 버리고
자기 오류 페이지(`text/plain` `error code: 502`)로 바꾼다. `{ error: { code, message } }` 가 사라져
프론트에는 axios 의 "Request failed with status code 502" 만 남는다.
외부 연동 실패는 **503** 으로 내려 원인 메시지가 그대로 전달되게 한다 (`stocksim/toss/tossClient.ts` 의 `UPSTREAM_FAILURE`).
5xx `HttpError` 는 `errorHandler` 가 콘솔에도 남기므로 `docker logs pskhome-be-1` 로 원인을 볼 수 있다.
