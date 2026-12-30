/** http(s) 주소면 그대로, 아니면 null. 저장된 값을 href 에 넣기 전에 쓴다 (`javascript:` 등 차단) */
export function safeHttpUrl(value: string | null | undefined): string | null {
  const url = value?.trim();
  return url && /^https?:\/\//i.test(url) && URL.canParse(url) ? url : null;
}
