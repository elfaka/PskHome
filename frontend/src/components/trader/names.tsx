"use client";

import { createContext, useContext } from "react";

/**
 * 마켓 코드 → 이름 ("비트코인 KRW-BTC"). 이름을 모르는 마켓은 코드만 보인다.
 */
export const COIN_NAMES: Record<string, string> = {
  "KRW-BTC": "비트코인",
  "KRW-ETH": "이더리움",
};

const Ctx = createContext<Record<string, string>>(COIN_NAMES);

export const SymbolNamesProvider = Ctx.Provider;

export function useSymbolName(): (symbol: string | null | undefined) => string | null {
  const names = useContext(Ctx);
  return (symbol) => (symbol ? (names[symbol] ?? null) : null);
}

/** "비트코인 KRW-BTC" — 이름이 없으면 코드만 */
export function SymbolText({ symbol, className }: { symbol: string | null | undefined; className?: string }) {
  const name = useSymbolName()(symbol);
  if (!symbol) return <span className={className}>—</span>;
  return (
    <span className={className}>
      {name ? (
        <>
          <span className="text-fg">{name}</span> <span className="text-fg-subtle tabular-nums">{symbol}</span>
        </>
      ) : (
        <span className="tabular-nums text-fg">{symbol}</span>
      )}
    </span>
  );
}
