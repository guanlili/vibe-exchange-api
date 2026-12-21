import { newId } from "./ids";
import type {
  Awards,
  CreateWorkInput,
  Feed,
  Filters,
  InvestResult,
  Market,
  Rankings,
  Session,
  Wallet,
  Work,
  WorkPage,
} from "./client";

const userId = "browser-demo-investor";
const nickname = "演示投资人";
let mockTdKey = "";
let mockTdClaimed = false;
const categories = [
  "AI 工具",
  "AI 游戏",
  "Agent 工作台",
  "视频",
  "办公",
  "Personal Agent",
  "情感陪伴",
  "其他",
];
const demoWorks: Work[] = [
  // 第 1 件是观猹赛道作品：appUrl 对应 mock 用量里的 work/1，用来演示绑定→领奖→统计链路。
  ["猫猫驾驶舱", "阿木", "AI 游戏", "让猫咪当你的副驾，用声音驾驶飞船穿过星云。"],
  ["浮岛书店", "林一", "AI 工具", "把读过的书，变成一座可以慢慢逛的云上书店。"],
  ["唱片时光机", "小磁带", "其他", "把一段回忆压成一张会唱歌的私人唱片。"],
  ["鲸落之前", "一颗蓝莓", "视频", "一头鲸鱼回到夜空的最后五分钟。"],
  ["像素小助手", "椰子汽水", "办公", "在复古电脑里整理一天的灵感碎片。"],
  ["开往云端", "北川", "视频", "用童年记忆生成一段穿过青山的火车旅程。"],
  ["大鹅下班了", "栗子", "AI 游戏", "带办公室的大鹅准时打卡下班。"],
  ["听见颜色", "小卷", "其他", "把照片的色彩翻译成音乐。"],
  ["竹林电台", "半糖", "Personal Agent", "收听小熊猫的森林晚安故事。"],
  ["调色板", "冬青", "AI 工具", "上传风景照，提取一套适合海报的主题色。"],
  ["手帐", "小满", "办公", "将一天的碎片笔记整理成插画日记。"],
  ["小队", "西柚", "AI 游戏", "指挥三只小机器人合作修好飞船。"],
].map(([title, author, category, description], index) => ({
  workId: `00000000-0000-4000-8000-${String(index + 1).padStart(12, "0")}`,
  title,
  number: `VIBE-${String(index + 1).padStart(3, "0")}`,
  description,
  category,
  coverUrl: null,
  demoUrl: "https://example.com/",
  videoUrl: null,
  tokenPay: index === 0,
  tokendanceTrack: index === 0,
  appUrl: index === 0 ? "https://demo.example.com/vibe/work/1" : null,
  modelSlug: index === 0 ? "glm-4.5-air" : null,
  author,
  authorId: `fixture-creator-${index}`,
  avatarUrl: null,
  status: "listed" as const,
}));

let balance = 300;
// 邀请链接首次生成时间：null 表示还没生成（按钮可点），有值就置灰
let issuedAt: string | null = null;
let reallocationsUsed = 0;
let newWorkNumber = demoWorks.length;
const holdings = new Map<string, number>();
const feed: Feed["items"] = demoWorks.slice(0, 8).map((work, index) => ({
  workId: work.workId,
  title: work.title,
  number: work.number,
  nickname: ["橘子海", "追风的派", "粥粥", "六号树洞"][index % 4],
  avatarUrl: null,
  createdAt: new Date(Date.now() - index * 5 * 60_000).toISOString(),
}));
const reviews: Rankings["reviews"] = [];

const dateNow = () => new Date().toISOString();
const wallet = (): Wallet => ({
  balance,
  investedWorks: [...holdings.values()].filter((amount) => amount > 0).length,
  reallocationsUsed,
  reallocationLimit: 3,
});

export const browserDemo = {
  authSession(): Session {
    return { token: "browser-only-demo-token", userId, nickname, balance };
  },
  market(): Market {
    return {
      listed: demoWorks.length,
      headline: "挂牌大厅开放中，年度榜单将在 12 月 31 日揭晓。",
      asOf: dateNow(),
      categories,
      phase: "voting",
    };
  },
  feed(): Feed {
    return { items: [...feed] };
  },
  rankings(): Rankings {
    return { asOf: dateNow(), items: [], investors: [], reviews: [...reviews] };
  },
  awards(): Awards {
    return { published: false, items: [] };
  },
  work(workId: string): Work {
    const work = demoWorks.find((item) => item.workId === workId);
    if (!work) throw new Error("作品不存在");
    return work;
  },
  list(filters: Filters, cursor?: string): WorkPage {
    const normalize = (text: string) => text.toLowerCase().replace(/[\s-]/g, "");
    const q = normalize(filters.q ?? "");
    const matched = demoWorks.filter(
      (work) =>
        (!filters.category || filters.category === work.category) &&
        (!q || normalize(`${work.title}${work.number}`).includes(q)),
    );
    const start = Number(cursor ?? 0);
    const items = matched.slice(start, start + 12);
    const end = start + items.length;
    return {
      items,
      total: matched.length,
      nextCursor: end < matched.length ? String(end) : null,
    };
  },
  random(filters: Filters, exclude?: string): Work {
    const matches = this.list(filters).items.filter((work) => work.workId !== exclude);
    if (!matches.length) throw new Error("没有找到符合条件的作品");
    return matches[Math.floor(Math.random() * matches.length)];
  },
  invest(workId: string, amount: number, comment: string): InvestResult {
    const work = this.work(workId);
    if (!Number.isInteger(amount) || amount < 100 || amount % 100 !== 0)
      throw new Error("注资金额必须为 100 的整数倍");
    if (Array.from(comment.replace(/\s/g, "")).length < 8)
      throw new Error("尽调批注至少 8 字");
    if (work.authorId === userId) throw new Error("不能给自己的作品注资");
    if (holdings.has(workId)) throw new Error("每件作品只能投一次");
    if (amount > balance) throw new Error("百元大钞余额不足");
    if (amount === balance && holdings.size < 1)
      throw new Error("余额花到 0 前，至少要持有 2 件不同作品");
    balance -= amount;
    holdings.set(workId, amount);
    feed.unshift({
      workId,
      title: work.title,
      number: work.number,
      nickname,
      avatarUrl: null,
      createdAt: dateNow(),
    });
    feed.splice(50);
    return {
      balance,
      investedWorks: holdings.size,
      diversified: holdings.size >= 2,
      reallocationsUsed,
      state: "accepted",
    };
  },
  investorReport() {
    return {
      investedWorks: holdings.size,
      inviteCode: "DEMOFRIEND8",
      link: `${location.origin}${location.pathname}?ref=DEMOFRIEND8&act=vibe-2026`,
      linkIssuedAt: issuedAt,
      invitedCount: 0,
    };
  },
  wallet,
  // 演示模式的流水与作品状态只做形状对齐，真实数据以服务端为准
  walletLedger() {
    return {
      balance,
      expired: false,
      expiredAmount: 0,
      items: [
        {
          ledgerId: "demo-grant",
          kind: "grant.initial",
          label: "登录即领",
          delta: 300,
          balanceAfter: balance,
          workId: null,
          memo: "演示数据：登录即领 3 张百元大钞",
          createdAt: dateNow(),
        },
      ],
    };
  },
  // 本地验收模式：纯浏览器内模拟观猹绑定/领取/用量，不需要真实 Key。
  tokendanceStatus() {
    const bound = Boolean(mockTdKey);
    const stamp = new Date().toISOString();
    return {
      enabled: true,
      key: {
        bound,
        userId: bound ? "mock-td-user-001" : null,
        keyName: bound ? "本地演示 Key" : null,
        keyMasked: bound ? `${mockTdKey.slice(0, 8)}…${mockTdKey.slice(-4)}` : null,
        status: bound ? "active" : "invalid",
        balance: bound ? 56.5 : 0,
        credits: mockTdClaimed ? 58 : 0,
        creditsUsed: bound ? 1.5 : 0,
      },
      keyPlain: bound ? mockTdKey : "",
      usage: {
        window: "7d",
        calls: bound ? 12 : 0,
        cost: bound ? 1.5 : 0,
        models: bound
          ? [{ model: "mock-model", calls: 12, cost: 1.5, tokens: 125000 }]
          : [],
        appUrls: bound
          ? [
              {
                appUrl: "https://demo.example.com/vibe/work/1",
                calls: 8,
                cost: 1,
                tokens: 83000,
                isTrack: true,
              },
              {
                appUrl: "https://demo.example.com/vibe/work/2",
                calls: 4,
                cost: 0.5,
                tokens: 42000,
                isTrack: false,
              },
            ]
          : [],
        lastCallAt: bound ? stamp : null,
        refreshedAt: bound ? stamp : null,
      },
      claim: {
        eligible: bound && !mockTdClaimed,
        reason: bound ? (mockTdClaimed ? "already_claimed" : null) : "not_bound",
        credits: mockTdClaimed ? 58 : 0,
        claimedAt: mockTdClaimed ? stamp : null,
        redeemedAt: mockTdClaimed ? stamp : null,
      },
    };
  },
  tokendanceAuthorize() {
    return {
      authUrl: "https://tokendance.space/docs/api-key-oauth",
      state: "mock-state",
      mode: "headless" as const,
      alreadyBound: false,
    };
  },
  tokendanceBind(body?: { code?: string }) {
    mockTdKey = String(body?.code || "mock-td-key-demo").trim() || "mock-td-key-demo";
    mockTdClaimed = true;
    return {
      bound: true,
      userId: "mock-td-user-001",
      keyName: "本地演示 Key",
      keyMasked: `${mockTdKey.slice(0, 8)}…${mockTdKey.slice(-4)}`,
      status: "active",
      balance: 56.5,
      credits: 58,
      creditsUsed: 1.5,
    };
  },
  tokendanceClaim() {
    mockTdClaimed = true;
    return { message: "本地演示：已自动领取 ¥58", balance: 56.5, credits: 58 };
  },
  tokendanceUnbind() {
    mockTdKey = "";
    mockTdClaimed = false;
    return { bound: false };
  },
  tokendancePay(amount: number) {
    return {
      id: "demo-session",
      amount,
      status: "pending",
      paymentUrl: "https://pay.example.com/demo",
      alipayUrl: "alipays://platformapi/startapp?appId=demo",
      expiredAt: null,
      createdAt: null,
      paidAt: null,
    };
  },
  tokendancePayStatus(sessionId: string) {
    return {
      id: sessionId,
      amount: 10,
      status: "pending",
      paymentUrl: "https://pay.example.com/demo",
      alipayUrl: "alipays://platformapi/startapp?appId=demo",
      expiredAt: null,
      createdAt: null,
      paidAt: null,
    };
  },
  myWorks() {
    return [];
  },
  editWork(workId: string, _body?: unknown) {
    return { workId, status: "pending" };
  },
  // 纯浏览器演示里分享只走本地计数，够点通交互就行
  shareIntent() {
    // 演示态同样只生成一次：链接长期有效，发钞靠好友注册（真实链路里由后端发）
    const alreadyIssued = Boolean(issuedAt);
    const stamp = issuedAt ?? new Date().toISOString();
    issuedAt = stamp;
    return {
      link: `${location.origin}${location.pathname}?ref=DEMOFRIEND8&act=vibe-2026`,
      inviteCode: "DEMOFRIEND8",
      issuedAt: stamp,
      alreadyIssued,
      notes: 3,
    };
  },
  reallocate(body: { fromWorkId: string; toWorkId: string | null; amount: number }) {
    if (reallocationsUsed >= 3) throw new Error("改投次数已用完");
    if (Date.now() >= Date.parse("2026-12-28T00:00:00+08:00"))
      throw new Error("12 月 28 日起禁止改投");
    const amount = holdings.get(body.fromWorkId) ?? 0;
    if (!amount || body.amount < 100 || body.amount % 100 !== 0 || body.amount > amount)
      throw new Error("改投金额不符合要求");
    if (body.toWorkId === body.fromWorkId) throw new Error("请选择另一件作品");
    if (body.toWorkId) {
      const work = this.work(body.toWorkId);
      if (work.authorId === userId) throw new Error("不能给自己的作品注资");
      holdings.set(body.toWorkId, (holdings.get(body.toWorkId) ?? 0) + body.amount);
    } else balance += body.amount;
    if (body.amount === amount) holdings.delete(body.fromWorkId);
    else holdings.set(body.fromWorkId, amount - body.amount);
    reallocationsUsed++;
    return { ...wallet(), state: "accepted" };
  },
  commentOnly(workId: string, comment: string) {
    const work = this.work(workId);
    if (Array.from(comment.replace(/\s/g, "")).length < 8)
      throw new Error("评语至少 8 字");
    reviews.unshift({
      workId,
      title: work.title,
      number: work.number,
      nickname,
      avatarUrl: null,
      comment,
      createdAt: dateNow(),
    });
    return { reviewId: newId(), status: "published" };
  },
  uploadAsset(data: string, type: string) {
    return `data:${type};base64,${data}`;
  },
  createWork(body: CreateWorkInput) {
    if (demoWorks.filter((work) => work.authorId === userId).length >= 3)
      throw new Error("每位创作者最多挂牌 3 件作品");
    const index = ++newWorkNumber;
    const work: Work = {
      workId: newId(),
      number: `VIBE-${String(index).padStart(3, "0")}`,
      title: body.title,
      description: body.description,
      category: body.category,
      coverUrl: body.coverUrl,
      demoUrl: body.demoUrl,
      videoUrl: body.videoUrl ?? null,
      tokenPay: body.tokenPay,
      tokendanceTrack: body.tokendanceTrack,
      modelSlug: body.modelSlug ?? null,
      author: nickname,
      authorId: userId,
      avatarUrl: null,
      status: "listed",
    };
    demoWorks.unshift(work);
    return { workId: work.workId, number: work.number, status: work.status };
  },
};
