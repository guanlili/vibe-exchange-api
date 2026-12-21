import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  forgotPassword,
  loginAccount,
  registerAccount,
  resetPassword,
  applySession,
} from "../api/account";
import { readInviteRef } from "../api/invite";
import styles from "./AccountForm.module.css";

type Mode = "login" | "register" | "forgot";

/** 邮箱密码登录/注册/找回密码。活动内唯一账号入口，不依赖主站。 */
export function AccountForm({
  title = "登录活动",
  hint,
  onDone,
}: {
  title?: string;
  hint?: string;
  onDone?: () => void;
}) {
  const cache = useQueryClient();
  const [mode, setMode] = useState<Mode>("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [nickname, setNickname] = useState("");
  const [invite, setInvite] = useState(() => readInviteRef());
  const [code, setCode] = useState("");
  const [codeSent, setCodeSent] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  function switchMode(next: Mode) {
    setMode(next);
    setError("");
    setNote("");
    setCode("");
    setCodeSent(false);
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      if (mode === "forgot" && !codeSent) {
        const sent = await forgotPassword(email.trim());
        setCodeSent(true);
        setNote(`验证码已发到 ${email.trim()}，${sent.expiresInMinutes} 分钟内有效。没收到先看垃圾箱。`);
        return;
      }

      const session =
        mode === "login"
          ? await loginAccount(email.trim(), password)
          : mode === "register"
            ? await registerAccount({
                email: email.trim(),
                password,
                nickname: nickname.trim(),
                inviteCode: invite.trim(),
              })
            : await resetPassword(email.trim(), code.trim(), password);

      applySession(session);
      if (session.inviteGranted) {
        setNote(`邀请奖励已入账 ${session.inviteGranted} 张，邀请你的朋友也拿到了 ${session.inviteGranted} 张。`);
      }
      for (const key of [["wallet"], ["investorReport"], ["myWorks"], ["walletLedger"]])
        void cache.invalidateQueries({ queryKey: key });
      onDone?.();
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作失败，请稍后重试");
    } finally {
      setBusy(false);
    }
  }

  const submitLabel = busy
    ? "处理中…"
    : mode === "login"
      ? title
      : mode === "register"
        ? "注册并领 300 算力币"
        : codeSent
          ? "重置密码并登录"
          : "发送验证码";

  return (
    <form className={styles.form} onSubmit={submit}>
      <div className={styles.tabs} role="tablist" aria-label="登录方式">
        <button
          type="button"
          role="tab"
          aria-selected={mode === "login"}
          className={mode === "login" ? styles.tabOn : styles.tab}
          onClick={() => switchMode("login")}
        >
          登录
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === "register"}
          className={mode === "register" ? styles.tabOn : styles.tab}
          onClick={() => switchMode("register")}
        >
          注册
        </button>
      </div>

      <label className={styles.field}>
        <span>邮箱</span>
        <input
          type="email"
          autoComplete="email"
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="you@example.com"
        />
      </label>

      {mode === "forgot" && codeSent && (
        <label className={styles.field}>
          <span>验证码</span>
          <input
            type="text"
            inputMode="numeric"
            autoComplete="one-time-code"
            required
            maxLength={6}
            value={code}
            onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
            placeholder="邮件里的 6 位数字"
          />
        </label>
      )}

      {(mode !== "forgot" || codeSent) && (
        <label className={styles.field}>
          <span>{mode === "forgot" ? "新密码" : "密码"}</span>
          <input
            type="password"
            autoComplete={mode === "login" ? "current-password" : "new-password"}
            required
            minLength={8}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="至少 8 位，含字母和数字"
          />
        </label>
      )}

      {mode === "register" && (
        <label className={styles.field}>
          <span>邀请码（选填）</span>
          <input
            type="text"
            autoComplete="off"
            maxLength={120}
            value={invite}
            onChange={(e) => setInvite(e.target.value)}
            placeholder="朋友给你的邀请码，没有就留空"
          />
        </label>
      )}

      {mode === "register" && (
        <label className={styles.field}>
          <span>昵称（选填）</span>
          <input
            type="text"
            maxLength={16}
            value={nickname}
            onChange={(e) => setNickname(e.target.value)}
            placeholder="不填就随机起个名字，如「竹林观察员」"
          />
        </label>
      )}

      <button className="btn" type="submit" disabled={busy}>
        {submitLabel}
      </button>

      {mode === "forgot" ? (
        <button type="button" className={styles.tab} onClick={() => switchMode("login")}>
          返回登录
        </button>
      ) : (
        <button type="button" className={styles.tab} onClick={() => switchMode("forgot")}>
          忘记密码？
        </button>
      )}

      {mode === "forgot" && !codeSent && (
        <p className={styles.hint}>填注册邮箱，我们发一封带 6 位验证码的信；改完密码直接登录。</p>
      )}
      {mode === "register" && (invite.trim() || readInviteRef()) && (
        <p className={styles.hint}>
          带邀请码注册成功，你和朋友各得 300 算力币（1 算力币 = 1 票）。邀请码不对就用不了，不会影响正常注册。
        </p>
      )}
      {note && <p className={styles.hint}>{note}</p>}
      {hint && mode !== "forgot" && <p className={styles.hint}>{hint}</p>}
      {error && (
        <p className={styles.error} role="alert">
          {error}
        </p>
      )}
    </form>
  );
}
