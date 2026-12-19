import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { AccountForm } from "./AccountForm";
import { useQuery } from "@tanstack/react-query";
import { Amount } from "./Amount";
import { Dialog } from "./Dialog";
import { signIn, signOut, useAuth } from "./auth";
import { useNavigation } from "./navigation";

export function AuthPanel() {
  const { open } = useNavigation();
  const { signedIn, nickname, userId } = useAuth();
  const cache = useQueryClient();
  const demoMode = import.meta.env.VITE_BROWSER_DEMO === "true";
  const wallet = useQuery({
    queryKey: ["wallet"],
    queryFn: api.wallet,
    enabled: signedIn,
    retry: false,
  });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  if (signedIn)
    return (
      <Dialog title="活动钱包">
        <p>
          当前身份：<b>{nickname}</b>
        </p>
        <p>
          用户 ID：<b>{userId}</b>
        </p>
        <p>
          当前余额：<b><Amount value={wallet.data?.balance ?? 0} /></b>　·　已投 {wallet.data?.investedWorks ?? 0} 件作品
        </p>
        <p>改投次数：{wallet.data?.reallocationsUsed ?? 0} / {wallet.data?.reallocationLimit ?? 3}</p>
        <p>演示身份进入活动时获得 3 张百元大钞；百元票只计票、不折现。</p>
        <p>浏览器演示不发放分享奖励、不连接主站账号。所有互动仅在当前页面内存中生效，刷新后重置。</p>
        <div className="actions">
          <button
            className="btn alt"
            onClick={() => {
              signOut();
              void cache.removeQueries({ queryKey: ["tokendance"] });
              void cache.invalidateQueries({ queryKey: ["investorReport"] });
            }}
          >
            退出登录
          </button>
          <button className="btn" onClick={() => open("")}>
            继续逛
          </button>
        </div>
      </Dialog>
    );

  return (
    <Dialog title="登录活动">
      <p>用邮箱和密码登录，或者直接注册一个。每个账号开局 3 张 × 100 票。</p>
      <AccountForm onDone={() => open("")} />
      {error && <p role="alert">{error}</p>}
      <div className="actions">
        <button className="btn alt" onClick={() => open("")}>
          先逛逛大厅
        </button>
      </div>
    </Dialog>
  );
}
