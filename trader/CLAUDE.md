# trader/CLAUDE.md — 자동매매 엔진

루트 [`CLAUDE.md`](../CLAUDE.md) 와 함께 본다. 실행·DB·배포 방법은 [`README.md`](README.md).

## 확정된 구조

```
trader/
├── src/trader/
│   ├── config.py          # pydantic-settings, TRADER_* (.env) — 접속·실행 정보. BootSettings·load_env_values. 수수료·한도는 기본값 없음
│   ├── logging_setup.py   # KST JSON 로그, DB URL 비밀번호·비밀값 마스킹
│   ├── clock.py           # 내부는 tz-aware UTC, 거래일·장시간은 KST, DB 는 naive UTC
│   ├── money.py           # Decimal 헬퍼. float 금지
│   ├── domain.py          # Quote, Bar, OrderRequest/State, Fill, ExecutionEvent, Position
│   ├── broker/base.py     # Broker 프로토콜 (시세·잔고·주문·취소·조회·실시간 구독)
│   ├── broker/paper.py    # PaperBroker (가상 체결)
│   ├── marketdata/        # MarketDataFeed 프로토콜, csv_replay, synthetic, bars(봉 집계·누락)
│   │   ├── stocksim_client.py  # 백엔드 stocksim 읽기 전용(GET) 클라이언트 — 엔진의 유일한 네트워크 모듈
│   │   ├── stocksim_feed.py    # 실시세(체결·호가) 폴링 → Quote
│   │   └── context.py          # 시장 맥락: 코스피·VIX·장중 수급·상하한가 (지연 데이터, 시각 포함)
│   ├── indicators.py      # RSI·ATR·MACD·VWAP·SMA20·거래량 비율 (Decimal)
│   ├── performance.py     # 신호 성과 평가 (5·15·30분·장마감)
│   ├── scoring/           # 점수 결합 구조 (아래 그림): price · context · issue · combine
│   ├── strategy/          # Strategy 프로토콜(신호 5종), ma_cross(주문), intraday_score(그림자, scoring 조합)
│   ├── risk/              # approval(승인 증표), manager, killswitch, health
│   ├── execution/gateway.py  # 주문이 브로커로 가는 유일한 경로
│   ├── storage/           # models(테이블), store(SqlTradingStore), db(엔진·인스턴스 락)
│   ├── control.py         # 운영 설정(DB 원본)·첫 옮기기(resolve_settings)·실시간 반영, 전략 스위치, 적용값·상태 신호 기록 (engine_state)
│   ├── universe.py        # 오늘 볼 종목: 고정 또는 외국인·기관 순매수 상위 자동 선정 (하루 1번, engine_state universe)
│   ├── breadth.py         # 시장 폭 그림자 기록: 평일 20:30 이후 하루 1번 과매도 비율 (engine_state breadth, ≥30% 면 BREADTH_SIGNAL). 주문과 무관
│   ├── ml/                # 머신러닝 (4단계, 엔진 실행 경로와 분리). DB·운영 안 씀, 결과는 data/ (git 제외)
│   │   ├── collect.py     #   학습용 1분봉 과거 기록 → data/minutes/{stocks,index}/*.csv (trader ml collect, 이어 받기·재시도). --interval 1d 면 일봉 → data/daily (스윙 검증)
│   │   ├── features.py    #   특징 — 학습·운영 공용 (봉 완성 시점까지 값만, 지수는 1분 늦춘 값, 15분봉 ATR). FEATURES 를 바꾸면 재학습
│   │   ├── labels.py      #   라벨 3종(목표·손절·시간 만료) — 다음 봉 시가 매수, ATR 손절·목표, 한 봉에 둘 다면 손절, 15:15 청산, 비용 차감
│   │   ├── dataset.py     #   CSV → 정규장 봉 → IndicatorBook·특징·라벨 표 (+기준선: 규칙 가격 점수·골든크로스)
│   │   └── train.py       #   배수 9조합 비교·walk-forward·마지막 최종 확인 구간·슬리피지 20bp 민감도, 기대 순수익 점수, 보고서 (trader ml train)
│   ├── swing/             # 스윙(며칠 보유) 검증 — 일봉 백테스트 (trader swing backtest). 엔진 실행 경로와 분리, 결과는 data/swing/
│   │   ├── daily.py       #   일봉 읽기·정리(가격제한폭 밖 고·저가 자르기, 거래정지일 빼기)·지표 (그날 종가까지만)
│   │   ├── exits.py       #   다음 날 시가 매수 → ATR 손절·목표(같은 날 둘 다면 손절, 시가 갭은 시가) 또는 최대 보유일 종가
│   │   └── backtest.py    #   조건 10 × 청산 16, 코스피 대비 초과 수익, 해마다 walk-forward, 최종 확인, 이미 본 기간은 참고만.
│   │                      #   --universe-top N: 판단일마다 그날까지 60일 평균 거래대금 상위 N종목만 (선택 편향 줄이기)
│   │   ├── portfolio.py   #   계좌 시뮬레이션 (trader swing portfolio): 시작 자금·동시 보유 한도·RSI 낮은 순, 날짜순 매매·종가 평가
│   │   ├── breadth.py     #   시장 폭 검증 (trader swing breadth): 거래대금 상위 N 중 RSI<30 비율 ≥ 기준 → 지수 매수 H일, 아무 날·무작위 비교
│   │   └── trend.py       #   지수 추세 전략 (trader swing trend): 069500 월말 종가 > 200일선이면 보유, 아니면 현금 vs 단순 보유
│   ├── recovery.py        # 재시작 복구
│   ├── engine.py          # 시세 루프·체결 루프·감시 루프
│   ├── app.py             # 설정 → 엔진 조립, 스키마 버전 확인
│   └── cli.py             # trader run | halt | resume | status
├── migrations/            # Alembic (스키마 변경은 여기로만)
├── db/create_users.sql    # 운영 계정 SQL — 작성만, 실행은 사용자
├── db/dev-init/           # 로컬 컨테이너 초기화
└── tests/                 # *_mysql.py 는 로컬 MySQL 필요
```

흐름: 시세 → 봉·지표 → 전략 판단(`strategy_decisions` 기록) → `RiskManager`(손절·목표가 계산) → `OrderGateway`(PENDING_NEW 선기록) → `Broker`.

- **최종 목표는 자동 주문**이다 (사용자 결정, 2026-11-26). 지금은 가상 체결(PaperBroker)로 자동 주문한다.
- **시세 출처**: 테스트·운영은 `feed=stocksim` — 백엔드 stocksim 공개 API 를 거친 토스 실시세(읽기 전용).
  엔진은 토스 키를 갖지 않는다. 개발 PC 는 `https://elfaka.kr`, 운영은 `http://pskhome-be-1:8080`.
  stocksim 의 주문 API(세션 메모리·수수료 없음·중복 방지 없음)는 쓰지 않고, 체결은 PaperBroker 가 한다.
- **신호** BUY / SELL / HOLD / WAIT / EXIT. 주문하는 전략은 하나, 나머지는 그림자(신호·성과만).
- **장중 규칙**: 15:00 이후 신규 매수 금지, 15:15 보유분 청산, 손절·목표가 도달 시 규칙 청산 (전략·AI 를 거치지 않는다).

### 점수 결합 구조 (`scoring/`)

```
차트 데이터   → 가격 점수 (PriceScorer: 지금 RulePriceScorer, 4단계 ML)   30 ─┐
수급·지수·VIX → 맥락 점수 (RuleContextScorer)                             60 ─┼→ 결합 규칙 → 위험 관리 → 주문
뉴스·공시     → 이슈 점수 (IssueScorer: 지금 NoIssueScorer, 3단계 LLM)    10 ─┘
```

- 공급부는 `IntradayScore(price=..., issue=...)` 로 바꿔 끼운다. 판단 기록 `inputs.components` 에 출처·모델 버전·점수가 남는다.
- 결합 규칙(`combine.py`): 이슈 **거부권** → 매수 금지 + 보유분 EXIT. 이슈 공급부 **실패·지연(FAILED/STALE)** → 신규 매수만 금지.
  가격 점수가 없거나 공급부가 예외를 내면 매수하지 않는다. 데이터 없는 항목은 0점.
- ML·LLM 공급부는 `score()`·`latest()` 안에서 네트워크를 부르지 않는다. LLM 은 별도 작업이 판단을 만들어 두고 `latest()` 는 읽기만 한다.
- **그림자 전략은 자기 가상 보유만 본다** (`Engine.shadow_pos`, 거래일마다 초기화, 재시작 시 오늘의 그림자 신호 `inputs.signal_qty` 로 복원).
  실제 계좌 보유를 보여 주면 남이 산 것을 EXIT 해서 신호 성과가 왜곡된다 (대시보드 확인 중 발견해 고침).
- 손절·목표가는 호가 자릿수로 맞춘다 (손절 올림, 목표 내림).

### 대시보드와 화면 제어

`/trader` (로그인 + 2단계 인증) — 백엔드가 이 DB 를 `trader_web` 으로 읽어 보여준다. 엔진과 직접 통신하지 않는다.
**스키마를 바꾸면 `backend/src/modules/trader/traderDashboard.service.ts`·`traderStatus.service.ts`·`traderCharts.service.ts` 도 함께 고친다.**
화면 그래프가 읽는 것: 판단 기록 `inputs.indicators`(VWAP·SMA20·RSI 등)·`inputs.components`·`inputs.parts`, `risk_reason` 의 `"코드: 메시지"` 형식,
결합 규칙 기준(80/65/30 — 백엔드 `SCORE_THRESHOLDS`). 이 형식이나 기준을 바꾸면 백엔드도 같이 바꾼다.

화면 조작은 `engine_state`(키-값) 를 거친다. 엔진은 감시 루프(`health_check_seconds`, 기본 5초)마다 읽는다.

| 키 | 쓰는 쪽 | 내용 |
|---|---|---|
| `killswitch` | 웹·CLI | `{halted, reason, at}` — 긴급 정지·재개 |
| `strategy_switches` | 웹 | `{version, values: {전략: bool}}` — 꺼진 전략은 **신규 매수만** 안 한다 (매도·청산·규칙 청산은 그대로) |
| `settings` | 웹 (첫 버전은 엔진) | **운영 설정의 원본.** `{version, values(TUNABLE 16개 전체), by, at, previous}`. 엔진이 Settings 검증을 다시 통과시킨 뒤 다음 판단부터 적용 |
| `settings_effective` | 엔진 | 적용값·적용 버전·거부 사유·무시된 trader.env 키(env_ignored)·trader.env 전용 설정(info) |
| `settings_overrides` | (예전) | 예전 화면 덮어쓰기. 첫 옮기기 때만 읽어 합친다 |
| `breadth` | 엔진 | 시장 폭 그림자 기록 `{checked, latest, threshold, top, history(최근 400일)}` — 주문과 무관 |
| `heartbeat` | 엔진 | 상태 신호 (DB·킬스위치·데이터 이상·마지막 시세·전략). 30초 넘게 없으면 화면이 "응답 없음" |

- **운영 설정(`TUNABLE`)은 DB 가 원본이다** (2026-11-27 사용자 결정): 수수료·세율·원 단위 처리·슬리피지·체결 비율·1회 매수 금액·
  위험 한도 3종·ATR 배수·최소 손익비·최대 스프레드·신규 매수 마감(`entry_cutoff`)·장마감 청산(`eod_exit`). 모두 재시작 없이 적용된다.
  목록은 백엔드 `traderControl.service.ts` 의 `TUNABLE_RULES`, 프론트 `lib/trader/settingsMeta.ts` 와 같아야 한다.
  종목·전략·봉 주기 등 재시작이 필요한 설정은 trader.env 에 남아 있다 (DB 로 옮기는 것은 나중 단계).
- 기동 순서 (`app.build_engine` → `control.resolve_settings`): trader.env 로 DB 접속 → 인스턴스 락 → DB `settings` 읽기.
  없으면 trader.env 값 + 예전 `settings_overrides` 를 합쳐 검증 후 version 1 로 저장(`SETTINGS_SEEDED`). 그것도 안 되면 기동하지 않는다.
  있으면 DB 값을 쓰고 trader.env 의 같은 키는 무시한다(경고 로그 + `env_ignored`). 최신 값이 검증에 실패하면 `previous` 로 뜬다.
- CLI `halt`·`resume`·`status` 는 `BootSettings`(DB 접속·로그)만 쓴다 — trader.env 에 운영 설정이 없어도 동작한다.
- 검증에 실패하면 이전 값을 유지하고 `SETTINGS_REJECTED` 를 남긴다. 적용하면 `SETTINGS_APPLIED`(바뀐 값).
- 웹 조작은 `risk_events` 에 HALT/RESUME/STRATEGY_ON/OFF/SETTINGS_CHANGE/SETTINGS_REVERT 로 남는다 (`by` = `web:<아이디>`).
- 웹 계정 `trader_web` 의 쓰기 권한은 `engine_state`(INSERT·UPDATE)·`risk_events`(INSERT)뿐 (`db/grant_web_control.sql`).

### 종목 선정 (`universe.py`, 사용자 결정 2026-11-27: 순매수 기준 · 하루 1번 · 동시 보유 3)

- 운영 설정(DB): `universe_mode`(fixed|auto) · `universe_max_symbols`(1~10) · `universe_pinned`(항상 포함) · `risk_max_open_positions`(비우면 제한 없음).
  auto 는 feed=stocksim 일 때만 (Settings 검증).
- auto: 평일 KST 08:50 이후 그날 선정이 없으면 `/api/stocksim/rankings/investors`(외국인·기관)로 고른다. 점수 = 순매수 합(순매도는 뺌).
  거르기(종목 개요): STOCK 만(ETF·ETN 제외)·거래정지 제외·1주 > 1회 매수 금액 제외·상한가 근접 제외. 최종 = 항상 포함 + 순위, 최대 N개.
  조건(모드·N·항상 포함·1회 매수 금액)이 바뀌면 바로 다시 고른다. 실패하면 직전 선정 유지 + 5분 뒤 재시도.
- 결과는 engine_state `universe`(화면 "오늘의 종목") + risk_events `UNIVERSE_SELECTED`. 같은 날 재시작하면 저장된 선정을 쓴다.
- 엔진은 `Engine.active`(set) 를 본다. 바뀌면 `set_symbols`: 시세 피드·시장 맥락 종목 교체, 새 종목은 DB 봉(부족하면 백엔드 1분봉)으로 지표를 채운다
  (과거 봉으로 판단·주문하지 않는다). 보유·미체결 종목은 목록에서 빠져도 청산까지 계속 본다.
- 동시 보유 한도(`MAX_OPEN_POSITIONS`): 신규 매수 때 보유 또는 미체결 매수가 있는 **다른** 종목 수 ≥ 한도면 거부. 같은 종목 추가 매수·매도는 막지 않는다.
- 시세 폴링은 종목을 최대 4개씩 동시에 받는다. 한 번에 모두 실패하면 대기를 늘린다(최대 30초). 토스 체결·호가 호출 한도는 확인되지 않았다 —
  10종목 × 3초에 2번(백엔드 2초 캐시). 운영 백엔드 로그에 `[toss] 429` 가 보이면 종목 수를 줄인다.

## 안전 규칙 (깨면 안 된다)

1. **실주문 코드를 쓰지 않는다** (1단계). `TRADER_MODE` 는 `paper` 만 허용한다.
   네트워크는 `marketdata/stocksim_client.py` 에서만, GET 만 쓴다. 주문·초기화 경로 문자열과 GET 외 메서드는 테스트가 막는다.
2. **모든 주문은 위험 관리를 통과한다.** `Broker.place_order` 는 `RiskApproval` 이 있어야 하고(주문 내용 해시·유효시간 검증),
   승인은 `RiskManager` 만 발급한다. `place_order` 호출은 `execution/gateway.py` 에만 있다 (`tests/test_no_bypass.py`).
   새 브로커 구현체도 첫 줄에서 `risk.approval.verify()` 를 호출한다.
3. **전략은 브로커·DB·게이트웨이를 import 하지 않는다.** 판단(`Decision`)만 돌려준다.
4. **client_order_id** 는 (계좌, 전략, 종목, 신호 봉 시각, 방향)에서 결정적으로 만든다. DB 에 UNIQUE. 같은 신호는 두 번 주문되지 않는다.
5. **신규 주문 금지 조건**: 킬스위치, 엔진 오류, DB 장애·기록 실패, 잘못된 시세·봉 누락, 오래된 시세, 장 시간 외,
   한도 초과, 판단 정보 부족(기준 평가금액·시세 없음). 판단 기록이 실패하면 주문하지 않는다.
6. **DB 선기록**: PENDING_NEW 커밋에 실패하면 보내지 않는다. 보낸 뒤 기록에 실패하면 엔진을 멈춘다(exit 2).
   체결 반영(`apply_fill`)은 한 트랜잭션이고 실패하면 엔진을 멈춘다.
7. **금액은 Decimal**(DB `DECIMAL(20,4)`, 수량 `DECIMAL(20,6)`). `money.D()` 는 float 을 거부한다.
8. **시각**: 내부·DB 는 UTC(`DATETIME(6)`), 거래일·장 시간은 Asia/Seoul. naive datetime 은 받지 않는다.
9. **비밀값**은 `.env`/`server/trader.env` 에만. 로그는 마스킹 필터를 거친다. `echo`/`hide_parameters` 를 켜지 않는다.
10. **수수료·세율·한도는 설정값**이고 기본값을 넣지 않는다. 원본은 DB(engine_state `settings`), 처음 한 번만 trader.env 에서 옮긴다.
11. **엔진 인스턴스는 1개**: MySQL `GET_LOCK`. 락 연결이 끊기면 엔진을 멈춘다.
12. 운영 MySQL 의 다른 DB·컨테이너·볼륨은 건드리지 않는다. 계정 SQL 실행·운영 배포는 사용자가 한다.
13. 킬스위치는 DB(`engine_state`)에 있고 사람만 끈다 (CLI `trader resume` 또는 웹 — 웹은 2단계 인증 필수). 켜지면 미체결 일괄 취소. 상태를 못 읽으면 켜진 것으로 본다.
    웹에서 위험이 커지는 조작(재개·전략 켜기·설정 변경)은 2단계 인증, 줄이는 조작(긴급 정지·전략 끄기)은 인증 없이 된다.
14. 복구 중 DB·브로커 불일치가 있으면 킬스위치를 켠 채로 뜬다.
15. **손절·목표가는 위험 관리가 ATR 로 정한다** (전략·AI 가 아니다). 비용(수수료·세금·슬리피지) 차감 손익비가 기준 미만이거나
    ATR 이 없으면 매수하지 않는다. 손절·목표가·장마감 청산은 규칙으로 실행한다.
16. **보유분을 줄이는 매도**는 1회 금액·하루 손실·진입 마감·스프레드·데이터 이상으로 막지 않는다(청산을 막으면 더 위험).
    킬스위치·DB/엔진 오류·오래된 시세·장 시간·수량 검사는 그대로다.
17. 지연·집계 데이터(수급·지수·VIX)는 데이터 시각과 함께 다루고, 오래되면 쓰지 않는다(점수 0).
18. 상·하한가를 주는 공급부(stocksim)인데 값이 없으면 매수하지 않는다.

## 작업 규칙

- 단위마다 `uv run ruff check . ; uv run ruff format --check . ; uv run mypy ; uv run pytest -q` 를 돌린다 (로컬 MySQL 컨테이너 필요).
- 스키마를 바꾸면 Alembic 마이그레이션 + `SCHEMA_REVISION` + 테스트.
- `alembic.ini` 는 ASCII 만 (Windows 한글 로캘에서 cp949 로 읽힌다).
- Git Bash 에서 `docker run` 에 `/tmp` 같은 경로를 넘길 때는 `MSYS_NO_PATHCONV=1`.

## 알려진 사실 (테스트로 확인)

- 1분봉 ATR 기준 1.5×/3× 손절·목표가는 매도세·수수료·슬리피지를 빼면 손익비가 0.8~1.1 로 나와
  기본 기준(1.5)에서 매수가 거의 막힌다. 배수·봉 주기·기준 조정은 신호 성과를 보고 사용자와 정한다.
- stocksim 체결 목록은 최근 50건이라 바쁜 종목은 폴링 사이 체결을 놓친다 → 틱 거래량이 작게 잡혀 부분 체결이 보수적이다.
- 장 마감 후에도 stocksim 에 체결이 들어온다(시간외 거래로 보임). 장 시간 규칙이 주문을 막는다.
- 정규장 밖 체결이 stocksim 에 들어온다: 장 전 NXT 프리마켓(08:00~08:50), 장 후 **종가 단일가 체결(15:30~15:33 시각)**·애프터마켓.
  엔진은 정규장(`market_open` 09:00 ~ `session_close` 15:30) 밖 체결을 버리고(`stats.off_session_skipped`, 시세 기록도 안 함),
  지표 채우기도 정규장 봉만 쓴다. 봉은 다음 체결이 와야 완성되므로 **그날 마지막 봉은 다음 날 첫 체결 때 완성**된다 —
  이 봉은 지표·전략 상태에만 이어 붙이고 판단·주문하지 않는다.
  15:35 까지 폴링하며 종가 체결로 만든 15:3x 봉이 다음 날 09:00 에 15:19 봉과 비교돼 장 시작마다 "봉 누락 10~12개" 가 잡히고 지표가 초기화됐다
  (2026-11-30·12-01. 11-30 에는 프리마켓 탓으로 보고 장 전만 걸렀다 — 1분봉 기록으로 15:19 → 15:32 를 확인해 바로잡음).

## 이후 단계 (설계에만 반영)

- **실계좌 자동 주문 전환 조건 (2단계에서 구현)**: `TRADER_MODE=live` 를 새로 만들 때
  ① 별도 확인 설정값이 있어야만 기동, ② 소액 한도(1회·종목·하루 손실)를 가상매매보다 낮게,
  ③ 가상매매로 몇 주 이상 신호 성과·비용 차감 수익을 확인한 뒤, ④ 킬스위치·복구·재동기화가 실계좌에서 검증된 뒤.
  이 조건을 사용자 승인 없이 완화하지 않는다.

- **2단계 TossBroker**: `Broker` 프로토콜 구현. 착수 전에 https://openapi.tossinvest.com/openapi-docs/overview.md 최신 문서를 다시 확인한다.
  OAuth 토큰은 클라이언트당 1개라 엔진 한 곳(단일 인스턴스)에서만 발급·갱신한다 — 백엔드 `stocksim` 과 같은 키를 쓰면 서로 토큰을 밀어낸다.
  허용 IP 등록, API 그룹별 호출 한도, 웹소켓 재연결 후 `list_open_orders`/`get_order` 로 주문 재동기화.
  접수 여부가 불확실한 주문은 `BrokerError(uncertain=True)` → 엔진 중지 → 복구에서 client_order_id 로 조회.
  clientOrderId 형식·길이 제한은 **확인 필요** (내부 ID 는 64자 이하).
  토스 사양 중 다른 대화에서 나온 것(모두 확인 필요): 웹소켓 동시 연결 2개·연결당 구독 100건, 그룹별 호출 한도(예: 초당 주문 10회),
  과거 시세는 1분봉·일봉, 공식 모의투자 없음. 서버 공인 IP 변경 감지·NTP 시간 동기화도 운영 점검 항목.
- **3단계 LLM** (뉴스·공시 OpenDART): 처음엔 기록만, 매수 신호보다 **위험 종목 걸러내기**부터.
  - 점수 전략의 뉴스(10점) 자리에 들어간다. 5분 주기 + 이벤트(급등락·거래량 급증·수급 반전·중요 공시) 때 호출.
  - 응답은 정해진 JSON 스키마(Structured Outputs 등)로 받고, 형식 오류·지연·실패는 HOLD/WAIT.
  - 입력·응답·모델 버전·이후 결과를 모두 기록. 뉴스 본문에 섞인 지시문(프롬프트 인젝션)을 데이터로만 다룬다.
  - 과거 데이터 백테스트는 LLM 이 결과를 이미 알 수 있어(미래 정보 유입) 실제보다 좋게 나올 수 있다.
  - 모델 선택(다른 대화의 `gpt-6.2-sol`·`gpt-6-luna`·`gpt-6.2-astra` 등)은 착수 때 공식 문서로 확인한다.
- **4단계 LightGBM** (진행 중, 사용자 결정 2026-11-30 — 실계좌 2단계보다 먼저):
  맞힐 대상 = 지금 사면 손절가보다 목표가에 먼저 닿을 확률(위험 관리와 같은 ATR 배수·장마감 청산·비용 차감).
  학습 종목 = 순매수 상위에 자주 든 대형주 20~30개. 학습은 개발 PC, 모델 파일은 저장소에 커밋해 이미지에 포함.
  ML-1 수집(`trader ml collect` — 백엔드 `/api/stocksim/history`, 장 마감 뒤에, 운영 엔진과 토스 한도를 나눠 쓴다)
  → ML-2 특징·학습·검증 → ML-3 그림자 전략 "장중 점수 (ML)" → ML-4 주문 전략 교체 판단(사용자).
  학습 규칙 (사용자 결정 2026-11-30): 라벨은 목표 도달·손절 도달·시간 만료(15:15) 3종, 비용 차감 수익. 한 봉에 둘 다 닿으면 손절.
  손절 1.0/1.5/2.0 × 목표 2/3/4 ATR 을 walk-forward(앞→뒤)로 비교하고, 마지막 구간(기본 15%)은 고른 설정으로 한 번만 최종 확인.
  09:00~09:10 은 매수하지 않는다. 슬리피지 20bp 에서 평균 순수익이 사라지는 설정은 실전 후보가 아니다.
  비용: 매수·매도 수수료 0.015%, 거래세 0.20%, 슬리피지 편도 10bp. ATR 은 15분봉으로 시작한다 —
  **지금 엔진 위험 관리는 1분봉 ATR 로 손절·목표를 정한다. ML 을 운영에 쓰기 전에(ML-3) 위험 관리도 같은 ATR 로 맞춰야 한다.**
  모델은 다중 분류, **점수 = 기대 순수익**(Σ P(결과)×결과 수익, 목표·손절 폭은 배수×ATR 비율, 만료는 학습 행 평균, 비용 차감 — `train.ScoreRule`, meta `score_rule`).
  예전 점수 P(목표) − P(손절) 은 둘 다 0 에 가까운 장 막판 매수를 가장 높게 쳐서 ML 상위가 98% 시간 만료였다 (2026-11-30 첫 학습, 버림).
  최종 확인에 쓴 모델(개발 구간 학습)을 그대로 저장한다. model.txt 는 **LF 바이트로 저장**한다 (Windows write_text 의 CRLF 는 LightGBM 이 못 읽는다).
  학습 결과(2026-11-30, 30종목·2024-12~2026-11, 점수 수정 후 재학습 포함): **실전 후보 없음**.
  P(목표) AUC 0.65~0.77 로 모델은 구분을 하지만, 비용 전 평균부터 0 이하(walk-forward −0.02~−0.04%, 최종 확인 −0.10%)이고 왕복 비용이 약 0.43% 라
  기대 순수익이 플러스인 매수 시점이 거의 없다 (walk-forward 563건 +0.09%@10bp·−0.11%@20bp, 최종 확인 0건). 대형주 당일 청산 구조로는 비용을 못 넘는다.
  이 최종 확인 구간(2026-08-14~11-30)은 이미 봤다 — 다음 학습은 더 뒤 기간으로 최종 확인한다.
  학습: `trader ml train --commission-buy … --commission-sell … --sell-tax … --slippage-bps …` (비용은 기본값 없이 설정 화면 값).
  결과 `data/ml/<버전>/` model.txt·meta.json(특징·라벨 조건·비용·기간·성능·sha256)·report.md. numpy·lightgbm 은 `ml` 의존성 그룹.
  특징은 비율이라 float, 라벨의 가격 계산은 Decimal. 미래 정보 없음은 테스트(뒷날을 바꿔도 앞날 행이 같다)로 확인한다.
  시간 순서 분할 검증. 규칙만 / +LLM / +ML 을 가상매매로 비교(`strategy_id`·그림자 전략으로 구분),
  지표는 적중률이 아니라 거래당 기대수익·MDD·손익비·비용 차감 후 수익.
- **스윙(며칠 보유) 검증** (사용자 결정 2026-11-30, 당일 매매가 비용을 못 넘어서): S-1 일봉 수집(`trader ml collect --interval 1d` → data/daily,
  종목은 상장일부터·코스피 2014-07 부터, 수정주가) → S-2 `trader swing backtest` (비용 인자 필수).
  평가는 **코스피 대비 초과 수익**(거래 순수익 − 같은 기간 코스피). 고르는 기준은 20bp 에서도 코스피를 이기는 것.
  첫 결과(2026-11-30): 개발 구간(2014-07~2024-10)에서 "눌림(60일선 위·5일 −5% 이하) · 보유 20일" 을 골랐지만
  **최종 확인(2024-10~2026-08)에서 코스피 대비 −0.43%(10bp) → 실전 후보 아님**. 조건 없이 20일 보유해도 개발 구간 코스피 대비 +0.84% —
  30종목이 지금 고른 대형주라 생기는 선택 편향의 크기다. 엔진(15:15 청산 등)은 바꾸지 않았다.
  S-2b: 상장 보통주 전체 일봉(`trader ml collect --interval 1d --universe common --since 2014-01-01`, 백엔드 `/api/stocksim/universe`)
  + `--universe-top 300` 으로 다시 검증 (상장폐지 종목은 목록에 없어 빠지는 편향은 남는다).
  S-2b 결과(2026-11-30, 2,548종목·그날 거래대금 상위 300): 조건 없이 사면 코스피 대비 −0.6~−1.3% (30종목 때의 + 는 선택 편향이었다).
  개발 구간 상위 15개가 모두 **과매도(RSI14 < 30)**. 고른 설정 "과매도 · 손절 2·목표 4 ATR, 최대 20일" 이
  **최종 확인 통과** (900건, 코스피 대비 +0.94%@10bp·+0.73%@20bp). walk-forward 2016~2024 합계 +1.19%(2016·2017·2023 은 마이너스),
  이미 본 기간(2026-08-14~11-30, 하락장) −0.21%. 주의: 상장폐지 종목이 빠져 과매도(낙폭 큰 종목 사기)에는 유리하게 기운다.
  동시 보유 한도·자금 배분·같은 날 몰리는 신호는 아직 따지지 않았다. 엔진은 바꾸지 않았다 (스윙 그림자 전략은 사용자 결정 뒤).
  S-3 포트폴리오 시뮬(2026-12-01, `trader swing portfolio`, 1,000만 원·동시 보유 5/10/20·RSI 낮은 순): **실전 후보 아님**.
  개발 구간 연평균 −6.7%/+0.8%/+0.2% (코스피 +2.7%), 최종 확인 +27~28% (코스피 +68%), 최대 낙폭 −49~−65%. 무작위 순서는 더 나쁘다.
  이유: 거래당 평균은 **신호가 한꺼번에 몰린 날(시장 폭락 뒤)** 이 끌어올린다 — 그날 신호 100개 이상인 19일의 2,577건이 평균 +12.3%,
  1~9개인 날은 −1.1%. 계좌는 그날 빈자리만큼만 사서 이 덕을 못 본다. 종목 고르기가 아니라 "시장 전체가 과매도일 때 사기" 효과로 보인다.
  S-4 시장 폭(2026-12-01, `trader swing breadth --sell-tax 0`, ETF 가정): 과매도 비율 10~20% 는 아무 날과 차이 없음.
  **≥ 30%** 는 개발 구간 보유 5·10·20·40일 모두 아무 날보다 낫다 (고른 "≥30% · 40일": 8번 중 7번 이익, 거래당 +3.8%, 무작위 상위 94%).
  최종 확인은 진입 **1번**(2025-04, +19.7%)뿐이라 형식상 통과지만 통계로는 판단 불가. 2014-07 이후 해당 사건은 모두 9번
  (2018-10·2019-08·2020-03·2021-10·2022-01·06·09·2024-08·2025-04, 8번 이익). 계좌 기준 개발 구간 연평균 +2.9%(코스피 +2.7%)·
  최대 낙폭 −22.5%(코스피 −43.9%)·투자 기간 13%. 단독 전략으로는 수익이 작고 1년에 한 번꼴이다.
  재검증(2026-12-01): 종목 일봉을 2002 년까지 이어 받고(data/daily, 2014 판은 data/daily-2014 에 백업) 코스피200 ETF 069500(data/etf)으로
  **미리 정한 "≥30% · 40일" 을 2003-01~2014-06(처음 보는 기간)에서 판단 → 실패** (11번, 거래당 +0.30% vs 아무 날 +2.08%, 무작위 상위 25%,
  2008-09 진입 −29.7%, 계좌 연평균 −0.4% vs 코스피 +12.6%). 폭락 한가운데서 사면 더 빠진다 — 실전 후보 아님.
  참고(사후에 본 것이라 근거 아님): "≥30% · 5일" 은 2003~2014(13번 +2.36%, 무작위 상위 100%)와 2014~(12번 +2.03%)에서 모두 나았다.
  남은 처음 보는 데이터가 없어 확인하려면 앞으로의 실제 기간(그림자 기록)뿐이다. 1년에 한두 번꼴이다.
  **그림자 기록 (2026-12-01, `breadth.py`)**: 엔진이 평일 KST 20:30 이후 하루 한 번 보통주 일봉(백엔드 history 1d, 약 2,500번·몇 분)으로
  그날 과매도 비율을 계산해 engine_state `breadth` 에 남기고, 30% 이상이면 risk_events `BREADTH_SIGNAL`(활동 로그 '시장 폭 신호'). 주문하지 않는다.
  20:30 인 이유: 토스 일봉 종가·거래량에 NXT 애프터마켓(~20:00)이 들어간다 (005930 2026-11-30 일봉 종가 191,100 ≠ 종가 단일가 191,700).
  감시 루프가 별도 작업으로 띄우고 실패는 로그만 (조회 실패 > 5% 면 30분 뒤 다시). 계산은 `swing.breadth` 와 같다 (테스트로 확인). 5일·40일 뒤 성과는 나중에 ETF 일봉으로.
  `trader swing breadth --index-file data/etf/stocks/069500.csv --start 2003-01-02 --holdout-start 2003-01-02 --exclude-from 2014-07-01 --fixed 30,40 --sell-tax 0 …`
- **지수 추세 전략** (2026-12-01, `trader swing trend`, 규칙·기준은 결과 전에 고정): 069500 월말 종가 > 200일선이면 보유, 아니면 현금.
  2003-08~2026-11 **미리 정한 기준으로 실패** — 최대 낙폭 −41.9% (단순 보유 −52.7%의 80%, 기준 2/3 이하 ✗), 연평균 +9.9% (단순 보유 +11.7%, −1.8%p ✓).
  최악의 해(2008 −21.5% vs −38.3%)·변동성(19.4% vs 24.1%)은 줄지만 최대 낙폭은 2026-06~10 하락(−41.9%)에서 나왔다 — 200일선 아래로 내려가기까지 늦어 그대로 맞았다 (2020-03 은 미리 팔아 피함). 매일 판단 변형은 더 나쁘다(비용·잦은 매매).
- **종목 스캐너** (1차 완료 2026-11-27: 외국인·기관 순매수 상위 자동 선정, 아래 "종목 선정"). 다음 후보: 거래대금·변동성 기준 (토스 API 확인 필요).
- **알림** (5단계): 체결·오류·엔진 중단을 텔레그램 등으로.
- AI 는 점수·의견만 낸다. 주문 여부·금액은 규칙 코드(전략 + RiskManager)가 정한다. AI 에 API 키·브로커·게이트웨이를 주지 않는다.
  AI 실패 시 매매하지 않는다.
- **대시보드** (완료): 프론트 `/trader`(로그인 + TOTP) + 백엔드 `/api/trader/**`. 위 "대시보드와 화면 제어" 참고.
