# Frontend CLAUDE.md

Next.js (App Router) + TypeScript 프론트엔드 개발 가이드.
루트 [`CLAUDE.md`](../CLAUDE.md)의 명령어와 함께 참고할 것.

## 스택

| 기술 | 용도 |
|------|------|
| Next.js 16 (App Router) | 프레임워크 / 라우팅 / 빌드 |
| React 19 | UI |
| TypeScript | 언어 |
| Tailwind CSS 4 (`@tailwindcss/postcss`) | 스타일링 |
| `@tailwindcss/typography` | 마크다운(prose) 본문 스타일 |
| axios | HTTP 클라이언트 |
| react-markdown | PS 게시글 본문 렌더링 |
| motion (`motion/react`) | 청첩장 인트로·스크롤 애니메이션 (`/wedding` 에서만 import) |
| lightweight-charts (TradingView) | 캔들 차트 (`/stocksim`·`/trader` 에서만, `next/dynamic` 으로 브라우저에서만 로드) |
| Vitest + MSW + Testing Library | 테스트 |

> 이 프로젝트는 **클라이언트 중심**이다. 데이터는 서버 컴포넌트가 아니라
> 브라우저에서 axios 로 `/api/**` 를 호출해 가져온다.
> 백엔드 세션 쿠키(`withCredentials`)에 의존하기 때문이다.

## 라우트 구조

```
src/app/
├── layout.tsx                                   # 루트 레이아웃 (html/body, globals.css)
├── (home)/                                      # 라우트 그룹 — URL 에는 나타나지 않음
│   ├── layout.tsx                               #   SiteShell (헤더 + 본문 + 푸터)
│   ├── page.tsx                                 # /
│   ├── about/page.tsx                           # /about
│   ├── career/page.tsx                          # /career
│   ├── project/page.tsx                         # /project
│   └── pspost/
│       ├── page.tsx                             # /pspost        (목록)
│       ├── new/page.tsx                         # /pspost/new    (작성)
│       └── [id]/
│           ├── page.tsx                         # /pspost/:id      (상세)
│           └── edit/page.tsx                    # /pspost/:id/edit (수정)
├── googleform/
│   ├── layout.tsx                               # metadata + GoogleFormShell
│   ├── page.tsx                                 # /googleform (로그인 여부로 분기)
│   ├── login/page.tsx                           # /googleform/login
│   ├── forms/page.tsx                           # /googleform/forms
│   ├── forms/[formId]/analyze/page.tsx          # /googleform/forms/:formId/analyze
│   └── [...slug]/page.tsx                       # 그 외 → /googleform 으로 리다이렉트
├── jsonprettier/
│   ├── layout.tsx                               # metadata
│   ├── page.tsx                                 # /jsonprettier
│   └── [...slug]/page.tsx                       # 그 외 → /jsonprettier 로 리다이렉트
├── stocksim/                                    # 주식 모의투자 (layout: metadata + SiteShell)
│   ├── page.tsx                                 # /stocksim
│   └── [...slug]/page.tsx                       # 그 외 → /stocksim 으로 리다이렉트
├── wedding/                                     # 모바일 청첩장 — SiteShell 없음, 사이트 테마와 분리
│   ├── layout.tsx                               # metadata(noindex), 폰트, .wedding-root
│   ├── page.tsx                                 # /wedding
│   └── [...slug]/page.tsx                       # 그 외 → /wedding 으로 리다이렉트
└── trader/                                      # 자동매매 — 본인 전용. 어디에도 링크하지 않는다
    ├── layout.tsx                               # metadata(noindex, 제목 "로그인")
    ├── page.tsx                                 # /trader (TraderGate: 로그인(+인증 코드) → 대시보드)
    └── [...slug]/page.tsx                       # 그 외 → /trader 로 리다이렉트
```

### 예외: `/trader` (자동매매, 본인 전용)

- **사이트 메뉴·`/project`·`ProjectFlyout`·`data/projects.ts` 에 넣지 않는다.** SiteShell 도 쓰지 않는다.
- 보호는 백엔드(`/api/trader/**` 의 `requireTraderAuth`)가 한다. 화면은 `/api/trader/auth/me` 결과로
  로그인 양식 / 내용 중 무엇을 그릴지만 정한다. 데이터 API 를 붙일 때도 백엔드에서 막혀 있어야 한다.
- 검색 차단은 `layout.tsx` 의 `robots` 메타 + `next.config.ts` 의 `X-Robots-Tag` 헤더 두 겹이다.
- Google 로그인(`/api/auth/me`)과 별개다. 로그인하면 `TraderDashboard` 를 보여준다. 2단계 인증이 켜져 있으면(`totpRequired`) 로그인에 인증 코드 칸이 나온다.
  `TraderDashboard` 는 `TraderGate` 가 `next/dynamic`(ssr: false)으로 불러온다 — 패널·그래프·설정 코드는 로그인한 뒤에만 받는다.
  `TraderGate` 에 대시보드 부품을 정적으로 import 하지 않는다 (로그인 화면 번들에 다시 들어간다). 테스트는 `findBy…` 로 기다린다.
- 화면 구성(`components/trader/`): `StatusBar`(실행/중지·모의·시세·DB·갱신·긴급 정지/재개) → 알림 줄 → 탭(개요·전략·보유·주문·판단·성과·활동 로그·설정, 주소 `#해시`).
  lg 이상은 왼쪽 메뉴, 좁으면 위쪽 탭. 공용 조각은 `ui.tsx`(Section·DataTable·Kpi·StatusDot·Gauge·Switch·Modal).
  모달은 `createPortal` 로 body 에 띄운다 — 상단 바처럼 `backdrop-filter` 가 있는 조상 안에서는 fixed 가 잘린다.
- **화면 폭 제한이 없다** (`/stocksim` 처럼 전체 폭). 개요는 열이 화면 폭에 따라 늘어난다 (lg 2 · xl 3 · 2xl 4, `grid-flow-row-dense`).
  카드를 더하면 1440·1920·375 폭에서 빈칸·가로 넘침이 없는지 본다.
- 그래프·지표는 `charts.tsx`: 종목 차트(`TraderCandleChart` — canvas, `next/dynamic`, 테스트는 `vi.mock("./TraderCandleChart")`),
  종목 지표 카드, 점수 항목, 점수 추이(쌓은 영역 + 합계 + 기준선 80/65/30), 평가금액·낙폭, 오늘 통계 줄, 막힌 주문 사유, 신호 성과 막대.
  SVG 그래프는 짚으면(마우스·←/→) 값 상자(`role="status"`)를 띄운다. 축은 하나만 쓴다 (평가금액과 낙폭은 그래프를 나눈다).
  number 는 픽셀 좌표에만 쓰고, 지표 구간 판단(RSI 70 등)은 `cmpDec`(문자열 비교)로 한다.
- 요약 그래프 부품은 `viz.tsx`(도넛·링·건수 막대(쌓은·묶음)·0 기준 위아래 막대·작은 추이선·값 상자), 그것으로 만든 카드는 `insights.tsx`:
  개요(자산 구성·거래 결과·오늘 비용 구성 도넛, 전략별 오늘 활동 막대, 총자산 카드 추이선), 판단·성과(신호 분포·위험 관리 결과 도넛, 시간대별 판단 막대,
  신호 성과 = 기간별 평균 수익률 막대(비용 전, 규칙대로 제외) + 승률 링), 활동 로그(수준 숫자·종류 도넛 — 누르면 거르기, 시간대별 활동 막대).
  도넛은 조각 5개 이하(넘으면 "그 밖" 하나로 묶는다)이고 가운데에 합계, 짚으면 그 조각(`role="status"`), 옆 범례에 이름·값·비중을 늘 보인다.
  순위를 비교해야 하는 것(막힌 주문 사유 등)은 막대로 둔다. 금액 합은 `sumDec`(문자열), number 는 각도·픽셀·비중에만.
- 범주 색은 `series-1~5` 토큰이다 (`globals.css`, 라이트·다크 각각 색약 구분을 검증한 순서 — 파랑·주황·청록·노랑·자홍). 점수 구성(가격·맥락·이슈)은 1~3.
  라이트에서 3·4·5번은 바탕 대비 3:1 미만이라 범례에 이름·값을 같이 보인다. 상승·하락·상태색과 섞어 쓰지 않는다 (활동 수준은 상태색).
  같은 것은 같은 색 — 신호(매수·매도·청산·보유·관망), 활동 종류, 보유 종목(코드 순)은 색이 고정이다.
- 종목 차트의 지표선(VWAP·SMA20)은 엔진이 1분봉 판단 때 기록한 값이다 — 5분봉에서도 1분봉 기준 값을 구간 마지막 값으로 그린다.
- 위험이 커지는 조작(재개·전략 켜기·설정 변경)은 `stepUp.tsx` 의 `guarded()` 로 감싼다. 서버가 403 `STEP_UP_REQUIRED` 를 주면 코드를 묻고 한 번 다시 시도한다.
  긴급 정지·전략 끄기는 감싸지 않는다. 상태 조회가 401 이면 `onSessionExpired` 로 로그인 화면으로 돌아간다 (재배포로 세션이 사라질 때).
- 설정 항목 설명(올리면·내리면)은 `lib/trader/settingsMeta.ts` 한 곳. 키 목록은 백엔드 `TUNABLE_RULES`·엔진 `TUNABLE` 과 같아야 한다.
  운영 설정은 DB 가 원본이다 (`status.settings.values` = 저장된 값, `effective` = 엔진 적용값). 저장은 바꾼 항목만 보내고(시각 끔은 null),
  "직전 설정으로 되돌리기"는 `previousVersion` 이 있을 때만 보인다. `ready=false`(엔진이 아직 옮기기 전)면 입력을 막는다.
- **한글 이름·설명은 `lib/trader/labels.ts` 한 곳**: 전략(`STRATEGY_META` — 이름·요약·설명, `strategyLabel`), 신호, 위험 관리 결과·거부 코드, 점수 항목,
  활동 종류, 이동평균 교차의 영문 사유 번역(`reasonKo`). 엔진 코드(영문)는 그대로 두고 화면에서만 바꾼다. 새 전략·거부 코드가 생기면 여기에 넣는다.
- 종목 이름은 `names.tsx`(`SymbolNamesProvider`·`SymbolText`) — 대시보드가 오늘의 종목에서 채운다. 이름을 모르면 코드만.
- 활동 로그: 위에 요약(수준·종류·시간대), 아래 날짜별 타임라인(세로선 위 수준 점) — 종류 배지·한글 제목·자세한 내용·설정 변경(설정 이름·단위, `formatSettingValue`)·조작한 사람.
  같은 `groupKey` 가 연달아 나오면 한 줄로 묶는다(1분마다 쌓이는 위험 관리 거부). 수준·종류로 거르고 묶기를 끌 수 있다.
- 판단 기록: 위에 요약(아래 목록 기준 — 거르기를 바꾸면 같이 바뀐다), 표는 시각·종목·전략·신호·점수(가격·맥락·이슈 막대)·위험 관리(결과+거부 사유)·진입/손절/목표·판단 사유,
  "자세히"로 점수 항목·이동평균·무효 조건. 신호 성과는 기간(전체·최근 20·5거래일, `?days=`) + 전략·신호별 카드: 매수는 규칙대로 행(1분봉·15분봉)마다, 없으면 30분 뒤로 한 줄 판정
  (미리 정한 기준 `performanceVerdict` — 30건·15거래일 미만 표본 부족 · 비용 뒤 마이너스 · 플러스지만 기준 미달(t<2) · 기준 통과(검토 대상), t 는 날짜 묶음 `dayTStat`),
  기간별 숫자 표(건수·거래일·총수익·순수익·기준선 대비·t값(날짜, 칸 제목에 신호 단위 t)·비용 뒤 승률·최악 — 규칙대로는 이미 비용 뒤라 총수익 칸이 빈다, 매도·청산은 비용 없음), 평균 수익률 막대·승률 링(짚으면 최대 유리/불리·건수).
  그 아래 "비용 실측"(`measures.tsx` `CostSection`, 신호 성과와 같은 기간): 전략별 매수 신호 순간 실제 호가 비용(반 스프레드·호가 소진 평균/최악 bp, 설정보다 비싼 비율, 1호가로 체결 비율, 호가 나이)과
  설정 슬리피지 비교. 설정보다 비싼 칸은 경고색. 호가 기록 전 신호는 "(+N)" — 체결 기록 호가로 스프레드만 계산한 수.
- 개요의 "오늘의 종목"(`UniverseStrip`)은 `status.universe` — 종목을 누르면 종목 차트가 그 종목으로 바뀐다. 순매수 금액은 `shiftLeft` 로 억 단위(문자열 연산).
  차트 종목은 엔진이 지금 보는 종목(`universe.watching`)이고, 5개 이상이면 드롭다운이다.
- 전략 탭 아래 "변동성 타깃 (그림자)"(`voltarget.tsx`)는 `status.voltarget` — 코스피200 ETF 비중 규칙 요약, 지금·목표 비중·20일/1년 평균 변동성·데이터 기준일,
  조정 예정 줄(`pending`), 그림자 가치 vs ETF 단순 보유 선 그래프 + 비중 계단 그래프(축은 그래프마다 하나, 같은 짚기), 구간 표(참고 / 그림자 기록), 최근 조정 8개.
  그림자 시작일(`started`) 전은 회색 바탕 + "참고: 이미 본 기간" 표시선이다 — 검증에서 이미 본 기간이라 판단 근거가 아니다.
  수익률은 가치 − 1 을 `sumDec` 로 만든다. 상태를 받기 전은 "불러오는 중", `null` 이면 엔진의 첫 기록(평일 20:30 이후)을 기다린다는 빈 상태.
- 그 아래 "종목 선정 효과"·"시장 폭 신호 (그림자)"(`measures.tsx`)는 `status.universePerf`·`status.breadth` — 측정 숫자(기록한 날·평균 초과·날짜 t·이긴 날, 최근 과매도 비율·신호 수·아무 날 5·40일 평균)와
  최근 10일 / 신호일별 5·40거래일 뒤 순수익 표. 빈 상태 문구는 voltarget 과 같은 방식(엔진 첫 기록 시각).
- **숫자는 백엔드가 준 Decimal 문자열을 그대로 포맷한다** (`lib/trader/decimal.ts` — 반올림·천 단위·퍼센트 이동 모두 문자열 연산).
  `Number()` 로 바꿔 계산하지 않는다. 상승 빨강 / 하락 파랑은 stocksim 의 `TONE_TEXT` 를 쓴다.
- 표는 카드 안에서 가로 스크롤한다. 그리드 안 카드는 `min-w-0` 이어야 좁은 화면에서 페이지가 옆으로 넘치지 않는다.
- 화면에서 주문은 내지 않는다. 엔진 조작은 긴급 정지·재개·전략 켜기/끄기·설정 변경뿐이다 (보호는 서버가 한다).

**라우트 페이지는 얇게 유지한다.** 실제 화면 구현은 `src/components/` 에 두고
페이지는 조립만 한다. (`/pspost/new` 와 `/pspost/[id]/edit` 가 같은 `PostForm` 을 공유하는 이유)

## 디렉터리

```
src/
├── app/          # 라우트 (파일 라우팅)
├── api/          # 백엔드 호출 함수 + 응답 타입
├── components/   # 화면 구현체
│   ├── ui/       # 디자인 프리미티브 (Button, Card, Field, Badge ...)
│   ├── theme/    # 라이트/다크 테마 (ThemeScript, themeStore, ThemeToggle)
│   ├── layout/   # SiteShell, SiteHeader, SiteFooter, ProjectFlyout, nav.ts
│   ├── pspost/      (PostForm, usePostAuth, PostAuthControls)
│   ├── googleform/  (GoogleFormShell, FormsList, Login, analyze/*)
│   ├── stocksim/    (StockSimulator 레이아웃, CandleChart/ChartPanel, OrderbookPanel, OrderPanel, AnalysisPanel ...)
│   └── wedding/     (WeddingInvitation, introMachine, scene/* 첫 화면, sections/*, ui/*)
├── data/         # 화면이 공유하는 정적 데이터 (projects.ts, profile.ts, wedding.ts)
├── lib/          # 공용 유틸 (errorMessage, cn, chartTime 등) — lib/wedding/ 은 청첩장 전용 순수 로직
└── test/         # Vitest 셋업 + MSW 목
```

경로 별칭은 `@/*` → `src/*` 이다. (`import { api } from "@/api/client"`)

## 디자인 시스템

**화면에서 Tailwind 원색(`zinc-200`, `gray-50`)이나 hex 를 직접 쓰지 않는다.**
`src/app/globals.css` 가 시맨틱 토큰을 정의하고, 화면은 그 유틸리티만 쓴다.

| 종류 | 유틸리티 |
|------|----------|
| 표면 | `bg-bg`, `bg-surface`, `bg-surface-2`, `bg-surface-hover` |
| 경계 | `border-line`, `border-line-strong`, 구분선은 `bg-line` |
| 텍스트 | `text-fg`, `text-fg-muted`, `text-fg-subtle` |
| 강조 | `bg-accent`, `text-accent-fg`, `bg-accent-soft`, `text-accent-soft-fg` |
| 상태 | `success` / `warning` / `danger` / `info` (+ `-soft`, `-soft-fg`) |
| 라운드 | `rounded-control`(버튼·인풋), `rounded-card`, `rounded-panel` |
| 그림자 | `shadow-card`, `shadow-raised`, `shadow-overlay` |

모든 조합은 라이트/다크 양쪽에서 WCAG AA(4.5:1)를 넘도록 값을 골라 두었다.
토큰 색을 바꿀 때는 명암비를 함께 확인할 것.

**다크모드**는 `[data-theme]` 속성 기반이다 (`@custom-variant dark`).
`ThemeScript` 가 첫 페인트 전에 동기적으로 속성을 심어 플래시를 막고,
상태는 `themeStore` + `useSyncExternalStore` 로 구독한다.
`prefers-color-scheme` 만 쓰면 사용자 토글을 표현할 수 없어서 이 구조다.

### 예외: `/stocksim` (주식 모의투자)

- 이 화면만 `Container size="full"` 로 양옆 여백 없이 전체 폭을 쓴다 (증권사 WTS 형태).
  상단 바(고정)의 탭으로 화면을 나눈다: 매매 · 투자 지표 · 투자자 동향 · 시장. 탭은 주소 `?tab=` 에 남는다
  (`lib/stocksim/useTab.ts`, `history.pushState` 의 state 는 null 로 넘겨야 Next 라우터와 주소가 맞는다).
  종목 선택 줄(시세·검색·관심 칩)은 종목 탭(매매·투자 지표·투자자 동향)에서만 보인다.
  기본 탭(매매)이 아닌 탭의 화면(투자 지표·재무·오늘 수급·투자자 동향·순위·시장)은 `StockSimulator.tsx` 에서 `next/dynamic` 으로 그 탭을 열 때 받는다.
  매매 탭은 lg 이상 2열(시세 요약·차트·매매 신호 │ 호가·체결), 좁으면 "차트·신호 / 호가·체결" 하위 탭.
- **모의투자(주문·계좌)는 주석으로 보존 중이다.** 이 화면은 종목 정보를 한눈에 판단하는 페이지로 바뀌었다.
  주문 패널, 계좌 탭, 상단 계좌 요약, 포트폴리오 폴링, 관심 줄 보유 칩, 호가 클릭 → 주문은 `StockSimulator.tsx` 의 `모의투자 —` 주석에 있다.
  되살릴 때는 그 주석, `useTab.ts` 의 `"account"`, `StockSimulator.test.tsx` 의 주석 블록을 같이 푼다.
  `OrderPanel.tsx`·`PortfolioSections.tsx`·주문/포트폴리오 API 함수는 파일 그대로 있다. 호가는 `onPickSide` 를 안 주면 보기만 한다.
  상단 바는 사이트 헤더(h-14 + 테두리 1px) 바로 밑에 고정한다(`top-[calc(3.5rem+1px)]`). 헤더 높이를 바꾸면 같이 바꾼다.
- 용어 설명은 `lib/stocksim/glossary.ts` 한 곳에 둔다. 지표 이름 옆 ⓘ(`components/stocksim/Glossary.tsx`)와 탭 아래 전체 용어 설명이 같이 쓴다.
  지표 이름을 바꾸면 용어집 키(또는 ALIASES)도 함께 바꾼다. 매매 신호 항목 상세(설명·계산값·점수 기준)는 백엔드 분석 응답에서 온다.
- "오늘 수급" 카드(`TodayFlowCard`): 투자자 동향 탭 맨 위에만 둔다 (국내 종목만). 매매 탭은 매매 신호의 수급 항목으로 보고,
  수급 조회가 토스 한도를 덜 쓰도록 매매 탭에는 넣지 않는다.
  외국인·기관 둘 다 순매수면 쌍끌이 매수, 둘 다 순매도면 쌍끌이 매도, 아니면 엇갈림. 방향은 마지막 두 장중 기록 비교(`flowTrend.ts`).
- 투자자 동향 탭: 왼쪽은 선택 종목(오늘 장중 수급 · 일별 누적 순매수 · 일별 순매수), 오른쪽(xl 이상, 좁으면 아래)은 투자자별 순매수·순매도 상위 종목이다.
  "계속 늘고 있는지 / 어디서 꺾였는지" 판단은 `lib/stocksim/flowTrend.ts` 한 곳에 있다. 순위의 종목을 누르면 그 종목으로 바뀐다.
- 시장 탭의 VIX 는 Cboe 일별 기록만 있어 `ChartPanel dailyOnly` 로 일·주·월봉만 보여주고, 거래량이 0 인 차트는 거래량 버튼·패널을 뺀다.
- 국내 증권 관례대로 **상승 빨강(`danger`) / 하락 파랑(`info`)** 이다. `lib/stocksim/format.ts` 의 `TONE_TEXT` 를 쓴다.
- 차트(`CandleChart`)는 canvas 라 클래스를 못 쓴다 — CSS 토큰 값을 읽어 색을 정하고, 테마가 바뀌면 다시 그린다.
  시간은 KST 로 보이도록 9시간을 더해 넘긴다 (lightweight-charts 는 UTC 로 표시). 분봉 변환은 `lib/chartTime.ts` 의 `toKstChartTime` 하나를
  `/stocksim`(`CandleChart`)·`/trader`(`TraderCandleChart`) 가 같이 쓴다. 일봉 이상은 `CandleChart` 의 `toChartTime` 이 KST 날짜 자정으로 맞춘다.
  jsdom 에는 canvas 가 없으므로 테스트에서는 `vi.mock("./CandleChart")` 로 바꾼다.
- 시세는 REST 폴링이다 (`lib/stocksim/usePolling.ts`, 탭이 보일 때만). 관심종목은 localStorage (`lib/stocksim/watchlist.ts`).
- `cn` 은 클래스 충돌을 병합하지 않는다. 색이 바뀌는 텍스트는 기본 색(`text-fg`)을 빼고 넣어야 한다.

### 예외: `/wedding` (모바일 청첩장)

청첩장은 사이트 톤과 무관한 별도 팔레트(세이지·아이보리)를 쓰고 **다크 테마를 따르지 않는다.**

- 토큰은 `globals.css` 6번 구획의 `wd-*` (`bg-wd-ivory`, `text-wd-ink`, `bg-wd-sage-deep` ...).
  값은 `.wedding-root` 안에서만 정의되므로 다른 화면에서 쓰면 효과가 없다.
- `wd-sage` 는 흰 글씨와 3.8:1 이라 **장식 전용**이다. 텍스트·버튼 배경은 `wd-sage-deep`.
- 콘텐츠는 `src/data/wedding.ts` 한 곳에서 바꾼다. 옵셔널 필드가 비면 해당 요소는 렌더되지 않는다.
  날짜·시각 형식이 틀리면 빌드(프리렌더)에서 에러로 멈춘다.
- 뷰포트 분기는 픽셀 폭이 아니라 **화면비** 기준이다 (폴더블 대응).

  | variant | 조건 | 대상 |
  |---|---|---|
  | `wd-cover` | 폭 < 560, 폭/높이 ≥ 0.6, 높이 > 500 | Galaxy Z Fold8 커버(10:16), iPhone Duo 커버(14.5:10) |
  | `wd-unfolded` | 폭 ≥ 560, 폭/높이 ≥ 0.6, 높이 > 500 | 폴더블 메인(4:3, 14.2:10), 태블릿, 데스크톱 |

  섹션 내부 2단은 뷰포트가 아니라 컨테이너 쿼리(`@container` + `@[34rem]:`)로 나눈다.
  2단 거터가 화면 중앙에 오므로 폴더블 메인 화면의 접힘선에 글자가 걸리지 않는다.
- `@container` 요소는 fixed 자식의 기준이 된다. 토스트·인트로 같은 fixed 요소는 컨테이너 밖에 둔다.
- motion(13.x) 에서 확인한 두 가지:
  - `style` 로 넘긴 zIndex 는 재렌더 때 갱신되지 않는다. 단계에 따라 바뀌는 값은 `className` 으로 준다.
  - `initial={false}` 인 요소의 `animate` 가 `undefined` 에서 값으로 바뀌면 첫 값이 적용되지 않는다.
    측정값에 의존하는 요소는 측정이 끝난 뒤에 마운트한다.
- 첫 화면 = 열린 봉투 한 장면(`components/wedding/scene/`, Studio Gwyn "Envelope 06" 구성).
  - 단계: `sealed → opening → rising → blooming → done`. 봉투는 움직이지 않고, 봉인 문구 자리에 카드가 올라오고 부케가 핀다.
  - 장면은 2:3 고정 비율(`.wd-stage`, `@container`)이고 좌표는 100 × 150 단위다(`scene/geometry.ts`). HTML 요소와 SVG 꽃이 같은 좌표를 쓴다.
    층(뒤→앞): 봉투 뒤판 · 덮개 · 사진 · `BouquetBack` · 카드 · `BouquetMid` · 앞주머니 · `BouquetFront` · LP.
  - 장면 안 글자 크기는 `cqw` 기준이라 그림 전체가 같은 비율로 줄고 늘어난다. 장면은 300px 밑으로 줄이지 않는다.
    카드(`SceneCard`)는 그 자체가 컨테이너라 카드 글자는 카드 폭 기준이다 — `CARD.w` 를 바꾸면 글자도 같이 커진다.
  - 카드는 왼쪽 사진과 균형을 맞추려 봉투 가운데보다 오른쪽에 있다(`geometry.ts` 의 `CARD`).
    카드 뒤 꽃다발은 옛 카드 자리 기준 좌표로 그려 두고 `BOUQUET_TRANSFORM` 이 카드를 따라 옮기고 키운다.
    카드를 옮기면 마지막 글자 줄(예식장)이 앞주머니 V 에 가리지 않는지 확인한다. 오른쪽으로 갈수록 V 가 높아진다.
  - 봉인 상태에서 카드가 봉투 밖으로 비치지 않도록 카드 층은 봉투 테두리보다 안쪽에서 자른다(`CARD_CLIP`).
    높이가 낮은 가로 폰에서 장면이 한 화면을 넘으면 봉인 중에도 스크롤을 잠그지 않는다.
  - 생화는 `scene/flora.tsx` 에 있다.
    - 장미·칼라는 실제 꽃 사진이다(`public/wedding/flowers/*.webp`, 위키미디어 공용 CC BY-SA 3.0 / CC BY 3.0 원본의 배경 제거·크기 조정본).
      라이선스상 저작자 표시가 필요하므로 `PHOTO_CREDITS` 를 클로징에 표시한다. 사진을 바꾸거나 추가하면 여기도 함께 고친다.
    - 수국·아스틸베·아마란서스·안개꽃·잎은 SVG 원형이고, 색은 `PALETTE` 에서 바꾼다.
    - 칼라 꽃 머리가 장면 윗변 위로 솟기 때문에 `.wd-stage` 가 그만큼 위 여백을 둔다.
    작은 꽃이 모인 꽃은 시드 난수라 결정적이다(서버/클라이언트 동일).
  - 봉투는 벨벳 재질이다. SVG 필터(고운 노이즈 → 잔털 결, 저주파 노이즈 반사광 → 은은한 광택, 가장자리 안쪽 밝은 띠 → 벨벳 테 빛)를
    봉투 조각마다 따로 건다. 앞주머니는 양옆 날개 위에 아랫날개가 겹친 세 면이고, 면마다 음영과 접촉 그림자를 줘 입체로 보인다.
    색은 `--wd-velvet` / `--wd-velvet-inner`.
  - JS 가 없으면 `.wd-sealed-only` 를 숨기고 `.wd-reveal` 의 초기 상태를 풀어 열린 장면을 보여준다(`app/wedding/layout.tsx`).
- 종이 질감은 `.wd-paper-texture`(흰 종이), `.wd-colored-paper`(색지)다. 노이즈는 SVG feTurbulence data URI 라서 이미지 파일이 없다.
- 배경음악: `lib/wedding/musicBox.ts` 가 Web Audio 로 오르골을 합성한다 (음원 파일 없음. 악보는 `musicLoop.ts`).
  - 봉투를 터치할 때 같은 이벤트 안에서 `useMusicBox().start()` 를 불러 음악이 시작된다(`EnvelopeScene` 의 `handleOpen`).
    브라우저 자동재생 정책상 AudioContext 생성·resume 은 사용자 터치 이벤트 안에서 동기적으로 시작돼야 한다. 진입만으로는 재생하지 않는다.
  - LP 는 멈춤/재생 토글이다. Web Audio 를 못 쓰면 LP 만 돈다.
  - 실제 음원으로 바꿀 때는 `useMusicBox` 의 재생 엔진만 교체하면 된다.
- PowerShell 로 한글이 든 소스를 고칠 때는 `[IO.File]::ReadAllText(path, [Text.Encoding]::UTF8)` 처럼 인코딩을 명시한다.
  `Get-Content -Raw` 는 CP949 로 읽어 주석이 깨진다.

**프리미티브**(`components/ui/`)를 먼저 찾아보고 없을 때만 새로 만든다.
버튼·카드는 `next/link` 에도 붙일 수 있도록 클래스 함수도 함께 노출한다.

```tsx
import Button, { buttonClass } from "@/components/ui/Button";

<Button variant="primary" onClick={save}>저장</Button>
<Link href="/pspost/new" className={buttonClass({ variant: "primary" })}>새 글</Link>
```

마크다운 본문에는 `prose prose-app` 을 쓴다.
`prose-app` 이 typography 플러그인 색을 테마 토큰으로 덮는다.

## API 클라이언트 패턴

**HTTP 클라이언트:** `src/api/client.ts` — axios instance, `baseURL: ""`, `withCredentials: true`

새 API 함수 추가 시:
1. `src/api/` 에 기능별 파일 생성 (예: `src/api/newfeature.ts`)
2. `client` 를 import 해 axios 인스턴스 사용
3. 타입을 파일 내에 정의

```typescript
import { api } from "./client";

export type MyData = { id: number; name: string };

export async function fetchData(id: number) {
  const { data } = await api.get<MyData>(`/api/myfeature/${id}`);
  return data;
}
```

**기존 API 파일:**
- `src/api/pspost.ts` — PS 게시글 CRUD (`listPosts`, `getPost`, `createPost`, `updatePost`, `deletePost`)
- `src/api/jsonPrettierApi.ts` — JSON 포맷 (`formatJson`)
- `src/api/stockSim.ts` — 주식 모의투자 (검색·시세(`getQuotesWithChange` — 현재가+전일 대비 하나만 쓴다)·차트·호가·체결·개요·분석·수급·시장 지수·공포탐욕·포트폴리오·주문)
- `src/api/trader.ts` — 자동매매 본인 로그인 (`getTraderMe`, `traderLogin`, `traderStepUp`, `traderLogout`),
  대시보드 조회 (`getTraderSummary`, `getTraderStatus`, `getTraderEquity`, `getTraderStrategies`, `getTraderActivity`, `getTraderDecisions`, `getTraderPerformance`, `getTraderCosts`, `getTraderOrders`, `getTraderFills`),
  그래프·지표 (`getTraderChart`, `getTraderScores`, `getTraderStats`),
  조작 (`traderHalt`, `traderResume`, `traderSetStrategy`, `traderUpdateSettings`)

**에러 메시지**는 `@/lib/errorMessage` 의 `errorMessage(e, fallback)` 로 뽑는다.
백엔드 실패 응답 형태(`{ error: { code, message } }`)를 알고 있으므로 화면마다 파싱하지 않는다.

## 인증 (pspost 영역)

- `usePostAuth` 가 `/api/auth/me` 의 `canEditPosts` 로 쓰기 버튼·폼을 보여줄지 정한다. 실제 권한 확인은 백엔드가 한다.
- 로그인은 `/api/oauth2/authorization/google?for=pspost` 로 시작한다 (`<Link>` 금지 — 백엔드 엔드포인트).
- 저장된 링크는 `safeHttpUrl` 을 거쳐 `href` 에 넣는다.

## 인증 (googleform 영역)

- `GoogleFormShell` 이 `/api/auth/me` 를 **한 번만** 호출해 컨텍스트로 내려준다.
  각 페이지에서 중복 확인하지 않는다.
- 게시글용 로그인(`formsAccess: false`)은 설문 권한이 없으므로 미인증으로 본다.
- 인증이 필요한 페이지는 `RequireGoogleFormAuth` 로 감싼다.
  미인증이면 `/googleform/login` 으로 `router.replace` 한다.
- 로그인 시작은 `window.location.href = "/api/oauth2/authorization/google"` 이다.
  **`router.push` 로 바꾸면 안 된다** — Next 페이지가 아니라 백엔드 엔드포인트로의
  브라우저 리다이렉트이기 때문이다.

## 환경 설정

**개발:** `next dev -p 5173` — `next.config.ts` 의 `rewrites` 가 `/api/*` 를
`http://localhost:8080` 으로 프록시한다. (`API_PROXY_TARGET` 으로 변경 가능)

> 포트가 5173 인 이유: 백엔드의 `APP_LOGIN_SUCCESS_REDIRECT` 기본값이
> `http://localhost:5173/googleform/forms` 라서 OAuth 로그인 후 돌아올 주소와 맞춰야 한다.

**프로덕션:** `output: "standalone"` 빌드를 Node 컨테이너가 실행한다
(`server/docker-compose-fe.yaml`, 외부 포트 5173 → 컨테이너 3000).
`/api` 는 Next 가 아니라 리버스 프록시(traefik)가 백엔드로 보낸다.

## 테스트

```bash
# 전체 (서버 불필요 — MSW 가 API 요청 인터셉트)
cd frontend && npm run test

# 특정 파일만
cd frontend && npx vitest run src/api/pspost.test.ts

# watch / UI
cd frontend && npm run test:watch
cd frontend && npm run test:ui
```

**테스트 구조:**
- `src/test/setup.ts` — 전역 설정, MSW 서버 lifecycle
- `src/test/mocks/server.ts` — MSW Node.js 서버
- `src/test/mocks/handlers.ts` — API 엔드포인트 목 핸들러
- `src/api/*.test.ts` — API 함수 단위 테스트

## 공통 실수 패턴

### 1. `"use client"` 누락

훅(`useState`/`useEffect`/`useRouter`)이나 이벤트 핸들러를 쓰는 컴포넌트는
파일 최상단에 `"use client";` 가 있어야 한다. 없으면 빌드 시 서버 컴포넌트로 취급돼 실패한다.

### 2. 클라이언트 컴포넌트에서 `metadata` export

`export const metadata` 는 서버 컴포넌트에서만 가능하다.
페이지 제목은 같은 폴더의 `layout.tsx`(서버 컴포넌트)에서 선언한다.
`document.title` 을 직접 세팅하지 말 것.

### 3. 새 API 엔드포인트에 MSW 핸들러 누락

새 API 함수 추가 시 `src/test/mocks/handlers.ts` 에 handler 를 함께 추가한다.
누락 시 실제 네트워크 요청을 시도한다.

```typescript
http.get("/api/newfeature/:id", ({ params }) => {
  return HttpResponse.json({ id: params.id, name: "mock" });
}),
```

### 4. 내부 링크에 `<a>` 사용

Next 페이지로 가는 링크는 `next/link` 를 쓴다.
`@next/next/no-html-link-for-pages` 규칙이 lint 에러로 잡는다.
(백엔드 엔드포인트나 존재하지 않는 페이지로 가는 링크는 `<a>` 가 맞다)

### 5. `catch (e: any)`

`@typescript-eslint/no-explicit-any` 에러다. `catch (e)` + `errorMessage(e, ...)` 를 쓴다.

### 6. ESLint 버전

`eslint-config-next` 가 의존하는 `eslint-plugin-react` 가 아직 ESLint 10 과 호환되지 않는다.
**ESLint 는 9.x 로 고정**되어 있다. 올리면 `npm run lint` 가 내부 오류로 죽는다.

## 빌드 출력

```bash
cd frontend && npm run build
# 출력: .next/standalone (+ .next/static, public)
# Docker: frontend/dockerfile 이 위 세 가지를 담아 `node server.js` 로 실행
```

## 알려진 경고 (lint)

`react-hooks/set-state-in-effect` 경고가 6곳 있다.
"마운트 시 fetch → setState" 패턴을 쓰는 기존 화면들이며,
데이터 로딩 구조를 손볼 때 정리한다. (`eslint.config.mjs` 에서 warn 으로 낮춰 둠)

<!-- BEGIN:nextjs-agent-rules -->

# This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->
