import createClient from "openapi-fetch";
import type { components, paths, operations } from "./schema";
import { signIn } from "../components/auth";
import { newId } from "./ids";

// 不是每个 200 都带 JSON 体（比如结算导出的 CSV 就是裸 Response），
// 所以先取出 200 的 content，取不到就退化成 never，避免整片类型被拖垮
type OkContent<K extends keyof operations> =
  operations[K]["responses"] extends Record<200, infer R>
    ? R extends { content: { "application/json": infer C } }
      ? C
      : never
    : never;
type Data<K extends keyof operations> =
  OkContent<K> extends { data: infer D } ? D : never;
// 大厅/榜单一次拉多少件（后端上限 50）
export const PAGE_SIZE = 24;

export type Rankings = Data<"getRankings">;
export type Work = Data<"getWork">;
export type WorkPage = Data<"listWorks">;
export type Feed = Data<"getFeed">;
export type OrderFeed = Data<"getFeed">["items"];
export type InvestResult = Data<"invest">;
export type InvestorReport = Data<"investorReport">;
export type Wallet = Data<"wallet">;
export type WalletLedger = Data<"walletLedger">;
export type MyWork = Data<"myWorks">[number];
export type ReallocateResult = Data<"reallocate">;
export type Market = Data<"getMarket">;
export type Awards = Data<"getAwards">;
export type RulesCopy = Data<"get_read_rules_copy">;
export type CreateWorkInput = {
  title: string;
  description: string;
  category: string;
  coverUrl: string;
  demoUrl: string;
  videoUrl?: string | null;
  tokenPay: boolean;
  /** 观猹专项奖：参评才带这两个字段，appUrl 登记后不可改 */
  tokendanceTrack: boolean;
  appUrl?: string | null;
  modelSlug?: string | null;
};
export type Filters = Pick<
  NonNullable<operations["listWorks"]["parameters"]["query"]>,
  "q" | "category"
>;
function authToken() {
  try {
    return localStorage.getItem("vibe-token") ?? "";
  } catch {
    return "";
  }
}
const client = createClient<paths>({
  baseUrl: import.meta.env.VITE_API_ORIGIN ?? "",
  // 会话令牌统一注入；若令牌失效（后端重启等），静默重建身份并重试一次
  fetch: async (input: Request, init?: RequestInit): Promise<Response> => {
    // openapi-fetch 把 content-type 写在 Request 自身的 headers 里，
    // 若这里只拿 init.headers 重建请求，会把 content-type 丢掉，
    // 后端收到裸 bytes 直接 400（分享核销就是这么挂的）。
    const template = input instanceof Request ? input.clone() : null;
    const send = (token: string) => {
      if (template) {
        const req = template.clone();
        if (token) req.headers.set("authorization", `Bearer ${token}`);
        return fetch(req);
      }
      const headers = new Headers(init?.headers);
      if (token) headers.set("authorization", `Bearer ${token}`);
      return fetch(input, { ...init, headers });
    };
    const token = authToken();
    let res = await send(token);
    if (res.status === 401 && token && !input.url.includes("/auth/session")) {
      try {
        const fresh = await authSession();
        signIn(fresh.token, fresh.nickname, fresh.userId);
        res = await send(fresh.token);
      } catch {
        // 恢复失败则原样返回 401
      }
    }
    return res;
  },
});
const path = { eventId: "vibe-2026" };
const base = "/api/v1/events/{eventId}" as const;
const browserOnlyDemo = import.meta.env.VITE_BROWSER_DEMO === "true";
const browserDemo = browserOnlyDemo
  ? (await import("./browser-demo")).browserDemo
  : undefined;
export type Session = {
  token: string;
  userId: string;
  nickname: string;
  balance: number;
};
/** 一键进入活动：带令牌则恢复身份，否则自动创建活动用户 */
export async function authSession(): Promise<Session> {
  if (browserDemo) return browserDemo.authSession();
  let token = "";
  try {
    token = localStorage.getItem("vibe-token") ?? "";
  } catch {
    // 忽略存储读取失败
  }
  const r = await fetch(`/api/v1/events/${path.eventId}/auth/session`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      ...(token ? { authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({}),
  });
  const j = await r.json();
  if (!r.ok || !j?.data) throw new Error(j?.error?.message ?? "未能进入活动");
  return j.data;
}
async function unwrap<T>(
  request: Promise<{
    data?: { data: T };
    error?: { error: { message: string } };
  }>,
) {
  const { data, error } = await request;
  if (!data) throw new Error(error?.error.message ?? "数据暂时不可用");
  return data.data;
}
export const api = {
  market: () =>
    browserDemo
      ? Promise.resolve(browserDemo.market())
      : unwrap(client.GET(`${base}/market`, { params: { path } })),
  feed: () =>
    browserDemo
      ? Promise.resolve(browserDemo.feed())
      : unwrap(client.GET(`${base}/feed`, { params: { path } })),
  rankings: () =>
    browserDemo
      ? Promise.resolve(browserDemo.rankings())
      : unwrap(
          client.GET(`${base}/rankings`, {
            params: { path, query: { board: "main" } },
          }),
        ),
  // 规则文案不进 demo 兜底：静态预览里拿不到就用页面自带的默认文案，别让它白屏
  rulesCopy: () =>
    unwrap(client.GET(`${base}/rules/content`, { params: { path } })),
  awards: () =>
    browserDemo
      ? Promise.resolve(browserDemo.awards())
      : unwrap(client.GET(`${base}/awards`, { params: { path } })),
  work: (workId: string) =>
    browserDemo
      ? Promise.resolve(browserDemo.work(workId))
      : unwrap(
          client.GET(`${base}/works/{workId}`, {
            params: { path: { ...path, workId } },
          }),
        ),
  list: (filters: Filters, cursor?: string) =>
    browserDemo
      ? Promise.resolve(browserDemo.list(filters, cursor))
      : unwrap(
          client.GET(`${base}/works`, {
            // 一次 24 件：大厅的洗牌只在一页内生效，页太小会让第 N 页之后的作品
            // 永远沉在后面（作品超 12 件时 12 这个值就不够用了）。后端上限 50。
            params: { path, query: { ...filters, cursor, limit: PAGE_SIZE } },
          }),
        ),
  random: (filters: Filters, exclude?: string) =>
    browserDemo
      ? Promise.resolve(browserDemo.random(filters, exclude))
      : unwrap(
          client.GET(`${base}/works/random`, {
            params: { path, query: { ...filters, exclude } },
          }),
        ),
  invest: (workId: string, amount: number, comment: string) =>
    browserDemo
      ? Promise.resolve(browserDemo.invest(workId, amount, comment))
      : unwrap(
          client.POST(`${base}/works/{workId}/investments`, {
            params: {
              path: { ...path, workId },
              header: { "Idempotency-Key": newId() },
            },
            body: { amount, comment },
          }),
        ),
  investorReport: () =>
    browserDemo
      ? Promise.resolve(browserDemo.investorReport())
      : unwrap(client.GET(`${base}/investor-report`, { params: { path } })),
  wallet: () =>
    browserDemo
      ? Promise.resolve(browserDemo.wallet())
      : unwrap(client.GET(`${base}/wallet`, { params: { path } })),
  walletLedger: () =>
    browserDemo
      ? Promise.resolve(browserDemo.walletLedger())
      : unwrap(
          client.GET(`${base}/wallet/ledger`, {
            params: { path, query: { limit: 60 } },
          }),
        ),
  myWorks: () =>
    browserDemo
      ? Promise.resolve(browserDemo.myWorks())
      : unwrap(client.GET(`${base}/me/works`, { params: { path } })),
  // ---- 观猹（TokenDance）：绑定自己的 Key，看自己的 token 与领取 ¥58 ----
  // 演示分支的返回形状与真实接口不同（models 会被推断成 never[]），这里显式收敛类型
  tokendanceStatus: (): Promise<components["schemas"]["TokendanceStatus"]> =>
    browserDemo
      ? Promise.resolve(
          browserDemo.tokendanceStatus() as components["schemas"]["TokendanceStatus"],
        )
      : unwrap(client.GET(`${base}/tokendance/status`, { params: { path } })),
  tokendanceAuthorize: (
    mode: "auto" | "callback" | "headless" = "auto",
  ): Promise<components["schemas"]["TokendanceAuthOut"]> =>
    browserDemo
      ? Promise.resolve(browserDemo.tokendanceAuthorize())
      : unwrap(
          client.POST(`${base}/tokendance/authorize`, {
            params: { path, query: { mode } },
          }),
        ),
  tokendanceClaim: (): Promise<
    components["schemas"]["TokendanceClaimResult"]
  > =>
    browserDemo
      ? Promise.resolve(browserDemo.tokendanceClaim())
      : unwrap(client.POST(`${base}/tokendance/claim`, { params: { path } })),
  tokendanceBind: (body: {
    code: string;
    state?: string;
  }): Promise<components["schemas"]["TokendanceKeyView"]> =>
    browserDemo
      ? Promise.resolve(
          browserDemo.tokendanceBind(
            body,
          ) as components["schemas"]["TokendanceKeyView"],
        )
      : unwrap(
          client.POST(`${base}/tokendance/bind`, { params: { path }, body }),
        ),
  tokendanceUnbind: (): Promise<components["schemas"]["TokendanceKeyView"]> =>
    browserDemo
      ? Promise.resolve(
          browserDemo.tokendanceUnbind() as components["schemas"]["TokendanceKeyView"],
        )
      : unwrap(client.DELETE(`${base}/tokendance/key`, { params: { path } })),
  tokendancePay: (
    amount: number,
  ): Promise<components["schemas"]["TokendancePaySession"]> =>
    browserDemo
      ? Promise.resolve(browserDemo.tokendancePay(amount))
      : unwrap(
          client.POST(`${base}/tokendance/pay`, {
            params: { path },
            body: { amount },
          }),
        ),
  tokendancePayStatus: (
    sessionId: string,
  ): Promise<components["schemas"]["TokendancePaySession"]> =>
    browserDemo
      ? Promise.resolve(browserDemo.tokendancePayStatus(sessionId))
      : unwrap(
          client.GET(`${base}/tokendance/pay/{sessionId}`, {
            params: { path: { ...path, sessionId } },
          }),
        ),
  tokendancePayments: (): Promise<
    components["schemas"]["TokendancePaymentPage"]
  > =>
    browserDemo
      ? Promise.resolve({ items: [], total: 0, statusCounts: {} })
      : unwrap(client.GET(`${base}/tokendance/payments`, { params: { path } })),
  tokendanceCheck: (
    workId: string,
  ): Promise<components["schemas"]["TokendanceCheckOut"]> => {
    if (browserDemo) throw new Error("演示模式不支持投稿自检");
    return unwrap(
      client.POST(`${base}/works/{workId}/tokendance/check`, {
        params: { path: { ...path, workId } },
      }),
    );
  },
  editWork: (
    workId: string,
    body: { title?: string; description?: string; category?: string },
  ) =>
    browserDemo
      ? Promise.resolve(browserDemo.editWork(workId, body))
      : unwrap(
          client.PUT(`${base}/works/{workId}`, {
            params: { path: { ...path, workId } },
            body,
          }),
        ),
  reallocate: (body: {
    fromWorkId: string;
    toWorkId: string | null;
    amount: number;
  }) =>
    browserDemo
      ? Promise.resolve(browserDemo.reallocate(body))
      : unwrap(
          client.POST(`${base}/portfolio/reallocate`, {
            params: {
              path,
              header: { "Idempotency-Key": newId() },
            },
            body,
          }),
        ),
  commentOnly: (workId: string, comment: string) =>
    browserDemo
      ? Promise.resolve(browserDemo.commentOnly(workId, comment))
      : unwrap(
          client.POST(`${base}/works/{workId}/reviews`, {
            params: {
              path: { ...path, workId },
              header: { "Idempotency-Key": newId() },
            },
            body: { comment },
          }),
        ),
  shareIntent: () =>
    browserDemo
      ? Promise.resolve(browserDemo.shareIntent())
      : unwrap(client.POST(`${base}/share/intents`, { params: { path } })),
  shareClaim: (shareId: string) =>
    browserDemo
      ? Promise.resolve(browserDemo.shareClaim(shareId))
      : unwrap(
          client.POST(`${base}/share/claims`, {
            params: { path },
            body: { shareId },
          }),
        ),
  uploadAsset: async (data: string, type: string) => {
    if (browserDemo) return browserDemo.uploadAsset(data, type);
    // 这条走裸 fetch（body 太大，不走 openapi-fetch），但令牌必须自己带上：
    // 早先只发了 content-type，后端 /uploads 要登录，于是每次上传都是 401，
    // 界面上表现为「上传未成功（401）」——投稿第 4 步直接卡死。
    const post = (token: string) =>
      fetch(`/api/v1/events/${path.eventId}/uploads`, {
        method: "POST",
        headers: {
          "content-type": "application/json",
          ...(token ? { authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({ data, type }),
      });
    let r = await post(authToken());
    if (r.status === 401) {
      // 和主 client 一个口径：令牌失效就静默重建身份再试一次
      try {
        const fresh = await authSession();
        signIn(fresh.token, fresh.nickname, fresh.userId);
        r = await post(fresh.token);
      } catch {
        // 恢复失败按原 401 返回
      }
    }
    const text = await r.text();
    let j: { data?: { url?: string }; error?: { message?: string } } | null =
      null;
    try {
      j = JSON.parse(text);
    } catch {
      // 空响应/非 JSON（如网关层错误），走统一提示
    }
    if (!r.ok || !j?.data?.url)
      throw new Error(j?.error?.message ?? `上传未成功（${r.status}），请重试`);
    return j.data.url;
  },
  createWork: (body: CreateWorkInput) =>
    browserDemo
      ? Promise.resolve(browserDemo.createWork(body))
      : unwrap(
          client.POST(`${base}/works`, {
            params: {
              path,
              header: { "Idempotency-Key": newId() },
            },
            body,
          }),
        ),
};
