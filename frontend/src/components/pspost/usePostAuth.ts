"use client";

import { useCallback, useEffect, useState } from "react";

import { type Me, getMe, logout as requestLogout } from "@/api/auth";

/**
 * 게시글 화면의 로그인 상태.
 *
 * 버튼을 보여줄지만 정한다. 실제 권한 확인은 백엔드(`requirePostEditor`)가 한다.
 * 확인하지 못하면 로그아웃 상태로 본다.
 */
export function usePostAuth() {
  const [me, setMe] = useState<Me | null>(null);

  const load = useCallback(async () => {
    try {
      setMe(await getMe());
    } catch {
      setMe({ authenticated: false });
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const logout = useCallback(async () => {
    try {
      await requestLogout();
    } finally {
      await load();
    }
  }, [load]);

  return {
    loading: me === null,
    authed: me?.authenticated === true,
    name: me?.name,
    canEdit: me?.authenticated === true && me.canEditPosts === true,
    logout,
  };
}
