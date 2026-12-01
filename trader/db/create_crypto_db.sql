-- ─────────────────────────────────────────────────────────────────────────────
-- 코인 자동매매(P5) — 운영 DB(pskhome-db-1)에 새 DB trader_crypto 를 만들고,
-- 이미 있는 trader 계정 3개(create_users.sql 로 만든 것)에 같은 범위의 권한을 더한다.
-- (사용자 결정 2026-12-01: 계정·비밀번호는 그대로 쓴다)
--
-- ⚠️ 이 파일은 사용자가 직접 실행한다. 엔진·CI·배포 스크립트는 실행하지 않는다.
-- ⚠️ 주식 시절 DB trader 와 그 권한은 건드리지 않는다 (보존). 다른 데이터베이스(page 등)에도 아무 권한을 주지 않는다.
-- ⚠️ 비밀번호를 바꾸지 않는다 — 이 파일에는 비밀번호가 없다.
--
-- 실행 예 (서버에서):
--   docker exec -i pskhome-db-1 mysql -uroot -p < create_crypto_db.sql
--
-- 그다음 순서: server/trader.env 의 DB 이름을 trader_crypto 로 → main 반영 → 엔진 배포(마이그레이션)
--             → grant_web_control_crypto.sql (테이블이 생긴 뒤에만 실행할 수 있다)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE DATABASE IF NOT EXISTS trader_crypto
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_0900_ai_ci;

-- 1) 마이그레이션 전용: 스키마 변경 (alembic upgrade 때만)
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX, REFERENCES
  ON trader_crypto.* TO 'trader_migrate'@'172.26.%';

-- 2) 엔진: 데이터 읽기·쓰기만 (DDL 없음)
GRANT SELECT, INSERT, UPDATE, DELETE ON trader_crypto.* TO 'trader_app'@'172.26.%';

-- 3) 대시보드: 읽기 전용 (화면 조작용 쓰기는 마이그레이션 뒤 grant_web_control_crypto.sql)
GRANT SELECT ON trader_crypto.* TO 'trader_web'@'172.26.%';

-- 확인 — trader.* 권한은 그대로, trader_crypto.* 권한이 더해졌는지 본다
SHOW GRANTS FOR 'trader_migrate'@'172.26.%';
SHOW GRANTS FOR 'trader_app'@'172.26.%';
SHOW GRANTS FOR 'trader_web'@'172.26.%';
