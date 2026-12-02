import { Router } from "express";

import { getCryptoHistory } from "./cryptoHistory.service.js";
import { getCryptoMinuteCandles, getCryptoOrderbook, getCryptoTrades } from "./cryptoMarket.service.js";

/**
 * 코인 시세 — `/api/crypto/**` (공개, 읽기 전용, KRW-BTC·KRW-ETH 만). 자동매매 엔진·검증이 업비트 공개 시세를 이 백엔드를 거쳐 읽는다.
 * 거래소 주문·자산 API 는 없다 (키도 없다).
 */
export const cryptoRouter: Router = Router();

// 원화 일봉 과거 기록 한 페이지 — to=ISO 이전 최대 200개, 오래된 것부터, nextTo 로 이어 받는다
cryptoRouter.get("/crypto/:market/history", async (req, res) => {
  res.json(await getCryptoHistory(req.params.market, req.query.to));
});

// 분봉 한 페이지 — 위와 같은 형식. 기본 1분봉(지표 미리 채우기), unit=240 은 4시간봉(T2 그림자)
cryptoRouter.get("/crypto/:market/candles", async (req, res) => {
  res.json(await getCryptoMinuteCandles(req.params.market, req.query.to, req.query.unit));
});

// 최근 체결 50건 (오래된 것부터, 1초 캐시)
cryptoRouter.get("/crypto/:market/trades", async (req, res) => {
  res.json(await getCryptoTrades(req.params.market));
});

// 호가 (최우선부터, 1초 캐시)
cryptoRouter.get("/crypto/:market/orderbook", async (req, res) => {
  res.json(await getCryptoOrderbook(req.params.market));
});
