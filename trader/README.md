# trader — 개인용 코인 자동매매 엔진 (1단계: 가상매매, 주식에서 전환 중)

본인만 쓰는 자동매매 엔진이다. 지금은 **가상매매(PaperBroker)만** 있고 실제 증권사 연결·실주문 코드는 없다.

```
시세(Feed) ─▶ 봉 집계 ─▶ 전략 판단(기록) ─▶ 위험 관리(승인) ─▶ 주문 게이트웨이(DB 선기록) ─▶ Broker
                                                                                   └─ PaperBroker (지금)
                                                                                   └─ TossBroker  (2단계)
```

- 엔진: Python 3.12, SQLAlchemy + Alembic, MySQL 8.0.46, pytest
- 화면: `https://elfaka.kr/trader` (본인 ID/비밀번호 로그인, 지금은 "준비 중"). 백엔드·프론트는 저장소 루트의 `backend/`·`frontend/`

## 빠른 시작 (내 PC)

준비: [uv](https://docs.astral.sh/uv/), Docker Desktop

```powershell
cd trader
Copy-Item .env.example .env      # DEV_* 비밀번호, 수수료·세율·위험 한도를 채운다
docker compose -f compose.dev.yaml up -d db
uv sync
uv run alembic upgrade head      # trader_migrate 계정으로 스키마 적용
uv run trader run                # 기본: 모의 생성 시세, fast(가상 시계로 하루치 재생)
uv run trader status
```

- 로컬 MySQL 은 `127.0.0.1:3307` 에만 열린다. 최초 기동 때 `db/dev-init/01-users.sh` 가 `trader`·`trader_test` DB 와 개발용 계정을 만든다.
- **운영 DB 에는 접속하지 않는다.** 개발·테스트는 이 컨테이너만 쓴다.
- CSV 재생: `TRADER_FEED=csv`, `TRADER_FEED_CSV_PATH=data/sample_ticks.csv` (모의 생성으로 만든 예시 데이터. 실제 시세 아님)

### 실시세로 테스트 (업비트)

운영 백엔드가 받는 **업비트 공개 시세**를 엔진이 읽어 가상매매한다. 엔진은 거래소 키가 없고 GET 만 한다.

```powershell
# .env 에서
#   TRADER_FEED=upbit
#   TRADER_PACE=realtime
#   TRADER_BACKEND_BASE_URL=https://elfaka.kr   (개발 PC 는 운영 공개 API)
uv run trader run
```

- 24시간 폴링한다. 기동 때 DB 봉이 모자라면 백엔드 1분봉으로 지표를 미리 채운다 (과거 봉으로 주문하지 않는다).

### 코인 검증 (research)

```powershell
uv run trader research crypto-collect          # KRW-BTC·KRW-ETH 원화 일봉 → data/crypto/ (운영 백엔드 경유, 키 불필요)
uv run trader research crypto --commission-buy 0.0005 --commission-sell 0.0005 --slippage-bps 10
```

### 전략과 신호

| 전략 | 역할 | 내용 |
|---|---|---|
| `ma_cross` | 주문 | 1분봉 이동평균 교차 — 엔진 통합 확인용. 코인 전환 P3 에서 C2 시계열 모멘텀(주 1회)으로 바꾼다 |

- 신호: BUY / SELL / HOLD / WAIT / EXIT. 그림자 전략은 주문하지 않고 신호와 성과만 남긴다.
- 매수 시 위험 관리가 **ATR 손절·목표가**를 정하고, 비용 차감 손익비가 `TRADER_RISK_MIN_RISK_REWARD` 미만이면 막는다.
- 24시간 시장이다 — 장 시간·진입 마감·장마감 청산이 없고, 밤·주말에도 손절·목표 규칙 청산이 돈다. 거래일은 KST 09:00 에 바뀐다.
- 수량은 소수 8자리, 최소 주문 금액 5,000원, 가격은 업비트 원화 호가 단위 (`src/trader/market.py`).
- 신호마다 5·15·30·60분 성과(`signal_performance`)를 기록한다.

### 대시보드 (`/trader`)

로그인하면 엔진 DB 를 읽기 전용으로 보여준다 (10초마다 새로고침). 평가금액·현금·오늘 손익·킬스위치 상태, 보유 종목,
판단 기록(점수 구성: 가격·맥락·이슈 / 위험 관리 결과 / 진입·손절·목표), 신호 성과, 주문·체결, 위험 이벤트.
화면에서 주문하거나 킬스위치를 조작하지는 않는다 (`trader halt` 는 서버에서).

로컬에서 보려면 `backend/.env` 에 `TRADER_DATABASE_URL=mysql://trader_web:<DEV_TRADER_WEB_PASSWORD>@127.0.0.1:3307/trader`
와 `TRADER_ADMIN_USERNAME`/`TRADER_ADMIN_PASSWORD_HASH` 를 넣고 백엔드·프론트를 띄운다.
(이미 만들어 둔 로컬 MySQL 이면 `trader_web` 계정을 직접 만든다 — 초기화 스크립트는 최초 기동 때만 돈다)

### 명령

| 명령 | 하는 일 |
|---|---|
| `trader run` | 엔진 실행. 시작 시 재시작 복구 → 시세 처리. `Ctrl+C`/SIGTERM 으로 정상 종료 |
| `trader halt --reason "..."` | **즉시 중지(킬스위치)**: 신규 주문 차단 + 실행 중인 엔진이 미체결 주문 일괄 취소. 재시작해도 유지 |
| `trader resume` | 킬스위치 해제 (사람만 한다) |
| `trader status` | 현금·포지션·미체결·킬스위치 상태 (JSON) |

## 테스트

```powershell
cd trader
uv run pytest -q                 # MySQL 테스트 포함 (TRADER_TEST_DATABASE_URL 이 없으면 그 테스트만 건너뜀)
uv run ruff check . ; uv run ruff format --check . ; uv run mypy
```

- MySQL 테스트는 `trader_test` DB 를 매 세션 `base → head` 로 실제 마이그레이션하고, 테스트마다 비운다.
  DB 이름이 `_test` 로 끝나지 않으면 테스트가 거부한다 (개발·운영 DB 보호).
- 주요 시나리오: 장 하루 전체 실행 후 DB 정합성, **중간에 죽고 재시작한 결과 = 중단 없이 실행한 결과**(주문·체결·현금·포지션),
  PENDING_NEW 주문 정리, 복구 불일치 시 중지, 킬스위치 일괄 취소, DB 장애 시 무주문, 데이터 누락 감지,
  주문 우회 경로 정적 검사.

## DB 설정 (운영)

운영 MySQL(`pskhome-db-1`, 8.0.46)을 같이 쓰되 **전용 DB 와 최소 권한 계정**만 쓴다. 다른 DB·컨테이너·볼륨은 건드리지 않는다.
코인 엔진(P5)의 DB 는 `trader_crypto` 다 (아래 "코인 운영 전환"). 처음 계정을 만들 때(주식 시절)는 아래 순서였다.

1. `db/create_users.sql` 의 `<...>` 비밀번호 3개를 서로 다른 긴 임의 문자열로 바꾼다.
2. 서버에서 **직접** 실행한다.
   ```bash
   docker exec -i pskhome-db-1 mysql -uroot -p < create_users.sql
   ```
   | 계정 | 권한 | 용도 |
   |---|---|---|
   | `trader_migrate@172.26.%` | `trader.*` DDL + DML | `alembic upgrade` 때만 |
   | `trader_app@172.26.%` | `trader.*` SELECT/INSERT/UPDATE/DELETE | 엔진 |
   | `trader_web@172.26.%` | `trader.*` SELECT | 5단계 대시보드 |

   `172.26.%` 는 Docker 네트워크 `traefik`(172.26.0.0/16)이다. 3306 이 호스트에 열려 있어도 이 계정들은 밖에서 못 붙는다.
3. 서버에 `server/trader.env` 를 만든다 (`server/trader.env.example` 참고). git 에 올리지 않는다.
   수수료·한도 같은 운영 설정은 엔진이 처음 기동할 때 한 번 DB 로 옮기고, 그 뒤로는 `/trader` → 설정에서 바꾼다 (trader.env 의 같은 값은 무시된다).

## 코인 운영 전환 (P5) — 서버에서 하는 순서

코인 엔진은 새 DB `trader_crypto` 를 쓴다. 계정 3개와 비밀번호는 그대로이고 권한만 더한다 (사용자 결정 2026-12-01).
주식 시절 DB `trader` 와 그 권한은 보존만 한다. **아래 ①·②·④·⑤·⑥ 은 사용자가 한다.**

| 순서 | 어디서 | 할 일 |
|---|---|---|
| ① | 서버 | `docker exec -i pskhome-db-1 mysql -uroot -p < trader/db/create_crypto_db.sql` — 새 DB + 권한 (지금 도는 것에 영향 없음) |
| ② | 서버 `server/` | `cp trader.env trader.env.stock-backup` 후 `trader.env` 를 `trader.env.example`(코인용) 대로 고친다. 비밀번호는 그대로, DB 이름만 `/trader_crypto`. 주식 시절 키(UNIVERSE·ENTRY_CUTOFF·EOD_EXIT)는 지운다 |
| ③ | 저장소 | `feat/trader` → `main` 반영 (사용자 승인 후). 백엔드·프론트가 자동 배포되고 대시보드는 `trader_crypto` 를 읽는다 — ④ 가 끝날 때까지 몇 분 동안 오류가 보인다 |
| ④ | GitHub Actions | "Trader Engine" → Run workflow (**main**) → `deploy` 체크. 테스트 → 이미지 → `trader_crypto` 마이그레이션 → 주식 엔진 컨테이너를 코인 엔진으로 바꿔 띄운다 |
| ⑤ | 서버 | `docker exec -i pskhome-db-1 mysql -uroot -p < trader/db/grant_web_control_crypto.sql` — 화면 조작(긴급 정지·설정) 권한. 테이블이 생긴 뒤에만 된다 |
| ⑥ | `/trader` | 엔진 "실행 중"·BTC/ETH 시세·주간 판단 패널 확인. `docker logs --tail 100 pskhome-trader-1` |

- 엔진은 처음 뜰 때 `trader.env` 의 운영 설정을 `trader_crypto` 로 한 번 옮긴다 (`SETTINGS_SEEDED`). 그 뒤로는 화면에서 바꾼다.
- **켜면 바로 이번 주 판단을 한다** — 같은 주 안에서 늦게 켜진 것이라 "늦은 판단"으로 표시되고, C2 목표가 보유면 곧바로 종목 칸만큼 산다 (가상).
- 문제가 있으면 엔진만 멈춘다: `docker compose -f docker-compose-trader.yaml stop engine` (또는 화면·CLI 긴급 정지).
  가상매매라 주식 엔진으로 되돌리지는 않는다. 주식 DB·`trader.env.stock-backup`·`archive/stock-trader` 브랜치는 남아 있다.

## 마이그레이션

```powershell
# 로컬
cd trader ; uv run alembic upgrade head
# 새 마이그레이션 (모델 수정 후)
uv run alembic revision --autogenerate -m "설명"   # 생성 파일을 반드시 읽고 고친다
```

- 새 마이그레이션을 추가하면 `src/trader/storage/models.py` 의 `SCHEMA_REVISION` 도 올린다.
  엔진은 DB 스키마 버전이 이 값과 다르면 기동하지 않는다 (테스트가 head 와 비교한다).
- 운영: `docker compose -f docker-compose-trader.yaml --profile migrate run --rm migrate`

## 운영 배포

- `main` 에 `trader/**` 가 바뀌면 GitHub Actions(`.github/workflows/trader-cd.yaml`)가 테스트(MySQL 8.0.46) 후
  `ghcr.io/elfaka/pskhome-trader` 이미지를 올린다.
- **서버 배포는 수동이다.** Actions 에서 "Trader Engine" → Run workflow → `deploy` 체크.
  `server/trader.env` 가 없으면 실패한다. 마이그레이션 → 엔진 재기동 순서로 돈다.
- 엔진 컨테이너(`pskhome-trader-1`)는 포트를 열지 않고, 읽기 전용 파일시스템·비루트 사용자로 돈다.
- 엔진이 기록과 실제가 어긋날 수 있는 오류로 멈추면 exit 2 → 재시작 → 복구. 복구 중 불일치가 있으면 킬스위치를 켠 채로 뜬다
  (`trader status` 로 확인하고 `trader resume`).

### /trader 로그인 설정 (백엔드)

```powershell
cd backend ; npm run trader:hash-password   # 비밀번호를 입력하면 해시가 나온다
```
GitHub Secrets 에 `TRADER_ADMIN_USERNAME`, `TRADER_ADMIN_PASSWORD_HASH` 를 넣으면 백엔드 배포가 서버 `.env` 에 쓴다.
없으면 로그인은 항상 실패한다.

## 설정 (.env)

전체 목록은 `.env.example`. **수수료·세율·원 미만 처리·슬리피지·체결 참여율·위험 한도·주문 금액은 기본값이 없다** — 확인한 값을 직접 넣는다.

## 확인 필요 (지어내지 않고 남겨 둔 것)

- 실제 수수료율·원 미만 처리 규칙 (설정값으로만 받는다. 업비트 원화 0.05% 로 알려져 있으나 확인 후 넣는다)
- 업비트 원화 호가 단위 표 (`market.TICKS` — 착수 시점 공개 정보, 실계좌 전에 공식 문서로 확인)
- 업비트 Open API: 주문 identifier 형식·길이, 시장가 매수가 금액 기준인 점, 주문/체결 조회, 웹소켓, 호출 한도 — 실계좌 착수 때 최신 문서로 확인
- LLM 모델 선택과 사양 (3단계)
