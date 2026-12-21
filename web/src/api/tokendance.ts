import { api } from "./client";

// 与「我的」页共用同一个 sessionStorage 键：授权回来后那边能接上续绑流程
export const TD_STATE_KEY = "vibe:tokendance:state";

/** 跳观猹授权页。已绑定返回 false（不跳转），正常发起返回 true（整页跳走）。 */
export async function jumpToAuthorize(): Promise<boolean> {
  const data = await api.tokendanceAuthorize("auto");
  if (data.alreadyBound) return false;
  try {
    sessionStorage.setItem(TD_STATE_KEY, data.state);
  } catch {
    // 隐私模式下 sessionStorage 可能不可写，退回内存态（同页不重载也能用）
  }
  window.location.assign(data.authUrl);
  return true;
}
