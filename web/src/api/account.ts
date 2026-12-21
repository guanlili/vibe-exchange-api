import { signIn } from "../components/auth";
import { clearInviteRef, readInviteRef } from "./invite";

/** 自建账号：邮箱 + 密码。不依赖任何第三方登录。 */
export type Session = {
  token: string;
  userId: string;
  nickname: string;
  balance: number;
  /** 这次是靠邀请链接来的，且双向奖励已入账：值是「我拿到了几张」 */
  inviteGranted?: number;
};

export type Credentials = {
  email: string | null;
  hasPassword: boolean;
  passwordUpdatedAt: string | null;
};

const EVENT = "vibe-2026";
const BASE = `/api/v1/events/${EVENT}`;

function deviceId(): string {
  try {
    const key = "vibe-device";
    const known = localStorage.getItem(key);
    if (known) return known;
    const fresh =
      typeof crypto !== "undefined" && "randomUUID" in crypto
        ? crypto.randomUUID()
        : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
    localStorage.setItem(key, fresh);
    return fresh;
  } catch {
    return "";
  }
}

async function post<T>(path: string, body: unknown, token = ""): Promise<T> {
  const headers: Record<string, string> = { "content-type": "application/json" };
  if (token) headers.authorization = `Bearer ${token}`;
  const device = deviceId();
  if (device) headers["x-device-id"] = device;
  const r = await fetch(`${BASE}${path}`, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
  });
  const j = await r.json().catch(() => null);
  if (!r.ok || !j?.data) throw new Error(j?.error?.message ?? "请求失败，请稍后重试");
  return j.data as T;
}

export function registerAccount(input: {
  email: string;
  password: string;
  nickname?: string;
  /** 手填的邀请码优先；没填就用链接里带下来的 ref */
  inviteCode?: string;
}): Promise<Session> {
  // 点邀请链接进来的新用户：把 ref 换成邀请码一起提交，后端据此给双方各发 300 算力币
  const inviteCode = input.inviteCode?.trim() || readInviteRef();
  return post<Session>("/auth/register", { ...input, inviteCode }).then(
    (session) => {
      if (session.inviteGranted) clearInviteRef();
      return session;
    },
  );
}

export function loginAccount(email: string, password: string): Promise<Session> {
  return post<Session>("/auth/login", { email, password });
}

/** 找回密码第一步：把 6 位验证码发到邮箱。邮箱没注册过也回成功，前端不要据此提示「账号不存在」。 */
export function forgotPassword(email: string): Promise<{ sent: boolean; expiresInMinutes: number }> {
  return post<{ sent: boolean; expiresInMinutes: number }>("/auth/password/forgot", { email });
}

/** 找回密码第二步：验证码换新密码，成功直接拿到登录态。 */
export function resetPassword(email: string, code: string, password: string): Promise<Session> {
  return post<Session>("/auth/password/reset", { email, code, password });
}

export function readCredentials(token: string): Promise<Credentials> {
  return fetch(`${BASE}/auth/credentials`, {
    headers: { authorization: `Bearer ${token}` },
  })
    .then((r) => r.json())
    .then((j) => {
      if (!j?.data) throw new Error(j?.error?.message ?? "读取账号信息失败");
      return j.data as Credentials;
    });
}

export function saveCredentials(
  token: string,
  email: string,
  password: string,
): Promise<Credentials> {
  return post<Credentials>("/auth/credentials", { email, password }, token);
}

/** 登录/注册成功后的统一收尾：写会话 + 清缓存（由调用方负责清缓存）。 */
export function applySession(session: Session) {
  signIn(session.token, session.nickname, session.userId);
}
