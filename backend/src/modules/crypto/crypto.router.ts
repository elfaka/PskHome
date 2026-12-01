import { Router } from "express";

import { getCryptoHistory } from "./cryptoHistory.service.js";

/**
 * 코인 시세 — `/api/crypto/**` (공개, 읽기 전용). 자동매매 엔진·검증이 업비트 공개 시세를 이 백엔드를 거쳐 읽는다.
 * 거래소 주문·자산 API 는 없다 (키도 없다).
 */
export const cryptoRouter: Router = Router();

// 원화 일봉 과거 기록 한 페이지 (KRW-BTC·KRW-ETH) — to=ISO 이전 최대 200개, 오래된 것부터, nextTo 로 이어 받는다
cryptoRouter.get("/crypto/:market/history", async (req, res) => {
  res.json(await getCryptoHistory(req.params.market, req.query.to));
});
