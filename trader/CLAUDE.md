# trader/CLAUDE.md — 코인 자동매매 엔진

루트 [`CLAUDE.md`](../CLAUDE.md) 와 함께 본다. 실행·DB·배포 방법은 [`README.md`](README.md).

## 지금 상태 — 주식 → 코인 전환 중 (2026-12-01 사용자 결정)

- 대상: **업비트 원화 마켓 (KRW-BTC·KRW-ETH)**. 안전 장치는 재사용하고 시장 부분은 새로 만든다.
- 전환 계획·단계·결정 사항: [`docs/crypto-transition-plan.md`](../docs/crypto-transition-plan.md) (P0 정리 → P1 시장 규칙 → P2 업비트 시세 → P3 전략 → P4 화면 → P5 운영 전환)
- **P0 정리 완료**: 주식 전용 코드(ML·스윙 검증·종목 자동 선정·시장 폭·수급/VIX 맥락·장중 점수 전략·토스 시세 피드)를 지웠다.
- **P1 시장 규칙 완료**: 24시간·하루 경계 KST 09:00·업비트 호가 단위·최소 주문 5,000원·수량 소수 8자리(DB 0003)·상하한가 제거 (`market.py`).
- **P2 업비트 실시세 완료**: 백엔드 `/api/crypto/:market/{trades,orderbook,candles}` + 엔진 `feed=upbit`(백엔드 경유 폴링, 체결 번호로 중복 제거).
  기동 때 DB 봉이 모자라면 백엔드 1분봉으로 지표를 미리 채운다. 백엔드·화면의 주식 전제는 P4.
- **P3 전략 완료**: 주간 목표 비중 — C2 28일 모멘텀(주문)·C1 200일선·C3 변동성 타깃(그림자). 일요일 일봉 종가 → 월요일 09:00 KST 이후 리밸런싱,
  종목 칸 = 평가금액 / 종목 수 (BTC·ETH 각 50%), 밴드 10%p. 위험 관리 목표 비중 경로 (안전 규칙 15번 변경, 2026-12-01 승인).
- 주식 시절 보관: git 브랜치 `archive/stock-trader`·태그 `stock-trader-final-20261201`, 로컬 데이터 `trader/data-archive-stock/`, 운영 DB `trader`(그대로).
- **P5 운영 전환**: 코인 엔진 DB 는 `trader_crypto`(기존 계정 3개에 권한만 추가). 서버 순서는 `README.md` "코인 운영 전환 (P5)".
  운영 compose 는 `feed=upbit`·백엔드 `http://pskhome-be-1:8080`. 예시 `server/trader.env.example` 은 `tests/test_server_env_example.py` 가 엔진 검증으로 확인한다.

## 구조

```
trader/
├── src/trader/
│   ├── config.py          # pydantic-settings, TRADER_* (.env) — 접속·실행 정보. BootSettings·load_env_values. 수수료·한도는 기본값 없음
│   ├── logging_setup.py   # KST JSON 로그, DB URL 비밀번호·비밀값 마스킹
│   ├── clock.py           # 내부는 tz-aware UTC, DB 는 naive UTC (거래일은 market.trade_date)
│   ├── money.py           # Decimal 헬퍼. float 금지
│   ├── market.py          # 시장 규칙 (업비트 원화): 하루 경계 KST 09:00·호가 단위 표·최소 주문 5,000원·수량 8자리·마켓 코드 KRW-XXX
│   ├── domain.py          # Quote, Bar, OrderRequest/State, Fill, ExecutionEvent, Position
│   ├── broker/base.py     # Broker 프로토콜 (시세·잔고·주문·취소·조회·실시간 구독)
│   ├── broker/paper.py    # PaperBroker (가상 체결)
│   ├── marketdata/        # MarketDataFeed 프로토콜, csv_replay, synthetic, bars(봉 집계·누락)
│   │   ├── backend_client.py   # 백엔드 공개 API 읽기 전용(GET) 클라이언트 — 엔진 패키지의 유일한 네트워크 모듈 (/api/crypto 만)
│   │   ├── upbit_feed.py       # feed=upbit: 백엔드 최근 체결·호가 폴링 → Quote (24시간, 체결 번호로 중복 제거, 전부 실패하면 대기 늘림)
│   │   └── context.py          # 맥락 공급부 프로토콜 + NullContextProvider (주식 맥락 공급부는 지움)
│   ├── indicators.py      # RSI·ATR·MACD·VWAP·SMA20·거래량 비율 (Decimal)
│   ├── performance.py     # 신호 성과 평가 (5·15·30·60분 — 장 마감 기준은 없다)
│   ├── strategy/          # Strategy 프로토콜(1분봉 신호 5종)·ma_cross(엔진 통합 테스트용), weekly(주간 목표 비중 C2·C1·C3), swing(T2 4시간 EMA 그림자)
│   ├── rebalance.py       # 주간 리밸런싱 계산 — 주(월요일 거래일)·일봉 확인(판단일 봉·연속성)·칸 안 수량·밴드
│   ├── risk/              # approval(승인 증표), manager, killswitch, health
│   ├── execution/gateway.py  # 주문이 브로커로 가는 유일한 경로
│   ├── storage/           # models(테이블), store(SqlTradingStore), db(엔진·인스턴스 락)
│   ├── control.py         # 운영 설정(DB 원본)·첫 옮기기(resolve_settings)·실시간 반영, 전략 스위치, 적용값·상태 신호 기록 (engine_state)
│   ├── research/          # 검증 (엔진 실행 경로와 분리, DB 안 씀, 결과는 data/ 아래 git 밖)
│   │   ├── crypto.py      #   코인 시험 K-0: KRW-BTC·ETH 일봉, C1 200일선·C2 28일 모멘텀·C3 변동성 타깃 vs 단순 보유 (trader research crypto)
│   │   ├── minutes.py     #   분봉 ML 시험 M-1: 1분봉 수집 (백엔드 경유, 이어받기) — research crypto-minutes-collect
│   │   ├── crypto_ml.py   #   분봉 ML 시험 M-2: 입력값·후보 규칙·트리플 배리어 정답 — research crypto-ml-dataset (docs/crypto-ml-plan.md)
│   │   ├── crypto_ml_eval.py # 분봉 ML 시험 평가: M-3 규칙만 기준선 (한 번에 한 포지션, 구간별) — research crypto-ml-baseline
│   │   ├── daily.py       #   일봉 CSV 읽기 (평가용 float)
│   │   └── costs.py       #   검증용 비용 (수수료·세금·슬리피지, 기본값 없음)
│   ├── recovery.py        # 재시작 복구
│   ├── engine.py          # 시세 루프·체결 루프·감시 루프
│   ├── app.py             # 설정 → 엔진 조립, 스키마 버전 확인
│   └── cli.py             # trader run | halt | resume | status | research crypto-collect | research crypto
├── migrations/            # Alembic (스키마 변경은 여기로만)
├── db/create_users.sql    # 운영 계정 SQL — 작성만, 실행은 사용자
├── db/dev-init/           # 로컬 컨테이너 초기화
└── tests/                 # *_mysql.py 는 로컬 MySQL 필요
```

흐름: 시세 → 봉·지표 → 전략 판단(`strategy_decisions` 기록) → `RiskManager`(손절·목표가 계산) → `OrderGateway`(PENDING_NEW 선기록) → `Broker`.

- **최종 목표는 자동 주문**이다 (사용자 결정, 2026-11-26). 지금은 가상 체결(PaperBroker)로 자동 주문한다.
- **시세 출처**: 운영은 `feed=upbit` — 업비트 공개 시세를 백엔드 `/api/crypto/**` 로 받는다 (엔진은 거래소에 직접 연결하지 않고 키도 없다).
  `TRADER_UPBIT_POLL_SECONDS`(기본 2초)마다 마켓별 최근 체결 50건·호가를 받는다 (백엔드 1초 캐시). 테스트는 `synthetic`·`csv`.
  개발 PC 는 `https://elfaka.kr`, 운영은 `http://pskhome-be-1:8080` (`TRADER_BACKEND_BASE_URL`).
- **신호** BUY / SELL / HOLD / WAIT / EXIT. 주문하는 전략은 하나, 나머지는 그림자(신호·성과만).
- **주간 목표 비중 (운영 기본, P3)**: `TRADER_STRATEGIES=c2_momentum,c1_trend,c3_vol`, 그림자 `c1_trend,c3_vol`.
  엔진이 1분봉 마감마다 이번 주(월요일 09:00 KST~일요일) 판단이 끝났는지 보고, 안 끝났으면 백엔드 일봉(`/api/crypto/:market/history`, feed=upbit 에서만)으로
  일요일 봉 종가까지 판단한다. 판단일 봉이 없거나 일봉이 이어지지 않으면 판단·주문하지 않고 `DATA_GAP` 후 5분마다 다시 받는다.
  주문 전략은 종목 칸(평가금액 / 종목 수) 안 보유 비중이 목표와 10%p 이상 다르면 차이만큼 시장가로 사고판다 (`rebalance=True` 주문).
  주문 ID 의 신호 시각 = 그 주 월요일 09:00 KST → 재시작해도 같은 주에 같은 방향 주문은 한 번. 위험 관리 거부·미체결·시세 없음은 5분 뒤 다시.
  엔진이 꺼져 있었으면 같은 주 안에서 늦게라도 한 번 (판단 기록 `inputs.late`·`delay_minutes`). 그림자는 목표 비중만 기록한다 (`risk_result=SHADOW`).
  28일·200일·σ20/365일·밴드 10%p 는 검증값으로 고정 (설정 아님). 주간 판단 기록에는 신호 성과(5~60분)를 만들지 않는다.
- **T2 4시간 추세 그림자 (`t2_ema4h`, docs/crypto-t2-shadow-plan.md)**: 4시간봉(UTC 4시간 경계 = KST 01·05·09·13·17·21시)이 끝나면
  백엔드 `/api/crypto/:market/candles?unit=240` 600봉으로 EMA20 > EMA60 이면 목표 1 을 기록만 한다 (`risk_result=SHADOW`, 주문 없음).
  **그림자로만** — Settings 가 주문 전략 지정을 거부하고 Engine 도 그림자 아닌 SwingSlot 을 거부한다. 방금 끝난 봉이 아직 없으면 1분 뒤, 봉이 이어지지 않으면 DATA_GAP 후 5분 뒤.
  재시작하면 `store.decision_exists` 로 같은 봉을 두 번 쓰지 않는다. 켜려면 trader.env `TRADER_STRATEGIES`·`TRADER_SHADOW_STRATEGIES` 에 `t2_ema4h` 를 더한다.
- **24시간 시장**: 장 시간·진입 마감·장마감 청산이 없다. 밤·주말에도 시세를 받고 손절·목표 규칙 청산이 돈다.
  거래일은 KST 09:00 에 바뀐다 (하루 손실 기준·DAY 주문 만료·VWAP·그림자 보유 초기화). 보유 평가액이 5,000원 미만(먼지)이면 청산을 시도하지 않는다.
- **그림자 전략은 자기 가상 보유만 본다** (`Engine.shadow_pos`, 거래일마다 초기화, 재시작 시 오늘의 그림자 신호 `inputs.signal_qty` 로 복원).
  실제 계좌 보유를 보여 주면 남이 산 것을 EXIT 해서 신호 성과가 왜곡된다.

### 대시보드와 화면 제어

`/trader` (로그인 + 2단계 인증) — 백엔드가 이 DB 를 `trader_web` 으로 읽어 보여준다. 엔진과 직접 통신하지 않는다.
**스키마를 바꾸면 `backend/src/modules/trader/traderDashboard.service.ts`·`traderStatus.service.ts`·`traderCharts.service.ts` 도 함께 고친다.**
화면 그래프가 읽는 것: 판단 기록 `inputs.indicators`(VWAP·SMA20·RSI 등), `risk_reason` 의 `"코드: 메시지"` 형식,
주간 판단 `inputs.target_weight`·`return_28d`·`current_weight`·`late`·`delay_minutes`·`week`·`decision_day` (백엔드 `traderCharts.getWeekly`). P4 에서 화면을 코인용으로 바꿨다 (24시간·거래일 09:00·수량 8자리·KRW-XXX).

화면 조작은 `engine_state`(키-값) 를 거친다. 엔진은 감시 루프(`health_check_seconds`, 기본 5초)마다 읽는다.

| 키 | 쓰는 쪽 | 내용 |
|---|---|---|
| `killswitch` | 웹·CLI | `{halted, reason, at}` — 긴급 정지·재개 |
| `strategy_switches` | 웹 | `{version, values: {전략: bool}}` — 꺼진 전략은 **신규 매수만** 안 한다 (매도·청산·규칙 청산은 그대로) |
| `settings` | 웹 (첫 버전은 엔진) | **운영 설정의 원본.** `{version, values(TUNABLE 전체), by, at, previous}`. 엔진이 Settings 검증을 다시 통과시킨 뒤 다음 판단부터 적용 |
| `settings_effective` | 엔진 | 적용값·적용 버전·거부 사유·무시된 trader.env 키(env_ignored)·trader.env 전용 설정(info) |
| `settings_overrides` | (예전) | 예전 화면 덮어쓰기. 첫 옮기기 때만 읽어 합친다 |
| `heartbeat` | 엔진 | 상태 신호 (DB·킬스위치·데이터 이상·마지막 시세·전략). 30초 넘게 없으면 화면이 "응답 없음" |

- **운영 설정(`TUNABLE`)은 DB 가 원본이다** (2026-11-27 사용자 결정): 수수료·세율·원 단위 처리·슬리피지·체결 비율·1회 매수 금액·
  위험 한도 3종·ATR 배수·최소 손익비·최대 스프레드·동시 보유 종목 수·리밸런싱 비중 한도 2종(P3). 모두 재시작 없이 적용된다.
  목록은 백엔드 `traderControl.service.ts` 의 `TUNABLE_RULES`, 프론트 `lib/trader/settingsMeta.ts` 와 같아야 한다.
  P1 에서 `entry_cutoff`·`eod_exit`·`universe_*` 를 뺐고 P3 에서 `risk_max_symbol_weight`·`risk_max_total_weight` 를 더했다 — 백엔드·화면은 P4 에서 맞췄다 (백엔드 테스트가 목록을 비교한다).
  P4·P5 준비는 main 에 반영됐다 (프로젝트 Stop 훅이 턴마다 main 으로 push 한다 — `docs/crypto-handoff.md` 7장).
- 기동 순서 (`app.build_engine` → `control.resolve_settings`): trader.env 로 DB 접속 → 인스턴스 락 → DB `settings` 읽기.
  없으면 trader.env 값 + 예전 `settings_overrides` 를 합쳐 검증 후 version 1 로 저장(`SETTINGS_SEEDED`). 그것도 안 되면 기동하지 않는다.
  있으면 DB 값을 쓰고 trader.env 의 같은 키는 무시한다(경고 로그 + `env_ignored`). 최신 값이 검증에 실패하면 `previous` 로 뜬다.
- CLI `halt`·`resume`·`status` 는 `BootSettings`(DB 접속·로그)만 쓴다 — trader.env 에 운영 설정이 없어도 동작한다.
- 검증에 실패하면 이전 값을 유지하고 `SETTINGS_REJECTED` 를 남긴다. 적용하면 `SETTINGS_APPLIED`(바뀐 값).
- 웹 조작은 `risk_events` 에 HALT/RESUME/STRATEGY_ON/OFF/SETTINGS_CHANGE/SETTINGS_REVERT 로 남는다 (`by` = `web:<아이디>`).
- 웹 계정 `trader_web` 의 쓰기 권한은 `engine_state`(INSERT·UPDATE)·`risk_events`(INSERT)뿐 (`db/grant_web_control.sql`).

## 안전 규칙 (깨면 안 된다)

1. **실주문 코드를 쓰지 않는다** (1단계). `TRADER_MODE` 는 `paper` 만 허용한다.
   네트워크는 `marketdata/backend_client.py` 에서만, GET 만 쓴다. 주문·초기화 경로 문자열과 GET 외 메서드는 테스트가 막는다.
2. **모든 주문은 위험 관리를 통과한다.** `Broker.place_order` 는 `RiskApproval` 이 있어야 하고(주문 내용 해시·유효시간 검증),
   승인은 `RiskManager` 만 발급한다. `place_order` 호출은 `execution/gateway.py` 에만 있다 (`tests/test_no_bypass.py`).
   새 브로커 구현체도 첫 줄에서 `risk.approval.verify()` 를 호출한다.
3. **전략은 브로커·DB·게이트웨이를 import 하지 않는다.** 판단(`Decision`)만 돌려준다.
4. **client_order_id** 는 (계좌, 전략, 종목, 신호 봉 시각, 방향)에서 결정적으로 만든다. DB 에 UNIQUE. 같은 신호는 두 번 주문되지 않는다.
5. **신규 주문 금지 조건**: 킬스위치, 엔진 오류, DB 장애·기록 실패, 잘못된 시세·봉 누락, 오래된 시세,
   한도 초과, 최소 주문 금액 미만, 판단 정보 부족(기준 평가금액·시세 없음). 판단 기록이 실패하면 주문하지 않는다. (24시간 시장이라 장 시간 조건은 없다)
6. **DB 선기록**: PENDING_NEW 커밋에 실패하면 보내지 않는다. 보낸 뒤 기록에 실패하면 엔진을 멈춘다(exit 2).
   체결 반영(`apply_fill`)은 한 트랜잭션이고 실패하면 엔진을 멈춘다.
7. **금액은 Decimal**(DB `DECIMAL(20,4)`, 수량 `DECIMAL(28,8)` — 코인 소수 8자리). `money.D()` 는 float 을 거부한다.
8. **시각**: 내부·DB 는 UTC(`DATETIME(6)`), 거래일은 KST 09:00 경계(`market.trade_date`). naive datetime 은 받지 않는다.
9. **비밀값**은 `.env`/`server/trader.env` 에만. 로그는 마스킹 필터를 거친다. `echo`/`hide_parameters` 를 켜지 않는다.
10. **수수료·세율·한도는 설정값**이고 기본값을 넣지 않는다. 원본은 DB(engine_state `settings`), 처음 한 번만 trader.env 에서 옮긴다.
11. **엔진 인스턴스는 1개**: MySQL `GET_LOCK`. 락 연결이 끊기면 엔진을 멈춘다.
12. 운영 MySQL 의 다른 DB·컨테이너·볼륨은 건드리지 않는다. 계정 SQL 실행·운영 배포는 사용자가 한다.
13. 킬스위치는 DB(`engine_state`)에 있고 사람만 끈다 (CLI `trader resume` 또는 웹 — 웹은 2단계 인증 필수). 켜지면 미체결 일괄 취소. 상태를 못 읽으면 켜진 것으로 본다.
    웹에서 위험이 커지는 조작(재개·전략 켜기·설정 변경)은 2단계 인증, 줄이는 조작(긴급 정지·전략 끄기)은 인증 없이 된다.
14. 복구 중 DB·브로커 불일치가 있으면 킬스위치를 켠 채로 뜬다.
15. **손절·목표가는 위험 관리가 ATR 로 정한다** (전략·AI 가 아니다, 업비트 호가 단위로 손절 올림·목표 내림). 비용(수수료·세금·슬리피지) 차감 손익비가 기준 미만이거나
    ATR 이 없으면 매수하지 않는다. 손절·목표가 청산은 규칙으로 실행한다.
    **예외 — 목표 비중 경로 (2026-12-01 사용자 승인)**: 주간 리밸런싱 매수(`OrderRequest.rebalance`)는 ATR 손익비 대신
    종목별 최대 비중(`risk_max_symbol_weight`)·전체 최대 비중(`risk_max_total_weight`, 평가금액 대비)을 검사한다. 비중 한도가 없으면 거부.
    킬스위치·엔진/DB/데이터 이상·시세 신선도·수량·최소 금액·스프레드·1회 한도·종목 보유 한도·현금·하루 손실 검사는 그대로다.
    손절·목표가가 없어 규칙 청산이 없다 — C2 는 최대 낙폭 −50~−60% 를 감수하는 전략이다 (화면 표시는 P4). 이 경로를 넓히는 변경은 사용자 승인 없이 하지 않는다.
16. **보유분을 줄이는 매도**는 1회 금액·하루 손실·스프레드·데이터 이상으로 막지 않는다(청산을 막으면 더 위험).
    킬스위치·DB/엔진 오류·오래된 시세·수량·최소 주문 금액 검사는 그대로다 (5,000원 미만 잔량은 거래소에서 팔 수 없다).
17. 지연·집계 데이터는 데이터 시각과 함께 다루고, 오래되면 쓰지 않는다.
18. 시장 규칙(호가 단위·최소 주문·수량 자릿수·하루 경계)은 `market.py` 한곳에만 둔다. 업비트 호가 단위 표는 실계좌 전에 공식 문서로 다시 확인한다.

## 화면 (P4 완료, 2026-12-01 — feat/trader 에만 있다)

- 백엔드 `/api/trader/**`: 장 구간 제거(24시간, 시세 끊김 경고 언제든)·"오늘" KST 09:00(UTC 자정)·마켓 코드 `KRW-XXX`·설정 키 엔진과 같게·주간 판단 `GET /api/trader/weekly`·점수/종목 선정 API 제거
- 프론트 `/trader`: 거래일·24시간 표시·수량 `formatQty`(8자리)·주간 판단 패널(손절 없음 안내)·비중 한도 설정·시간대 막대 24시간

## 작업 규칙

- 단위마다 `uv run ruff check . ; uv run ruff format --check . ; uv run mypy ; uv run pytest -q` 를 돌린다 (로컬 MySQL 컨테이너 필요).
- 스키마를 바꾸면 Alembic 마이그레이션 + `SCHEMA_REVISION` + 테스트.
- `alembic.ini` 는 ASCII 만 (Windows 한글 로캘에서 cp949 로 읽힌다).
- Git Bash 에서 `docker run` 에 `/tmp` 같은 경로를 넘길 때는 `MSYS_NO_PATHCONV=1`.
- 검증(research)은 **결과를 보기 전에 규칙·합격 기준을 고정**하고, 비용(수수료·슬리피지 10/20bp)을 빼고, 기간을 나눠 본다.

## 코인 검증 결과 (K-0, 2026-12-01)

`trader research crypto` — 업비트 KRW-BTC·ETH 일봉 2018-10~2026-11, 수수료 0.05%·20bp, 주 1회 판단·다음 날 시가.
- **C2 시계열 모멘텀 (28일 수익률 > 0 이면 보유) 만 통과** (BTC·ETH 둘 다): BTC 샤프 1.28 vs 보유 0.82·낙폭 −51.3% vs −74.1%·연 +50.9% vs +34.5%,
  ETH 1.24 vs 0.75·−59.5% vs −77.4%·+68.4% vs +32.4%. 뒤 기간(2022-04~)도 BTC 0.84 vs 0.40, ETH 0.81 vs 0.09. 부트스트랩 샤프 개선 확률 BTC 93%·ETH 96%.
  Liu & Tsyvinski (2021) 표본(~2018) 이후 기간이다. 그래도 최대 낙폭 −50~−60% 인 전략이고, 8년(사이클 2~3번)뿐이라 가상매매 그림자 기록이 필요하다.
- C1 200일선은 ETH 실패, C3 변동성 타깃은 낙폭 기준 실패.

## 주식 시절 요약 (2026-11-26 ~ 12-01, 자세한 기록은 `archive/stock-trader` 의 이 파일)

- 9개 모델(장중 ML, 스윙·포트폴리오·시장 폭·트레일링, 지수 추세, 가격 팩터)이 미리 정한 기준에서 대부분 실패했다. 통과는 저변동성 팩터·변동성 타깃뿐이고 둘 다 코스피200 ETF 보다 수익이 낮았다.
- 배운 점: 비용(왕복 0.43%)이 가장 큰 벽, 승률은 수익이 아니다(AUC·승률이 높아도 기대 수익은 0 이하), 선택·생존 편향이 결과를 부풀린다, 기준을 미리 정하고 처음 보는 기간에서 확인해야 걸러진다.

## 이후 단계 (설계에만 반영)

- **실계좌 자동 주문 전환 조건 (2단계에서 구현)**: `TRADER_MODE=live` 를 새로 만들 때
  ① 별도 확인 설정값이 있어야만 기동, ② 소액 한도(1회·종목·하루 손실)를 가상매매보다 낮게,
  ③ 가상매매로 몇 주 이상 신호 성과·비용 차감 수익을 확인한 뒤, ④ 킬스위치·복구·재동기화가 실계좌에서 검증된 뒤.
  이 조건을 사용자 승인 없이 완화하지 않는다.
- **2단계 UpbitBroker**: `Broker` 프로토콜 구현. 착수 전에 업비트 Open API 최신 문서를 다시 확인한다 (주문 단위·최소 주문·시장가 매수는 금액 기준·호출 한도·웹소켓).
  API 키는 사용자가 발급한다 — **출금 권한 없이**, 허용 IP 지정. 키는 엔진만 갖고(백엔드 공개 시세와 분리), 로그에 남기지 않는다.
  접수 여부가 불확실한 주문은 `BrokerError(uncertain=True)` → 엔진 중지 → 복구에서 client_order_id(업비트 `identifier`, 형식·길이 확인 필요)로 조회.
- **LLM** (뉴스·공지): 처음엔 기록만, 매수 신호보다 **위험 거르기**부터. 형식 오류·지연·실패는 HOLD/WAIT. 과거 백테스트는 미래 정보 유입이 있어 그림자 기록으로만 판단한다.
- **알림**: 체결·오류·엔진 중단을 텔레그램 등으로.
- AI 는 점수·의견만 낸다. 주문 여부·금액은 규칙 코드(전략 + RiskManager)가 정한다. AI 에 API 키·브로커·게이트웨이를 주지 않는다. AI 실패 시 매매하지 않는다.
