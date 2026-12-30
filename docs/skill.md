# PskHome Project Overview

개인 포트폴리오 + 도구 모음 사이트. 백엔드(Express) + 프론트엔드(Next.js) 풀스택 프로젝트에 본인 전용 자동매매 엔진(Python, `trader/`)이 붙어 있다.

> 이 문서는 개요다. 작업 규칙·세부는 루트 [`CLAUDE.md`](../CLAUDE.md) 와 각 모듈 CLAUDE.md 가 원본이다.

## 기능 목록

| 기능 | URL | 설명 |
|------|-----|------|
| 홈/포트폴리오 | `/`, `/about`, `/project`, `/career` | 소개·프로젝트·경력 페이지 |
| PS 문제풀이 | `/pspost` | 알고리즘 문제풀이 조회(공개), 작성/수정/삭제(허용한 Google 계정만) |
| JSON Prettier | `/jsonprettier` | JSON 포맷/압축/키 정렬/ASCII 이스케이프 |
| Google 설문 분석 | `/googleform` | Google Forms 연동 설문 분석 |
| 주식 정보 | `/stocksim` | 토스증권 실시세·호가·수급·재무 지표·매매 신호 (주문·계좌 화면은 주석으로 보존) |
| 모바일 청첩장 | `/wedding` | 백엔드 호출 없음, 사이트 테마와 분리 |
| 자동매매 대시보드 | `/trader` | 본인 전용 (로그인 + 2단계 인증). 메뉴·프로젝트 목록에 노출하지 않음, noindex |

## 기술 스택

### 백엔드 (`backend/`)
| 기술 | 버전 | 용도 |
|------|------|------|
| Express | 5.x | HTTP 프레임워크 |
| TypeScript | 5.9 | 언어 (NodeNext ESM) |
| Node.js | 22 | 런타임 |
| Prisma + `@prisma/adapter-mariadb` | 7.x | MySQL ORM |
| express-session | - | 세션 (프로세스 메모리) |
| Passport (`passport-google-oauth20`) | - | Google OAuth2 로그인 |
| googleapis | - | Google Drive v3 / Forms v1 |
| zod | 4.x | 환경변수 검증 |
| Vitest + Supertest | - | 테스트 |

### 프론트엔드 (`frontend/`)
| 기술 | 버전 | 용도 |
|------|------|------|
| Next.js (App Router) | 16.x | 프레임워크/라우팅/빌드 |
| React | 19.x | UI |
| TypeScript | 5.9 | 언어 |
| Tailwind CSS | 4.x | 스타일링 |
| axios | 1.x | HTTP 클라이언트 |
| react-markdown | 10.x | PS 게시글 본문 렌더링 |
| lightweight-charts | 5.x | 주식·자동매매 차트 (지연 로딩) |
| motion | 13.x | 청첩장 애니메이션 |
| Vitest + MSW | - | 테스트 |

### 인프라 (`server/`)
- **MySQL** — PS Post 데이터 저장 (`ps_post` 테이블)
- **Docker Compose** — DB·백엔드·프론트엔드·자동매매 엔진을 파일별로 분리 운영
  (`docker-compose-{db,be,fe,trader}.yaml`, 이미지는 GHCR 에서 받아 기동. 서버에서 빌드하지 않는다)
- **GHCR** — `ghcr.io/elfaka/pskhome-{be,fe,trader}` — Actions 가 빌드해 푸시
- **GitHub Actions** — `be-cd.yaml`, `fe-cd.yaml`(main push 시 lint/test 게이트 → 이미지 빌드·푸시 → 서버 pull·기동),
  `trader-cd.yaml`(엔진 테스트·이미지. 서버 배포는 수동 실행 + `deploy` 체크)

## 로컬 개발 빠른 시작

```bash
# 1. 인프라 (MySQL:3306)
cd server && docker compose -f docker-compose-db.yaml up -d

# 2. 백엔드 (localhost:8080)  — .env 준비 필요 (.env.example 참고)
cd backend && npm install && npm run dev

# 3. 프론트엔드 (localhost:5173, /api → 8080 프록시)
cd frontend && npm install && npm run dev
```

## 백엔드 주요 파일 위치

```
backend/src/
├── index.ts                         # 진입점 (listen, graceful shutdown)
├── app.ts                           # createApp() — 공개/인증 경계가 여기서 결정됨
├── config/
│   ├── env.ts                       # zod 환경변수 스키마
│   ├── session.ts                   # express-session (MemoryStore)
│   └── passport.ts                  # Google OAuth2 전략, scope
├── middleware/
│   ├── requireAuth.ts               # 인증 게이트 (401 JSON)
│   ├── requirePostEditor.ts         # 게시글 쓰기 권한 (401 / 403)
│   └── errorHandler.ts              # 전역 에러 → JSON
├── lib/
│   ├── httpError.ts                 # 상태코드를 가진 예외
│   ├── page.ts                      # Spring Data Page 형태 헬퍼
│   ├── prisma.ts                    # Prisma client (지연 초기화)
│   └── ttlCache.ts                  # 만료 캐시 (만료 항목은 지운다)
└── modules/
    ├── ping/ping.router.ts
    ├── jsonprettier/                # router / service / types
    ├── pspost/                      # router / schema(입력 검증) / service / types
    ├── stocksim/                    # 주식 정보: 시세(toss/)·재무(dart/)·VIX(cboe/)·지표·추천·지수·공포탐욕·수급, 엔진용 과거 봉
    ├── trader/                      # 자동매매 대시보드: 본인 로그인·2단계 인증, 엔진 DB 조회, 화면 조작(engine_state)
    └── survey/                      # auth.router, forms.router,
                                     # forms.service, analyze.service, google/

backend/prisma/schema.prisma         # 기존 ps_post 테이블 매핑 (마이그레이션 생성 안 함)
backend/prisma.config.ts             # Prisma 7 접속 설정 (CLI 용)
backend/.env                         # 환경변수 (git 제외)
backend/.env.example                 # 템플릿
```

## 프론트엔드 주요 파일 위치

```
frontend/src/
├── app/                             # 파일 라우팅
│   ├── layout.tsx                   #   루트 레이아웃
│   ├── (home)/                      #   /, /about, /project, /pspost/**
│   ├── googleform/                  #   /googleform/**
│   ├── jsonprettier/                #   /jsonprettier
│   ├── stocksim/                    #   /stocksim (주식 정보)
│   ├── wedding/                     #   /wedding (모바일 청첩장)
│   └── trader/                      #   /trader (자동매매, 본인 전용)
├── api/
│   ├── client.ts                    # axios 인스턴스 (withCredentials)
│   ├── pspost.ts                    # PS Post API 함수
│   ├── jsonPrettierApi.ts           # JSON Prettier API 함수
│   ├── stockSim.ts                  # 주식 정보 API 함수
│   └── trader.ts                    # 자동매매 대시보드 API 함수
├── components/
│   ├── ui/                          # 디자인 프리미티브 (Button, Card, Field ...)
│   ├── theme/                       # 라이트/다크 테마
│   ├── layout/                      # SiteShell, SiteHeader, SiteFooter
│   ├── pspost/PostForm.tsx          # 작성/수정 공용 폼
│   ├── googleform/                  # GoogleFormShell, FormsList, Login, analyze/*
│   ├── stocksim/                    # StockSimulator 와 하위 패널
│   ├── wedding/                     # 청첩장 화면
│   └── trader/                      # 로그인 게이트·대시보드 (로그인 뒤 지연 로딩)
├── lib/
│   ├── errorMessage.ts              # 공용 에러 메시지 추출
│   ├── cn.ts                        # 조건부 클래스 합성
│   └── stocksim/ · trader/ · wedding/  # 화면별 계산·표기 헬퍼
└── test/
    ├── setup.ts                     # Vitest 전역 설정
    └── mocks/                       # MSW 서버 + 핸들러
```

## 환경 변수

### 백엔드 (`backend/.env`)

| 변수 | 기본값 | 용도 |
|------|--------|------|
| `NODE_ENV` | `development` | `production` 이면 세션 쿠키에 secure 플래그 |
| `PORT` | `8080` | |
| `DATABASE_URL` | (없음) | `mysql://user:pass@host:3306/page` |
| `SESSION_SECRET` | 개발용 기본값 | 운영에서는 반드시 지정 |
| `SESSION_COOKIE_NAME` | `psk.sid` | |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | (없음) | 없으면 로그인 경로만 503 |
| `GOOGLE_CALLBACK_URL` | `http://localhost:8080/api/login/oauth2/code/google` | Console 등록값과 일치 필요 |
| `APP_LOGIN_SUCCESS_REDIRECT` | `http://localhost:5173/googleform/forms` | |
| `PSPOST_ADMIN_EMAILS` | (없음) | 게시글 쓰기를 허용할 Google 계정 (쉼표 구분). 없으면 아무도 쓸 수 없다 |
| `TOSS_CLIENT_ID` / `TOSS_CLIENT_SECRET` | (없음) | 토스증권 Open API (모의투자 시세). 호출 IP 를 WTS 허용 IP 에 등록 |
| `DART_API_KEY` | (없음) | OpenDART (모의투자 재무 지표 PER·EPS·PBR 등) |
| `TRADER_ADMIN_USERNAME` / `TRADER_ADMIN_PASSWORD_HASH` / `TRADER_TOTP_SECRET` | (없음) | `/trader` 본인 로그인·2단계 인증 |
| `TRADER_DATABASE_URL` | (없음) | 자동매매 엔진 DB (`trader_web` 계정, 대시보드 조회·화면 조작) |

자동매매 엔진의 설정은 `trader/.env`(개발)·`server/trader.env`(운영) — [`trader/README.md`](../trader/README.md).

### 프론트엔드

| 변수 | 기본값 | 용도 |
|------|--------|------|
| `API_PROXY_TARGET` | 개발 시 `http://localhost:8080` | dev 서버의 `/api` 프록시 대상 |

### 배포 (GitHub Secrets)

`SSH_HOST_NAME`, `SSH_USER_NAME`, `SSH_PRIVATE_KEY`, `SSH_PORT`,
`MYSQL_ROOT_PASSWORD`, `SESSION_SECRET`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`,
`PSPOST_ADMIN_EMAILS`, `TOSS_CLIENT_ID`, `TOSS_CLIENT_SECRET`, `DART_API_KEY`,
`TRADER_ADMIN_USERNAME`, `TRADER_ADMIN_PASSWORD_HASH`, `TRADER_TOTP_SECRET`, `TRADER_WEB_DB_PASSWORD`

## 테스트 실행

```bash
# 백엔드 (외부 의존 없음 — MySQL/Google 불필요)
cd backend && npm test

# 프론트엔드 (MSW 목 서버, 실제 서버 불필요)
cd frontend && npm run test

# 자동매매 엔진 (MySQL 테스트는 로컬 컨테이너 또는 CI)
cd trader && uv run pytest -q
```

## 보안 엔드포인트 정책

- **공개 (인증 불필요):** `/api/ping`, `/api/auth/me`, `/api/auth/logout`,
  `/api/json/**`, `GET /api/posts/**`, `/api/stocksim/**`, `/api/oauth2/**`, `/api/login/oauth2/**`
- **게시글 쓰기 권한 필요:** `POST·PUT·DELETE /api/posts/**` (`requirePostEditor`, `PSPOST_ADMIN_EMAILS`)
- **인증 필요:** `/api/forms/**` (Google OAuth2 세션)
- **자동매매 로그인 필요:** `/api/trader/**` (`requireTraderAuth`, Google 로그인과 별개. `/api/trader/auth/{login,logout,me}` 는 공개)
- **미인증 응답:** 302 리다이렉트가 아니라 401 JSON

## 배포

```bash
# 로컬 검증
cd backend && npm run lint && npm test && npm run build
cd frontend && npm run lint && npm run test && npm run build

# 배포 (main 브랜치 push 시 GitHub Actions 자동 실행)
# be-cd.yaml → lint/test/build 게이트 → 이미지 빌드·GHCR 푸시 → 서버에서 pull + 기동
# fe-cd.yaml → 동일
# trader-cd.yaml → 엔진 테스트·이미지 푸시. 서버 배포는 Actions 수동 실행(deploy 체크)
```

## Claude Code 상세 가이드

- 백엔드 개발: [`backend/CLAUDE.md`](../backend/CLAUDE.md)
- 프론트엔드 개발: [`frontend/CLAUDE.md`](../frontend/CLAUDE.md)
- 자동매매 엔진: [`trader/CLAUDE.md`](../trader/CLAUDE.md)
