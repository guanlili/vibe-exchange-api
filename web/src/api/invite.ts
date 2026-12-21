/**
 * 邀请归因：从 `?ref=<code>` 里抓住邀请码存本地，注册/一键进入时带给后端。
 *
 * 为什么存 localStorage 而不是只放在状态里：微信里点开链接后经常先跳一层
 * 「在浏览器中打开」，路由状态会丢，但同域 localStorage 还在。
 * 奖励发完就清掉，免得同一台设备后来开的新号也被归到同一个人头上。
 */
const KEY = "vibe-invite-ref";

export function captureInviteRef(): void {
  try {
    const ref = new URLSearchParams(window.location.search).get("ref");
    if (!ref) return;
    localStorage.setItem(KEY, ref.trim().slice(0, 120));
  } catch {
    // 隐私模式禁用了 localStorage：归因丢一次，不影响注册
  }
}

export function readInviteRef(): string {
  try {
    return localStorage.getItem(KEY) ?? "";
  } catch {
    return "";
  }
}

export function clearInviteRef(): void {
  try {
    localStorage.removeItem(KEY);
  } catch {
    // 同上
  }
}
