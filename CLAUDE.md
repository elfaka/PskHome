# CLAUDE.md

이 파일은 Claude Code (claude.ai/code)에게 이 저장소의 코드베이스 작업 방법을 안내합니다.

> 각 서브 모듈의 상세 가이드: [`backend/CLAUDE.md`](backend/CLAUDE.md), [`frontend/CLAUDE.md`](frontend/CLAUDE.md), [`trader/CLAUDE.md`](trader/CLAUDE.md)
> 프로젝트 전체 개요: [`docs/skill.md`](docs/skill.md)
> **자동매매(코인 전환) 이어서 하기: [`docs/crypto-handoff.md`](docs/crypto-handoff.md) 를 먼저 읽는다** (진행 상황·사용자 결정·다음 단계)

## 에이전트 워크플로우 프로토콜

### Phase 1: 분석 (자동)
- 사용자 의도 파악
- 관련 코드베이스 탐색
- 반드시 읽을 파일: `CLAUDE.md` (루트), `backend/CLAUDE.md`, `frontend/CLAUDE.md`, `docs/skill.md`

### Phase 2: 설계 (자동 → 사용자 승인 필수)
- ExecPlan(구현 계획) 작성 후 사용자에게 제시
- **⚠️ 사용자 승인 없이 구현 시작 금지**

### Phase 3: 구현 (단계별 체크포인트)
구현 시작 전 **반드시** `.harness/context.md` 를 먼저 작성한다.
하네스 에이전트가 이 파일을 읽어 코드 구조만으로는 알 수 없는 비즈니스 의도를 테스트에 반영한다.

**`.harness/context.md` 작성 형식:**
```markdown
## 기능명
(예: 캘린더 기능)

## 목적
(예: 사용자별 일정 CRUD)

## 비즈니스 규칙
- (예: 과거 날짜 이벤트 생성 불가)
- (예: 동일 시간대 중복 이벤트 불가)
- (예: 본인 일정만 수정·삭제 가능)

## 인증/권한
- (예: 인증 필요 / 불필요, 역할 기반 등)

## 연동 모듈
- (예: survey 모듈의 Google 로그인 세션 재사용)

## 제약·예외
- (예: 하루 최대 10개 이벤트)
```

구현 완료(Phase 4) 후에는 `.harness/context.md` 내용을 비워 다음 기능 작업에 영향을 주지 않도록 한다.

각 구현 단계 완료 후 아래 검증 수행 후 커밋:

**백엔드:**
```bash
# 전체 테스트 (외부 의존 없음 — MySQL/Google 불필요)
cd backend && npm test

# 모듈별 빠른 테스트 (변경한 모듈만)
cd backend && npx vitest run src/modules/jsonprettier
cd backend && npx vitest run src/modules/pspost

cd backend && npm run lint
cd backend && npm run build
```

**프론트엔드:**
```bash
cd frontend && npm run lint
cd frontend && npm run build
cd frontend && npm run test
```

### Phase 4: 검증 보고
- 완료 기준(수락 조건) 체크
- 변경 사항 최종 요약 보고

---

## 명령어

### 백엔드 (Express 5 + TypeScript, Node 22)
```bash
# 의존성 설치
cd backend && npm install

# 로컬 실행 (로컬 MySQL 필요, 파일 변경 시 자동 재시작)
cd backend && npm run dev

# 프로덕션 빌드 (prisma generate + tsc, 출력: backend/dist/)
cd backend && npm run build

# 빌드 결과 실행
cd backend && npm start

# 테스트 (외부 의존 없음)
cd backend && npm test

# 단일 테스트 파일
cd backend && npx vitest run src/modules/pspost/psPost.service.test.ts

# Prisma
cd backend && npm run prisma:generate   # 클라이언트 재생성
cd backend && npm run prisma:pull       # 실제 DB 스키마와 대조(introspect)
```

환경변수는 `backend/.env` 에 둔다. 템플릿은 [`backend/.env.example`](backend/.env.example).

### 프론트엔드 (Next.js App Router + TypeScript)
```bash
# 개발 서버 (localhost:5173, /api → localhost:8080 프록시)
cd frontend && npm run dev

# 프로덕션 빌드 (standalone 출력: frontend/.next/standalone)
cd frontend && npm run build

# 빌드 결과 실행
cd frontend && npm start

# 린트
cd frontend && npm run lint

# 테스트 (Vitest + MSW, 서버 불필요)
cd frontend && npm run test

# 테스트 watch 모드
cd frontend && npm run test:watch
```

### 자동매매 엔진 (Python 3.12 + uv, `trader/`)
```bash
cd trader && docker compose -f compose.dev.yaml up -d db   # 로컬 MySQL 8.0.46 (127.0.0.1:3307)
cd trader && uv sync && uv run alembic upgrade head
cd trader && uv run pytest -q                               # MySQL 테스트 포함
cd trader && uv run ruff check . && uv run mypy
cd trader && uv run trader run | status | halt --reason "..." | resume
```
1단계는 **가상매매만** 한다(최종 목표는 자동 주문, 실주문 코드는 아직 없다). **주식 → 코인(업비트 원화) 전환 중** — [`docs/crypto-transition-plan.md`](docs/crypto-transition-plan.md).
시세는 백엔드 `/api/crypto/**`(업비트 공개 시세, 읽기 전용)를 거친다. 주식 시절 코드는 `archive/stock-trader` 브랜치에 보관했다.
안전 규칙은 [`trader/CLAUDE.md`](trader/CLAUDE.md) — 반드시 지킨다.

### 인프라 (Docker Compose)
```bash
# DB 시작 (MySQL:3306)
# 예전에는 Redis(pskhome-mem-1)도 함께 띄웠지만 쓰는 곳이 없어 내렸다.
# 서버에 남아 있던 컨테이너는 배포 스크립트의 --remove-orphans 가 정리한다.
cd server && docker compose -f docker-compose-db.yaml up -d

# 백엔드 시작 (GHCR 에서 이미지를 받아 기동, :8080)
cd server && docker compose -f docker-compose-be.yaml pull
cd server && docker compose -f docker-compose-be.yaml up -d

# 프론트엔드 시작 (GHCR 에서 이미지를 받아 기동, :5173)
cd server && docker compose -f docker-compose-fe.yaml pull
cd server && docker compose -f docker-compose-fe.yaml up -d
```
세 compose 파일 모두 `traefik`이라는 Docker 네트워크를 공유합니다.

### 이미지는 어디서 만들어지나

백엔드/프론트엔드는 stock 이미지에 산출물을 볼륨으로 물리는 방식이 아니라
**각자 dockerfile 로 이미지를 빌드**합니다 (Node 앱은 실행에 `node_modules` 가 필요).

빌드는 **GitHub Actions 에서 하고 GHCR(`ghcr.io/elfaka/pskhome-{be,fe}`) 로 푸시**합니다.
배포 서버는 `pull` 만 합니다.

> 예전에는 서버에서 직접 빌드했습니다. 그런데 MySQL·백엔드·프론트엔드가 한 대에
> 같이 떠 있는 상태에서 `tsc`/`next build` 가 메모리를 밀어내면 커널 OOM killer 가
> 빌드가 아니라 sshd 를 죽여, 배포가
> `wait: remote command exited without exit status or exit signal` 로 끊겼습니다.
> 빌드를 러너로 옮겨 서버의 빌드 부하를 없앴습니다.

이미지 태그는 `latest` 와 `sha-<커밋SHA>` 두 개가 올라갑니다.
배포는 SHA 태그로 고정해(`BE_TAG`/`FE_TAG`) 어떤 커밋이 떠 있는지 분명히 하고,
서버에서 수동으로 띄울 때는 `latest` 로 떨어집니다.

로컬에서 이미지를 확인하려면:

```bash
docker build -f backend/dockerfile -t pskhome-be backend
docker build -f frontend/dockerfile -t pskhome-fe frontend
```

---

## 아키텍처

### 백엔드 (`backend/src/`)

Express 5 + TypeScript(NodeNext ESM) 앱. 모듈:

- **`modules/jsonprettier/`** — `/api/json/**` 에 노출된 stateless JSON 포맷 서비스 (인증 불필요).
- **`modules/pspost/`** — Prisma 로 MySQL 에 저장되는 게시글 CRUD. 엔드포인트 `/api/posts/**` 는 공개.
  응답은 Spring Data `Page<T>` 형태를 그대로 유지한다 (`lib/page.ts`).
- **`modules/stocksim/`** — 주식 모의투자. 시세·호가·수급은 토스증권 Open API(`toss/tossClient.ts`, 조회 전용),
  재무 지표(PER·EPS·PBR 등)는 OpenDART(`dart/dartClient.ts`)에서 받는다. 규칙 기반 매수·매도 추천(`analysis.service.ts`),
  코스피·코스닥 지수와 자체 계산 공포·탐욕 지수(`market.service.ts`), 장중 수급 스냅샷·투자자별 순매수 상위(`investorFlow.service.ts`) 포함.
  매매는 서버에서 가상 체결해 포트폴리오를 express-session 에 둔다. `/api/stocksim/**` 는 공개.
  화면은 지금 종목 정보 페이지라 주문·계좌 UI 를 주석으로 보존해 두었다 (백엔드 매매 엔드포인트는 그대로).
  **토스 주문 API 는 실제 계좌에 체결되므로 호출하지 않는다.**
- **`modules/survey/`** — Google Forms/Drive 연동. `passport-google-oauth20` 세션 로그인.
  OAuth2 엔드포인트: `/api/oauth2/**`, `/api/login/oauth2/**`.
  로그인 성공 시 `APP_LOGIN_SUCCESS_REDIRECT` 로 리다이렉트.
- **`app.ts`** — 미들웨어/라우터 조립. **공개/인증 경계가 여기서 결정된다.**
  인증이 필요한 라우터만 `middleware/requireAuth.ts` 를 붙인다.
  공개: `/api/ping`, `/api/auth/me`, `/api/auth/logout`, `/api/json/**`, `/api/posts/**`, `/api/stocksim/**`, `/api/crypto/**`, OAuth2 flow.
  인증 필요: `/api/forms/**`.
  자동매매 로그인 필요(`requireTraderAuth`): `/api/trader/**` (단 `/api/trader/auth/{login,logout,me}` 는 공개).

**설정:** 프로파일 대신 `.env` + `config/env.ts`(zod 스키마) 하나로 관리한다.
시크릿은 전부 optional 이라, 없더라도 앱은 기동되고 해당 엔드포인트만 실패한다.

**세션:** `express-session` 기본 MemoryStore. 기존 Spring 백엔드도 spring-session-data-redis 가 없어
세션이 프로세스 메모리에 있었으므로 동작이 같다. 재배포하면 로그인 세션이 사라진다.

### 자동매매 (`trader/` + `/trader` 화면)

본인 전용. **사이트 메뉴·프로젝트 목록에 노출하지 않는다.** 저장소가 공개이므로 보호는 로그인으로 한다.
- `trader/` — Python 엔진 (코인 전환 중). 시세 → 전략 → 위험 관리 → 주문 게이트웨이 → Broker(PaperBroker). 운영 MySQL 의 전용 DB(코인 `trader_crypto`, 주식 시절 `trader` 는 보존) + 최소 권한 계정.
  운영 compose 는 `server/docker-compose-trader.yaml`(엔진만, 포트 없음, `server/trader.env`). 서버 배포는 수동(workflow_dispatch).
- 백엔드 `modules/trader` — `/api/trader/**` 본인 ID/비밀번호 + 2단계 인증(Google Authenticator, `TRADER_TOTP_SECRET`) 로그인 (Google 로그인과 별개).
- 프론트 `/trader` — 로그인 게이트 + 대시보드(상태 바·핵심 숫자·주간 판단·종목 차트·지표·낙폭·전략·보유/주문·활동 로그·리스크) + 설정. 화면 전체 폭을 쓴다.
  백엔드가 엔진 DB 를 `trader_web` 계정으로 조회하고, 화면 조작(긴급 정지·재개·전략 켜기/끄기·설정)은 `engine_state` 에 써서 엔진이 약 5초 안에 반영한다.
  수수료·한도·비중 한도 등 운영 설정은 DB(`engine_state` `settings`)가 원본이다. trader.env 는 접속·실행 정보만 (첫 기동 때 한 번 옮긴다).
  종목은 고정(TRADER_SYMBOLS). 동시 보유 종목 수 한도가 있다.
  위험이 커지는 조작은 2단계 인증 필수. `trader_web` 쓰기 권한은 `trader/db/grant_web_control.sql` (사용자가 실행).
- 엔진 판단 구조: 전략 판단 → 위험 관리 → 주문 게이트웨이. 코인 첫 주문 전략은 검증을 통과한 C2 시계열 모멘텀(주 1회) 예정 (`trader/CLAUDE.md`).

### 프론트엔드 (`frontend/src/`)

Next.js App Router SPA. 최상위 라우트 6개:
- `/`, `/about`, `/project`, `/pspost/**` → `app/(home)/`
- `/googleform/**` → `app/googleform/`
- `/jsonprettier` → `app/jsonprettier/`
- `/stocksim` → `app/stocksim/` (주식 모의투자. 증권사 WTS 형태, 이 화면만 전체 폭)
- `/wedding` → `app/wedding/` (모바일 청첩장. 백엔드 호출 없음, 사이트 테마와 분리)
- `/trader` → `app/trader/` (자동매매 본인 전용. 어디에도 링크하지 않음, noindex)

라우트 페이지는 얇게 유지하고 화면 구현은 `src/components/` 에 둔다.

개발 서버는 `next.config.ts` 의 `rewrites` 로 `/api` 를 `http://localhost:8080` 에 프록시한다.
프로덕션 빌드는 standalone Node 서버로 실행한다.

API 호출은 `src/api/` 폴더에 기능별로 구성(`pspost.ts`, `jsonPrettierApi.ts`, `stockSim.ts`, `client.ts`).
