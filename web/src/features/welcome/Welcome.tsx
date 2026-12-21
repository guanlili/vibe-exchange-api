import { useMutation } from "@tanstack/react-query";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "../../api/client";
import { jumpToAuthorize } from "../../api/tokendance";
import { useAuth } from "../../components/auth";
import { Dialog } from "../../components/Dialog";
import { useNavigation } from "../../components/navigation";

// 每个账号只引导一次：按 accountId 记 flag，绑定过 Key 的永远不弹
function flagKey(userId: string) {
  return `vibe:welcomed:${userId}`;
}
function hasSeen(userId: string) {
  try {
    return localStorage.getItem(flagKey(userId)) === "1";
  } catch {
    return false;
  }
}
function markSeen(userId: string) {
  try {
    localStorage.setItem(flagKey(userId), "1");
  } catch {
    // 存不进去也只是下次多弹一次，不影响功能
  }
}

/** 进站引导的触发器：会话就绪且未绑 Key、没看过引导时，自动打开 welcome 弹窗。 */
export function WelcomeGate() {
  const { signedIn, userId } = useAuth();
  const { open, panel } = useNavigation();
  const [ready, setReady] = useState("");
  useEffect(() => {
    if (!signedIn || !userId) return;
    setReady(userId);
  }, [signedIn, userId]);
  const status = useQuery({
    queryKey: ["tokendance", ready],
    queryFn: api.tokendanceStatus,
    enabled: !!ready,
    retry: false,
  });
  useEffect(() => {
    if (!ready || panel) return; // 别打断用户正在看的面板（分享/挂牌等）
    const st = status.data;
    if (!st) return;
    if (st.enabled && !st.key.bound && !hasSeen(ready)) open("welcome");
    setReady(""); // 只判定一次，status 刷新不再重复弹
  }, [ready, status.data, panel, open]);
  return null;
}

/** welcome 弹窗本体：panel=welcome 时由 EventPage 挂载。 */
export function WelcomePanel() {
  const { open } = useNavigation();
  const { userId } = useAuth();
  const [note, setNote] = useState("");
  const jump = useMutation({
    mutationFn: jumpToAuthorize,
    onSuccess: (jumped) => {
      if (!jumped) {
        setNote("已经绑定过观猹 Key，直接去玩就行。");
        open("");
      }
    },
    onError: (e: Error) => setNote(e.message),
  });
  // 关闭（点按钮 / Esc / 点遮罩 / 跳走）都算看过引导
  useEffect(
    () => () => {
      if (userId) markSeen(userId);
    },
    [userId],
  );
  return (
    <Dialog title="欢迎来到 2026 Vibe 年度小赏">
      <p>注册登录即领算力币，投给你看好的 AI 作品，收盘瓜分奖金池。</p>
      <p>
        想现场体验作品，要先用你的 Token 钱包结算——领 Token 需要去<b>观猹</b>
        那边登录领取，新用户有 ¥58 体验金。领不领完全自选： 只投票、写评语不需要
        Token。
      </p>
      {note && <p role="alert">{note}</p>}
      <div className="actions">
        <button className="btn alt" onClick={() => open("")}>
          不需要，我只来投票
        </button>
        <button
          className="btn"
          disabled={jump.isPending}
          onClick={() => {
            // 去授权=看过引导。整页跳走不触发卸载钩子，必须在点击瞬间记 flag，
            // 不然跳完回来还会再弹一次
            if (userId) markSeen(userId);
            jump.mutate();
          }}
        >
          {jump.isPending ? "跳转中…" : "去授权领取"}
        </button>
      </div>
    </Dialog>
  );
}
