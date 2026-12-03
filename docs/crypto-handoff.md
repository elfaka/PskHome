# 코인 자동매매 전환 — 진행 상황 인계 (2026-12-01 기준)

다른 계정·새 세션에서 이 파일 하나로 이어서 진행할 수 있게 정리했다. Claude 의 개인 메모리는 계정 사이에 옮겨지지 않으므로 **결정·진행 상황의 원본은 이 파일과 [`crypto-transition-plan.md`](crypto-transition-plan.md)** 다.
새 세션은 먼저 이 파일 → `crypto-transition-plan.md` → 루트 `CLAUDE.md` → `trader/CLAUDE.md` → `backend/CLAUDE.md` 순서로 읽는다.

## 1. 한 줄 요약

주식(토스·KRX) 자동매매를 **업비트 원화 코인 자동매매**로 바꾸는 중이다. 안전 장치는 재사용하고 시장 부분을 새로 만든다.
P0(정리)·P1(시장 규칙)·P2(업비트 실시세)·P3(전략: C2 주간 목표 비중)·**P4(백엔드·화면)** 까지 끝났고, **다음은 P5(운영 전환)** 이다.
**P5 운영 전환 완료 (2026-12-01 17:49 KST)** — 5eebb3d 재배포(workflow run 성공, 30초 뒤 RestartCount 0 검사 통과), 사용자가 `/trader` "실행 중" 확인. 코인 가상매매가 운영 DB `trader_crypto` 로 돈다. 다음: 가상매매 몇 주 관찰 → 2단계(실계좌) 여부 결정. 업비트 API 키는 2단계 착수 때 사용자가 발급 (출금 권한 없음·허용 IP).

## 2. 사용자 (작업 방식)

- **모든 답변·보고·질문은 한글로.** 영어로 답하면 반복해서 지적받았다.
- 확인 질문은 선택지 창(AskUserQuestion) 대신 **채팅 텍스트**로.
- 오래 걸리는 작업은 끝나면 알려 준다.
- 루트 `CLAUDE.md` 의 순서를 지킨다: 계획 제시 → **승인 뒤 구현** → `.harness/context.md` 작성 → 구현 → 테스트·lint·빌드 → 커밋 → context.md 비우기.
- 검증(백테스트)은 **결과를 보기 전에 규칙·합격 기준을 고정**한다. 사용자가 이 방식을 신뢰한다.
- 결정은 사용자가 한다. 근거가 약하면 그대로 말한다 (좋은 결과도 통계적 한계를 함께 적는다).

## 3. 사용자가 정한 것 (다시 묻지 않는다)

| 날짜 | 결정 |
|---|---|
| 2026-12-01 | **주식 → 코인 전환.** 주식 관련 내용은 백업 후 정리 |
| 2026-12-01 | **안전 장치는 재사용, 시장 부분은 새로** (위험 관리 승인·주문 게이트웨이·중복 방지·킬스위치·DB 선기록·복구·인스턴스 락·PaperBroker 틀·로그인/2단계 인증) |
| 2026-12-01 | 백업 방식: git 보관 브랜치·태그 + 로컬 데이터 폴더 이동 (완료, 4장) |
| 2026-12-01 | P0 → P1 → P2 순서로 진행 승인 (각각 "P0부터 시작", "P1 진행", "P2 진행") |
| 기본값 (사용자가 따로 말하지 않음) | 거래소 **업비트 원화**, 대상 **KRW-BTC·KRW-ETH**, 지금 운영 중인 주식 엔진은 코인 엔진 준비까지 그대로 둠 |
| 2026-12-01 | **P3 전 결정 4건 제안대로 승인** ("제안대로 진행"): ① 안전 규칙 15번 변경 — 목표 비중 전략 경로(손익비 검사 대신 비중 한도·하루 손실·킬스위치·시세 신선도·DB 장애 검사, 손절 없음, 낙폭 −50~−60% 화면 표시) ② BTC·ETH 각 50% 칸 ③ `/stocksim` 유지 ④ 운영 DB 새 `trader_crypto` |
| 이전부터 | 1단계는 가상매매만. 실주문 코드는 사용자 승인 전까지 쓰지 않는다. AI 는 점수만, 주문 여부·금액은 규칙 코드 |

### (해결됨 2026-12-01 — 아래 4건 모두 제안대로 승인. 기록용으로 남긴다)

1. **안전 규칙 15번 변경** — 지금 위험 관리는 "ATR 로 손절·목표를 정하고 비용 차감 손익비가 기준 미만이면 매수 금지" 다.
   C2(주 1회 보유/현금) 는 손절·목표가 없는 전략이라 이 규칙으로는 사지 못한다.
   제안: **목표 비중 전략 경로**를 따로 둔다 — 손익비 검사 대신 종목별·전체 최대 비중, 하루 손실 한도, 킬스위치, 오래된 시세·DB 장애 금지를 그대로 거친다. 손절은 검증한 대로 두지 않는다 (C2 는 최대 낙폭 −50~−60% 를 감수하는 전략임을 화면에 표시).
   **안전 규칙 변경이라 사용자 승인 없이 하지 않는다.**
2. 자금 나누기: BTC·ETH 각 50% 칸 (제안)
3. 공개 `/stocksim` 페이지(사이트의 주식 정보·모의투자 화면, 자동매매와 별개) 유지 여부 — 기본: 유지
4. 운영 DB: 새 DB `trader_crypto` 로 분리 (주식 DB `trader` 는 그대로 보존) — 기본: 새 DB

## 4. 백업 (주식 시절)

| 대상 | 위치 |
|---|---|
| 코드·문서 | 원격 브랜치 `archive/stock-trader` + 태그 `stock-trader-final-20261201` (커밋 bf439d5) |
| 로컬 데이터 (1분봉·일봉·ETF·ML 모델·검증 보고서, 1.7GB) | 개발 PC `trader/data-archive-stock/` (git 밖 — 다른 PC 에는 없다) |
| 운영 DB `trader` | 건드리지 않음 |

주식 시절 검증 결과 요약은 `trader/CLAUDE.md` 의 "주식 시절 요약", 자세한 기록은 보관 브랜치의 같은 파일.

## 5. 근거 — 코인 시험 K-0 (`trader research crypto`)

업비트 KRW-BTC·ETH 일봉 2018-10~2026-11, 수수료 0.05%·슬리피지 20bp, 주 1회(일요일 봉 종가 판단 → 월요일 09:00 시가).

| 규칙 | 결과 |
|---|---|
| **C2 시계열 모멘텀** (28일 수익률 > 0 이면 보유, 아니면 현금) | **BTC·ETH 둘 다 통과.** BTC 샤프 1.28 vs 단순 보유 0.82·최대 낙폭 −51% vs −74%, ETH 1.24 vs 0.75·−60% vs −77%. 뒤 기간(2022-04~)도 우위. 부트스트랩 샤프 개선 확률 BTC 93%·ETH 96% |
| C1 200일선 추세 | ETH 에서 실패 |
| C3 변동성 타깃 50~100% | 낙폭 기준 실패 |

→ **첫 주문 전략은 C2, C1·C3 는 그림자(기록만).** 단, 8년(사이클 2~3번)뿐이라 가상매매 그림자 기록이 필요하다.
다시 돌리기: `cd trader && uv run trader research crypto-collect && uv run trader research crypto --commission-buy 0.0005 --commission-sell 0.0005 --slippage-bps 10`

## 6. 끝난 단계 (커밋)

| 단계 | 커밋 | 내용 |
|---|---|---|
| 백업·K-0 | 0e2cdd7 | 주식 데이터 보관 폴더, K-0 결과 기록 |
| **P0 정리** | 924652d | 주식 전용 코드 삭제 (ML·스윙 검증·종목 자동 선정·시장 폭·수급/VIX 맥락·장중 점수 전략·토스 피드, 백엔드 연구용 주식 조회). 코인 시험 → `trader/src/trader/research/`. 네트워크 모듈 → `marketdata/backend_client.py` (GET 만). 백엔드 `modules/crypto` 신설. `ma_cross` 는 엔진 통합 확인용으로 P3 까지 남김 |
| **P1 시장 규칙** | 7910add | `trader/src/trader/market.py` — 하루 경계 KST 09:00, 업비트 호가 단위 표, 최소 주문 5,000원, 수량 소수 8자리, 마켓 코드 KRW-XXX. 24시간(장 시간·진입 마감·장마감 청산 제거), 상·하한가 제거, DB 마이그레이션 0003 (수량 `DECIMAL(28,8)`). 운영 설정(TUNABLE)에서 entry_cutoff·eod_exit·universe_* 제거 |
| **P2 업비트 실시세** | 25fdbc9 | 백엔드 `GET /api/crypto/:market/{trades,orderbook,candles,history}` (업비트 공개 시세, 키 없음, 공용 호출 간격 120ms, 1초 캐시). 엔진 `feed=upbit` (`marketdata/upbit_feed.py`, 2초 폴링, 체결 번호로 중복 제거), 기동 때 백엔드 1분봉으로 지표 미리 채우기 |
| CI 수정 | 41c0463, 51be455 | 합성 시세 한 틱을 가격의 0.1% 로 (1,000원이면 ATR 이 비용보다 작아 모든 매수가 막혔다), 수량 컬럼 기대값 28,8, 화면 설정 우선 테스트 허용 폭 |
| CI 진단 | c590213 | 테스트가 실패하면 실패한 테스트 이름·메시지를 GitHub 주석으로 남긴다 (작업 로그는 로그인해야 보이지만 주석은 공개 API `repos/elfaka/PskHome/check-runs/<id>/annotations` 로 읽힌다) |
| **P3 전략** | (이 문서와 같은 커밋) | 주간 목표 비중 `strategy/weekly.py` (C2 주문, C1·C3 그림자, 검증 코드와 같은 값) + `rebalance.py` (주·일봉 확인·칸 수량·밴드 10%p) + 엔진 `_weekly_step` (월요일 09:00 KST 이후, 같은 주 늦게라도 한 번·late 표시, 거부 시 5분 뒤 재시도, 주문 ID 신호 시각 = 그 주 월요일 09:00) + 위험 관리 목표 비중 경로(`OrderRequest.rebalance`, 비중 한도 2종 `risk_max_symbol_weight`·`risk_max_total_weight`). 운영 기본 전략 `c2_momentum,c1_trend,c3_vol`. `ma_cross` 는 엔진 통합 테스트용으로만 남김 |
| 체결 번호 | a957c94 | 업비트 체결 번호(17자리)를 문자열로 — JS 숫자로 읽으면 `…0001` 이 `…0000` 이 되어 체결이 누락될 수 있었다. **운영 배포 확인함** |

확인된 것: 운영 백엔드 실시세로 엔진 피드를 20초 돌려 BTC 12건·ETH 30건 시세가 호가와 함께 들어왔다.

## 7. 지금 상태 (2026-12-01 15:50 KST 무렵)

- `main` = `feat/trader` = **51be455** (push 완료). 백엔드는 main push 때 자동 배포된다 (최신 반영됨).
- **Trader Engine CI (51be455) 결과 확인 필요** (이 문서를 쓸 때 테스트 실행 중). 직전 실패(41c0463)는 `test_db_settings_win_over_env_and_apply_live` 하나(매수 금액 501,861원 > 허용 501,000원)였고 51be455 에서 허용 폭을 49만~51만으로 넓혔다.
  확인: GitHub Actions "Trader Engine" 또는 `curl https://api.github.com/repos/elfaka/PskHome/commits/<sha>/check-runs` → 실패면 `.../check-runs/<id>/annotations` 에 실패한 테스트 이름·메시지가 있다.
  이 문서 커밋은 `trader/**` 를 바꾸지 않아 Trader Engine CI 를 새로 돌리지 않는다.
- 운영 엔진 서버는 ④ 엔진 배포 전까지 예전 주식 이미지로 가상매매 중이다. 대시보드는 16:52 부터 `trader_crypto` 를 읽어 ④ 마이그레이션 전까지 오류가 난다.
- **`/trader` 운영 화면에서 설정을 바꾸지 않는다 (④·⑤ 전까지)** — 대시보드 DB 에 아직 테이블·쓰기 권한이 없다.
- **⚠️ 프로젝트 Stop 훅(`.claude/settings.json`)이 Claude 의 턴이 끝날 때마다 작업 브랜치를 main 에 fast-forward 하고 `git push origin main` 한다.**
  feat/trader 에만 push 해도 턴이 끝나면 main 에 반영된다 (backend/**·frontend/** 가 바뀌었으면 자동 배포). main 에 넣으면 안 되는 작업은 커밋하지 않거나 다른 브랜치에서 한다.
  이 훅 때문에 P4 는 2026-12-01 16:44, P5 준비는 16:52 에 main 에 반영됐다 (사용자 결정 (A) 'main 은 P5 와 같이' 와 달랐다 — 사용자에게 알림).
  Trader Engine CI 는 main push·PR 에서만 돈다. 백엔드·프론트 테스트는 로컬에서 다 돈다.
- P3 커밋(e8955b0) Trader Engine CI **통과** (test·build, 새 MySQL 테스트 `tests/test_weekly_mysql.py` 포함). GitHub 비로그인 API 는 시간당 60회 한도라 CI 를 촘촘히 조회하지 않는다.
- 로컬(개발 PC): Docker 가 응답하지 않아 MySQL 통합 테스트(`tests/*_mysql.py`)를 못 돌린다 → **CI 가 MySQL 테스트를 돌린다.** 로컬에서는 `pytest -q $(ls tests/test_*.py | grep -v _mysql)` + ruff + mypy.

## 8. 다음 할 일

### P3 전략 — 완료 (2026-12-01)
- 주의: 운영 설정에 `risk_max_symbol_weight`(2종목이면 0.5 이상)·`risk_max_total_weight`(1) 가 필수가 됐다. 리밸런싱 매수 1건은 칸 크기(평가금액 / 종목 수)까지 커지므로
  `risk_max_order_value`·`risk_max_position_value` 를 그 이상으로 둬야 한다 (아니면 MAX_ORDER_VALUE 로 거부). 개발 PC `trader/.env` 에도 두 키를 넣어야 `trader run` 이 뜬다.
- 검증과 다른 점: 검증은 코인마다 따로 굴렸지만 엔진은 전체 평가금액 / 종목 수 로 칸을 잡아, 두 코인을 보유 중이면 매주 밴드 밖으로 벌어질 때 50:50 쪽으로 다시 맞춘다.

### P4 화면 — 완료 (2026-12-01, feat/trader 에만)
- 백엔드: 장 구간 제거·시세 끊김 경고 24시간, "오늘"·차트 거래일 KST 09:00(= UTC 자정), 마켓 코드 `KRW-XXX`, 설정 키를 엔진 TUNABLE 과 같게(예전 키는 저장·되돌리기 때 버림),
  `GET /api/trader/weekly`(주간 판단), 점수 추이·종목 선정·시장 폭 제거, 전략 ID 에 숫자 허용(`c2_momentum` 을 400 으로 거부하던 정규식)
- 프론트: 거래일·24시간 표시, `formatQty`(소수 8자리), 주간 판단 패널(손절 없음 안내 상시), 비중 한도 설정, 장중 시각·종목 선정 설정 제거, 시간대 막대 24시간, 마켓 이름(비트코인·이더리움)
- 브라우저 확인은 못 했다 (로컬에 엔진 DB 가 없다) — P5 운영 전환 뒤 실제 화면으로 확인한다

### P5 운영 전환 — 코드 준비 완료 (2026-12-01), 서버 작업은 사용자
- 사용자 결정 (2026-12-01, "권장안대로 시작"): **기존 계정 3개 그대로 + `trader_crypto` 권한만 추가**, **준비되는 대로 바로 켠다** (첫 판단은 이번 주 늦은 판단)
- 첫 운영 설정 (승인): 시작 현금 1,000만 · 수수료 0.05%/0.05% · 세율 0 · 슬리피지 10bp · 1회 주문·종목 보유 한도 600만 · 비중 0.5/1 · 하루 손실 50만 · 1분봉 매수 금액 100만
- 준비한 것: `trader/db/create_crypto_db.sql`·`grant_web_control_crypto.sql`, `server/trader.env.example`(코인용), `server/docker-compose-trader.yaml`(feed=upbit, 백엔드 주소),
  `server/docker-compose-be.yaml`(대시보드 DB `/trader_crypto`), `trader/tests/test_server_env_example.py`(예시가 엔진 검증을 통과하는지)
- **서버 순서는 `trader/README.md` "코인 운영 전환 (P5)" 표** (① SQL → ② trader.env → ③ main 반영 → ④ 엔진 배포 → ⑤ 화면 권한 SQL → ⑥ 확인)
- 2026-12-01 첫 배포 뒤 엔진이 기동하자마자 죽었다 (numpy 가 운영 의존성에 없어 ImportError → 재시작 반복, 상태 신호 없음). numpy 를 운영 의존성으로 옮기고 `tests/test_runtime_deps.py`·배포 검사(30초 뒤 RestartCount 0) 추가 — 다시 배포해야 한다
- 엔진 배포 워크플로는 **main 에서만** 이미지를 빌드·배포한다 (build 의 `github.ref == refs/heads/main`). 그래서 main 반영이 엔진 배포보다 먼저다

### 이후
- **분봉 ML 시험 진행 (2026-12-02)**: M-0·M-1 수집 완료 (BTC 478.8만·ETH 463.7만 1분봉, 2017-09-25~), 기간 확정 (계획서 5장),
  M-2 데이터셋 완료 — `trader research crypto-ml-dataset` → `trader/data/research/crypto-ml-dataset-<시각>/` (git 밖).
  M-3 기준선 완료 — `trader research crypto-ml-baseline`: 규칙만 8개 조합 모두 거래당 −0.30~−0.35% (비용 전 ≈ 0, 계획서 5-1). 
  M-4 ML 검증 완료 — **4개(BTC·ETH × S·D) 모두 탈락** (최종 1년 거래 0~6건, 계획서 5-3). C2 만 유지, M-5 안 함. 다음 방향은 사용자와 다시 정한다.
- **중간 주기(4시간봉·일봉) 추세 시험 계획 (2026-12-02, 승인 대기)**: [`crypto-swing-plan.md`](crypto-swing-plan.md) — 받아 둔 1분봉을 묶어 T1 4시간 돌파·T2 4시간 EMA·T3 일봉 돌파 vs 보유 vs C2, C2 와 반반 섞기가 C2 만보다 나은지. ML 은 W-1 결과를 보고 선택.
  W-0·W-1 완료 — **T2 4시간 EMA20>EMA60 만 합격** (C2 와 반반 섞으면 샤프↑·낙폭 BTC −51→−44%, ETH −59→−47%, 단 ETH 2022-04 이후는 거의 같다). 계획서 6-1. W-2(ML)는 권하지 않음.
- **T2 그림자 연결 (2026-12-02 승인, G-0 조회·G-1 엔진·G-2 화면 구현 — 업비트 4시간봉 대조 통과(종가 전부 일치) → G-3 엔진 재배포 완료·12-03 화면에서 BTC·ETH 모두 현금 확인 → 남은 것: G-4 점검 (2026-12-30 무렵))**: [`crypto-t2-shadow-plan.md`](crypto-t2-shadow-plan.md) — 백엔드 4시간봉 조회(unit=240) → 엔진 `t2_ema4h` 그림자(주문 없음) → 화면 → 4주 뒤 검증 코드와 판단 일치 점검. 주문 전환(W-4)은 별도 승인.
  M-2 요약: 비용 필터를 넘는 후보의 평균 순수익이 모든 묶음에서 약 −0.3% (10bp) — 규칙만으로는 비용을 못 넘는다 (겹침 처리 전, 최종 구간 성과는 보지 않음).
- **분봉 ML 시험 계획 (2026-12-02 승인)**: [`crypto-ml-plan.md`](crypto-ml-plan.md) — BTC·ETH 분봉, 규칙(돌파·눌림목) + LightGBM 필터, 트리플 배리어(비용 차감), 시간 순서 검증·최종 확인 1회, 합격 기준 고정. 사용자가 공유한 ChatGPT 설계안의 좋은 부분 반영, 알트코인은 나중. 사용자 질문 맥락: 이번 주 C2 가 현금이라 거래가 없자 "지금부터 거래"·"ML 투입" 을 물었다 (검증 안 된 규칙으로 바로 주문하지 않기로 설명)
- 가상매매 몇 주 → 실계좌 조건 (`trader/CLAUDE.md` "이후 단계"). 업비트 API 키는 사용자가 **출금 권한 없이**·허용 IP 지정으로 발급
- LLM 공시/뉴스 점수 시험은 주식 시절 계획이었다 — 코인용으로 다시 정할지 사용자에게 묻는다 (Anthropic API 키가 이 PC 에 없었다)

## 9. 작업할 때 알아 둘 것

- **push 하면 백엔드·프론트는 자동 배포**된다 (`main` 의 backend/**·frontend/** 변경). 주식 엔진이 돌던 시절에는 장중 push 를 피했다 — 코인 엔진이 운영에 올라간 뒤에는 24시간이라 백엔드 재배포 순간 시세가 잠깐 끊긴다는 점만 알린다.
- push: `git push origin feat/trader` (턴이 끝나면 Stop 훅이 main 에도 반영한다 — 7장).
- 엔진 패키지의 네트워크는 `marketdata/backend_client.py` 하나, GET 만 (`tests/test_no_bypass.py` 가 막는다). 거래소에 직접 연결하지 않는다.
- 업비트 호출 한도는 운영 서버 공인 IP 기준 — 백엔드 `modules/crypto/throttle.ts` 간격과 캐시를 지킨다. 429 는 `[upbit] 429 rate limited: <경로>` 로그.
- 업비트 호가 단위 표(`market.TICKS`)는 착수 시점 공개 정보다 — **실계좌 전에 공식 문서로 다시 확인**.
- 합성 시세(`feed=synthetic`) 한 틱은 가격의 0.1% (기본 100,000원) — 작으면 ATR 이 비용보다 작아 매수가 전부 막힌다.
- Windows 개발 PC: 콘솔이 cp949 라 한글 출력 시 `PYTHONIOENCODING=utf-8`, 일부 파일은 CRLF. 엔진은 `uv` 로 (`uv run ...`).
- 검증 데이터 `trader/data/crypto/` 는 git 밖 — 새 PC 에서는 `uv run trader research crypto-collect` 로 다시 받는다 (운영 백엔드 경유, 키 불필요).
