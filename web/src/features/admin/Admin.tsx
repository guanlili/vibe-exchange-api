import { useCallback, useEffect, useState } from "react";
import styles from "./Admin.module.css";

/**
 * 运营后台：审核作品与评语、看可疑投票、开关盘、下载发奖名单、翻审计。
 *
 * 这里的请求不复用活动会话：后台用另一枚令牌（服务端 VIBE_ADMIN_SECRET 换来的），
 * 免得运营一登录就把自己变成榜单上的投资人。所以下面直接裸 fetch，不进 openapi 客户端。
 */

const KEY = "vibe-admin-token";
// 运营署名：多人共用同一个运营密钥，审计里靠它分清是谁动的手
const ACTOR_KEY = "vibe-admin-actor";
const API = "/api/v1/events/vibe-2026";

type Envelope<T> = { data: T; error?: { code: string; message: string } };

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const token = localStorage.getItem(KEY) ?? "";
  const response = await fetch(`${API}${path}`, {
    ...init,
    headers: {
      "content-type": "application/json",
      ...(token ? { authorization: `Bearer ${token}` } : {}),
      ...(init?.headers ?? {}),
    },
  });
  const text = await response.text();
  const body = text ? (JSON.parse(text) as Envelope<T>) : ({ data: null } as Envelope<T>);
  if (!response.ok || body.data == null)
    throw new Error(body.error?.message ?? `请求失败（${response.status}）`);
  return body.data;
}

/** 导出类接口带 Authorization 头，不能直接 window.open，先取 blob 再触发下载。 */
async function download(path: string, filename: string): Promise<void> {
  const token = localStorage.getItem(KEY) ?? "";
  const response = await fetch(`${API}${path}`, {
    headers: token ? { authorization: `Bearer ${token}` } : {},
  });
  if (!response.ok) throw new Error(`导出失败（${response.status}）`);
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

type Tab =
  | "review"
  | "risk"
  | "users"
  | "event"
  | "awards"
  | "ops"
  | "settle"
  | "copy"
  | "audit"
  | "accounts"
  | "mail"
  | "events"
  | "tokendance"
  | "tdusers"
  | "tdcodes"
  | "tdpays";
const tabs: [Tab, string][] = [
  ["review", "作品审核"],
  ["risk", "可疑投票"],
  ["users", "用户与封停"],
  ["event", "活动开关"],
  ["awards", "发奖台账"],
  ["ops", "播报与评语"],
  ["settle", "结算与快照"],
  ["copy", "规则与限流"],
  ["audit", "审计流水"],
  ["accounts", "后台账号"],
  ["mail", "邮件通道"],
  ["events", "行为事件流"],
  ["tokendance", "观猹赛道"],
  ["tdusers", "观猹用户"],
  ["tdcodes", "兑换码池"],
  ["tdpays", "充值记录"],
];

type AdminMe = {
  id: string | null;
  name: string;
  role: "owner" | "ops";
  via: "account" | "secret";
};

const ROLE_LABEL: Record<AdminMe["role"], string> = { owner: "超级管理员", ops: "运营" };

export function AdminPage() {
  const [token, setToken] = useState(() => localStorage.getItem(KEY) ?? "");
  const [me, setMe] = useState<AdminMe | null>(null);
  const [mode, setMode] = useState<"account" | "secret">("account");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [secret, setSecret] = useState("");
  const [actor, setActor] = useState("");
  const [error, setError] = useState("");
  const [tab, setTab] = useState<Tab>("review");

  // 有令牌就先问「我是谁」：角色决定看到哪些页签、哪些按钮能点。
  // 令牌失效（账号被停用、密钥轮换）时直接退回登录页，不让人对着空后台点。
  useEffect(() => {
    if (!token) return;
    let alive = true;
    call<AdminMe>("/admin/me")
      .then((next) => {
        if (!alive) return;
        setMe(next);
        localStorage.setItem(ACTOR_KEY, next.name);
      })
      .catch(() => {
        if (!alive) return;
        localStorage.removeItem(KEY);
        setToken("");
        setMe(null);
      });
    return () => {
      alive = false;
    };
  }, [token]);

  function accept(body: { token: string; actor?: string | null; role?: string }) {
    localStorage.setItem(KEY, body.token);
    if (body.actor) localStorage.setItem(ACTOR_KEY, body.actor);
    setMe(null);
    setToken(body.token);
  }

  async function loginAccount() {
    setError("");
    try {
      const response = await fetch(`${API}/admin/login`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ email: email.trim(), password }),
      });
      const body = await response.json();
      if (!response.ok || !body?.data?.token)
        throw new Error(body?.error?.message ?? "登录失败");
      accept(body.data);
      setPassword("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "登录失败");
    }
  }

  async function loginSecret() {
    setError("");
    try {
      const response = await fetch(`${API}/admin/session`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ secret, ...(actor.trim() ? { name: actor.trim() } : {}) }),
      });
      const body = await response.json();
      if (!response.ok || !body?.data?.token)
        throw new Error(body?.error?.message ?? "登录失败");
      accept(body.data);
      setSecret("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "登录失败");
    }
  }

  function logout() {
    localStorage.removeItem(KEY);
    localStorage.removeItem(ACTOR_KEY);
    setToken("");
    setMe(null);
  }

  if (!token)
    return (
      <div className={styles.shell}>
        <div className={styles.admin}>
          <div className={styles.hero}>
            <small className={styles.kicker}>VIBE　/　CONSOLE</small>
            <h1>运营后台</h1>
            <p className={styles.hint}>
              2026 Vibe 年度小赏 · 审核、风控、开关盘与结算都在这里
            </p>
          </div>
          <section className={`panel ${styles.login}`}>
            <h2>进入后台</h2>
            <div className={styles.switch}>
              <button
                className={mode === "account" ? "btn" : "btn alt"}
                onClick={() => {
                  setMode("account");
                  setError("");
                }}
              >
                账号登录
              </button>
              <button
                className={mode === "secret" ? "btn" : "btn alt"}
                onClick={() => {
                  setMode("secret");
                  setError("");
                }}
              >
                运营密钥（超管兜底）
              </button>
            </div>
            {mode === "account" ? (
              <>
                <p className={styles.hint}>
                  用发给你的后台账号邮箱和密码登录。没有账号找李梨开，忘记密码也找他重置。
                </p>
                <div className={styles.row}>
                  <input
                    type="email"
                    value={email}
                    placeholder="邮箱"
                    autoComplete="username"
                    onChange={(e) => setEmail(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && void loginAccount()}
                  />
                  <input
                    type="password"
                    value={password}
                    placeholder="密码"
                    autoComplete="current-password"
                    onChange={(e) => setPassword(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && void loginAccount()}
                  />
                  <button
                    className="btn"
                    onClick={() => void loginAccount()}
                    disabled={!email.trim() || !password}
                  >
                    进入
                  </button>
                </div>
              </>
            ) : (
              <>
                <p className={styles.hint}>
                  服务器上 `VIBE_ADMIN_SECRET` 配的运营密钥，按超级管理员进入。
                  账号体系正常时不用这条，留在这是为了防止把所有人锁在门外。
                </p>
                <div className={styles.row}>
                  <input
                    type="password"
                    value={secret}
                    placeholder="运营密钥"
                    onChange={(e) => setSecret(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && void loginSecret()}
                  />
                  <input
                    value={actor}
                    placeholder="你的名字（写进审计，可留空）"
                    onChange={(e) => setActor(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && void loginSecret()}
                  />
                  <button
                    className="btn"
                    onClick={() => void loginSecret()}
                    disabled={!secret}
                  >
                    进入
                  </button>
                </div>
              </>
            )}
            {error && <p className={styles.error}>{error}</p>}
          </section>
        </div>
      </div>
    );

  const isOwner = me?.role === "owner";
  const visibleTabs = tabs.filter(([id]) => id !== "accounts" || isOwner);

  return (
    <div className={styles.shell}>
      <div className={styles.admin}>
        <div className={styles.top}>
          <div className={styles.who}>
            <small className={styles.kicker}>VIBE　/　CONSOLE</small>
            <h1>运营后台</h1>
            {me && (
              <span className={styles.actor}>
                {me.name}
                <em className={styles.role} data-role={me.role}>
                  {ROLE_LABEL[me.role]}
                </em>
              </span>
            )}
          </div>
          <button className="btn alt" onClick={logout}>
            退出
          </button>
        </div>
        <nav className={styles.tabs}>
          {visibleTabs.map(([id, label]) => (
            <button
              key={id}
              aria-current={tab === id ? "page" : undefined}
              onClick={() => setTab(id)}
            >
              {label}
            </button>
          ))}
        </nav>
        {tab === "review" && <Review />}
        {tab === "risk" && <Risk isOwner={!!isOwner} />}
        {tab === "users" && <Users />}
        {tab === "event" && (
          <>
            <EventSwitch />
            <IdentityCard isOwner={!!isOwner} />
          </>
        )}
        {tab === "awards" && <Awards />}
        {tab === "ops" && <Ops />}
        {tab === "settle" && <Settle isOwner={!!isOwner} />}
        {tab === "copy" && <CopyAndLimits />}
        {tab === "audit" && <Audit />}
        {tab === "accounts" && isOwner && <Accounts selfId={me?.id ?? null} />}
        {tab === "mail" && <MailChannel />}
        {tab === "events" && <Events />}
        {tab === "tokendance" && <Tokendance />}
        {tab === "tdusers" && <TokendanceUsers />}
        {tab === "tdcodes" && <TokendanceCodes />}
        {tab === "tdpays" && <TokendancePayments />}
        <p className={styles.foot}>
          后台所有写操作都留审计（谁、什么时候、改了什么），可疑投票与封停可恢复；不确定就先去「审计流水」看一眼。
          奖池、结算导出与后台账号只有超级管理员能动。
        </p>
      </div>
    </div>
  );
}

function useLoad<T>(path: string, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(() => {
    call<T>(path)
      .then((next) => {
        setData(next);
        setError("");
      })
      .catch((e: Error) => setError(e.message));
  }, [path]);
  useEffect(load, [...deps, load]);
  return { data, error, reload: load };
}

type WorkAdmin = {
  workId: string;
  number: string;
  title: string;
  description?: string;
  author: string;
  demoUrl: string;
  status?: string;
  haltedReason?: string | null;
};

const REJECT_PRESETS = [
  "演示地址打不开或需要登录",
  "作品信息与活动主题不符",
  "疑似非本人原创",
  "内容含违规或引流信息",
];

function Review() {
  const queue = useLoad<{ works: WorkAdmin[]; reviews: ReviewItem[] }>("/admin/reviews");
  const [note, setNote] = useState("");
  const [checking, setChecking] = useState("");
  const [rejecting, setRejecting] = useState<{ workId: string; reason: string } | null>(null);

  async function decide(workId: string, approve: boolean, reason: string | null = null) {
    if (!approve && !reason) {
      setRejecting({ workId, reason: "" });
      return;
    }
    try {
      await call(`/admin/works/${workId}/review`, {
        method: "POST",
        body: JSON.stringify({ approve, reason }),
      });
      setNote(approve ? "已通过并挂牌" : "已驳回");
      setRejecting(null);
      queue.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "操作失败");
    }
  }

  async function checkLink(workId: string) {
    setChecking(workId);
    try {
      const result = await call<{ ok: boolean; status: number | null; error: string }>(
        `/admin/works/${workId}/link-check`,
      );
      setNote(
        result.ok
          ? `演示地址可打开（HTTP ${result.status}）`
          : `演示地址打不开：${result.error}`,
      );
    } catch (e) {
      setNote(e instanceof Error ? e.message : "探测失败");
    } finally {
      setChecking("");
    }
  }

  async function moderate(reviewId: string, action: "hide" | "restore") {
    await call(`/admin/reviews/${reviewId}`, {
      method: "POST",
      body: JSON.stringify({ action }),
    });
    queue.reload();
  }

  if (queue.error) return <Sect error={queue.error} onRetry={queue.reload} />;
  if (!queue.data) return <p className={styles.hint}>加载中…</p>;

  return (
    <Sect>
      {note && <p className={styles.note}>{note}</p>}
      <h2>待审作品（{queue.data.works.length}）</h2>
      {!queue.data.works.length && <p className={styles.hint}>没有待审作品。</p>}
      <ul className={styles.list}>
        {queue.data.works.map((work) => (
          <li key={work.workId}>
            <div>
              <b>
                {work.number} {work.title}
              </b>
              <small>
                {work.author} ·
                <a href={work.demoUrl} target="_blank" rel="noreferrer">
                  {work.demoUrl}
                </a>
              </small>
              {work.description && <p>{work.description}</p>}
            </div>
            <div className={styles.acts}>
              <button onClick={() => void checkLink(work.workId)} disabled={checking === work.workId}>
                测可达
              </button>
              <button className="btn" onClick={() => void decide(work.workId, true)}>
                通过
              </button>
              <button className="btn alt" onClick={() => void decide(work.workId, false)}>
                驳回
              </button>
              {rejecting?.workId === work.workId && (
                <div className={styles.reject}>
                  <div className={styles.rejectChips}>
                    {REJECT_PRESETS.map((preset) => (
                      <button
                        key={preset}
                        type="button"
                        data-on={rejecting.reason === preset ? "1" : undefined}
                        onClick={() => setRejecting({ workId: work.workId, reason: preset })}
                      >
                        {preset}
                      </button>
                    ))}
                  </div>
                  <input
                    autoFocus
                    value={rejecting.reason}
                    maxLength={120}
                    placeholder="驳回原因，会原样显示给创作者（必填）"
                    onChange={(event) =>
                      setRejecting({ workId: work.workId, reason: event.target.value })
                    }
                  />
                  <div className={styles.rejectActs}>
                    <button
                      className="btn alt"
                      disabled={!rejecting.reason.trim()}
                      onClick={() => void decide(work.workId, false, rejecting.reason.trim())}
                    >
                      确认驳回
                    </button>
                    <button type="button" onClick={() => setRejecting(null)}>
                      取消
                    </button>
                  </div>
                </div>
              )}
            </div>
          </li>
        ))}
      </ul>

      <LiveWorks />

      <h2>最新评语（{queue.data.reviews.length}）</h2>
      <ul className={styles.list}>
        {queue.data.reviews.map((row) => (
          <li key={row.reviewId}>
            <div>
              <b>{row.comment}</b>
              <small>
                {row.nickname} · {row.number} {row.title}
              </small>
            </div>
            <div className={styles.acts}>
              <button onClick={() => void moderate(row.reviewId, "hide")}>隐藏</button>
              <button onClick={() => void moderate(row.reviewId, "restore")}>恢复</button>
            </div>
          </li>
        ))}
      </ul>
    </Sect>
  );
}

function LiveWorks() {
  const listed = useLoad<{ items: WorkAdmin[]; total: number }>("/admin/works?status=listed");
  const halted = useLoad<{ items: WorkAdmin[]; total: number }>("/admin/works?status=halted");
  const [note, setNote] = useState("");
  const [reason, setReason] = useState("运营停牌复核");

  async function toggle(workId: string, next: "listed" | "halted") {
    try {
      await call(`/admin/works/${workId}/status`, {
        method: "POST",
        body: JSON.stringify({ status: next, reason: next === "halted" ? reason : null }),
      });
      setNote(next === "halted" ? "已停牌：停止注资、退出榜单与结算" : "已恢复上架");
      listed.reload();
      halted.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "操作失败");
    }
  }

  return (
    <>
      <h2>在架作品（{listed.data?.total ?? 0}）</h2>
      <p className={styles.hint}>
        停牌会立刻停止注资、退出榜单与结算，票不退；复核完点恢复就回榜。
      </p>
      <div className={styles.row}>
        <label>
          停牌原因
          <input
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="写给自己看的，进审计"
          />
        </label>
      </div>
      {note && <p className={styles.note}>{note}</p>}
      <ul className={styles.list}>
        {(listed.data?.items ?? []).map((work) => (
          <li key={work.workId}>
            <div>
              <b>
                {work.number} {work.title}
              </b>
              <small>
                {work.author}
              </small>
            </div>
            <div className={styles.acts}>
              <button className="btn alt" onClick={() => void toggle(work.workId, "halted")}>
                停牌
              </button>
            </div>
          </li>
        ))}
      </ul>

      {!!halted.data?.items.length && (
        <>
          <h2>已停牌（{halted.data.total}）</h2>
          <ul className={styles.list}>
            {halted.data.items.map((work) => (
              <li key={work.workId}>
                <div>
                  <b>
                    {work.number} {work.title}
                  </b>
                  <small>{work.haltedReason ?? "停牌复核中"}</small>
                </div>
                <div className={styles.acts}>
                  <button className="btn" onClick={() => void toggle(work.workId, "listed")}>
                    恢复上架
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

type ReviewItem = {
  reviewId: string;
  workId: string;
  title: string;
  number: string;
  nickname: string;
  comment: string;
};

type RiskRow = {
  investmentId: string;
  accountId: string;
  workId: string;
  amount: number;
  status: "valid" | "excluded";
  flags: string[];
  createdAt: string;
};

type Autofuse = {
  enabled: boolean;
  windowMinutes: number;
  minSamples: number;
  ratio: number;
  minFlaggedAccounts: number;
  overridden: boolean;
  defaults: {
    enabled: boolean;
    windowMinutes: number;
    minSamples: number;
    ratio: number;
    minFlaggedAccounts: number;
  };
};

/** 自动停牌：开盘后万一被刷票，总开关要能当场拨，阈值只给超管改。 */
function AutofuseCard({ isOwner }: { isOwner: boolean }) {
  const cfg = useLoad<Autofuse>("/admin/autofuse");
  const [note, setNote] = useState("");
  const [draft, setDraft] = useState<Record<string, string> | null>(null);

  if (cfg.error) return <Sect error={cfg.error} onRetry={cfg.reload} />;
  if (!cfg.data) return <p className={styles.hint}>加载中…</p>;
  const data = cfg.data;
  const form = draft ?? {
    windowMinutes: String(data.windowMinutes),
    minSamples: String(data.minSamples),
    ratio: String(data.ratio),
    minFlaggedAccounts: String(data.minFlaggedAccounts),
  };

  async function patch(body: Record<string, unknown>, ok: string) {
    try {
      await call("/admin/autofuse", { method: "PATCH", body: JSON.stringify(body) });
      setNote(ok);
      setDraft(null);
      cfg.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "操作失败");
    }
  }

  return (
    <div className={styles.card}>
      {note && <p className={styles.note}>{note}</p>}
      <p className={styles.hint}>
        某件作品短时间内的可疑票占比过高就自动停牌，等人工复核。默认「{data.defaults.windowMinutes} 分钟内
        至少 {data.defaults.minSamples} 票、可疑占比 ≥{Math.round(data.defaults.ratio * 100)}%、
        涉及 ≥{data.defaults.minFlaggedAccounts} 个账号」。改完 10 秒内生效，不用重启。
      </p>
      <div className={styles.row}>
        <label>
          <input
            type="checkbox"
            checked={data.enabled}
            onChange={(e) => void patch({ enabled: e.target.checked }, e.target.checked ? "已开启自动停牌" : "已关闭自动停牌（可疑票仍会标记，只是不再自动停）")}
          />
          自动停牌{data.enabled ? "已开启" : "已关闭"}
        </label>
        {data.overridden && <small>当前有后台覆盖</small>}
      </div>
      <div className={styles.grid}>
        {(
          [
            ["windowMinutes", "观察窗口（分钟）", "5–120"],
            ["minSamples", "窗口内最少票数", "3–100"],
            ["ratio", "可疑占比阈值", "0.1–0.95"],
            ["minFlaggedAccounts", "可疑账号数下限", "2–20"],
          ] as [keyof Autofuse, string, string][]
        ).map(([key, label, range]) => (
          <label key={key} className={styles.field}>
            <span>
              {label}
              <small>{range}</small>
            </span>
            <input
              value={form[key as string] ?? ""}
              disabled={!isOwner}
              title={isOwner ? undefined : "仅超级管理员可改阈值"}
              onChange={(e) => setDraft({ ...form, [key as string]: e.target.value })}
            />
          </label>
        ))}
      </div>
      {!isOwner && <small>阈值只有超级管理员能改；运营可以拨总开关止血。</small>}
      <div className={styles.acts}>
        <button
          className="btn"
          disabled={!isOwner || !draft}
          onClick={() =>
            void patch(
              {
                windowMinutes: Number(form.windowMinutes),
                minSamples: Number(form.minSamples),
                ratio: Number(form.ratio),
                minFlaggedAccounts: Number(form.minFlaggedAccounts),
              },
              "阈值已更新",
            )
          }
        >
          保存阈值
        </button>
        <button
          className="btn alt"
          disabled={!isOwner || !data.overridden}
          onClick={() => void patch({ reset: true }, "已恢复默认阈值")}
        >
          恢复默认
        </button>
      </div>
    </div>
  );
}

type IdentityCfg = {
  mode: "sso" | "local" | "both";
  envDefault: "sso" | "local" | "both";
  overridden: boolean;
  options: string[];
};

const IDENTITY_MODE_LABEL: Record<string, string> = {
  sso: "只认主站登录",
  local: "只认活动内注册",
  both: "两条路都开",
};

/** 登录身份模式：开盘当天主站票据抖了，超管要能当场切回活动内登录，不用上机器改 env。 */
function IdentityCard({ isOwner }: { isOwner: boolean }) {
  const cfg = useLoad<IdentityCfg>("/admin/identity");
  const [note, setNote] = useState("");

  if (cfg.error) return <Sect error={cfg.error} onRetry={cfg.reload} />;
  if (!cfg.data) return <p className={styles.hint}>加载中…</p>;
  const data = cfg.data;

  async function patch(body: Record<string, unknown>, ok: string) {
    try {
      await call("/admin/identity", { method: "PATCH", body: JSON.stringify(body) });
      setNote(ok);
      cfg.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "操作失败");
    }
  }

  return (
    <div className={styles.card}>
      {note && <p className={styles.note}>{note}</p>}
      <p className={styles.hint}>
        当前模式：<b>{IDENTITY_MODE_LABEL[data.mode]}</b>
        {data.overridden ? `（后台覆盖，环境变量是「${IDENTITY_MODE_LABEL[data.envDefault]}」）` : "（跟随环境变量）"}
        。改完 10 秒内生效，不用重启；已登录的人不会被踢下线。
      </p>
      <div className={styles.row}>
        {(["both", "local", "sso"] as const).map((mode) => (
          <button
            key={mode}
            className={data.mode === mode ? "btn" : "btn alt"}
            disabled={!isOwner || data.mode === mode}
            title={isOwner ? undefined : "只有超管能切"}
            onClick={() => void patch({ mode }, `已切到${IDENTITY_MODE_LABEL[mode]}`)}
          >
            {IDENTITY_MODE_LABEL[mode]}
          </button>
        ))}
      </div>
      {data.overridden && (
        <div className={styles.acts}>
          <button className="btn alt" disabled={!isOwner} onClick={() => void patch({ reset: true }, "已回落到环境变量")}>
            回落到环境变量（{IDENTITY_MODE_LABEL[data.envDefault]}）
          </button>
        </div>
      )}
      {!isOwner && <small>这个开关只有超级管理员能动。</small>}
    </div>
  );
}

function Risk({ isOwner }: { isOwner: boolean }) {
  const risk = useLoad<{ items: RiskRow[]; total: number }>("/admin/risk?limit=200");
  const [note, setNote] = useState("");
  if (risk.error) return <Sect error={risk.error} onRetry={risk.reload} />;
  if (!risk.data) return <p className={styles.hint}>加载中…</p>;

  async function exclude(id: string) {
    if (!confirm("剔除这笔投票？票会退出榜单、钱退回投资人。")) return;
    try {
      await call(`/admin/investments/${id}/exclude`, { method: "POST" });
      setNote("已剔除");
      risk.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "操作失败");
    }
  }

  return (
    <Sect>
      {note && <p className={styles.note}>{note}</p>}
      <AutofuseCard isOwner={isOwner} />
      <p className={styles.hint}>
        命中风控信号的投票（同设备多号、评语雷同、短时高频等）。只标记不自动拦，需要人看。
      </p>
      {!risk.data.items.length && <p className={styles.hint}>暂时没有可疑投票。</p>}
      <ul className={styles.list}>
        {risk.data.items.map((row) => (
          <li key={row.investmentId}>
            <div>
              <b>
                {row.workId} · {row.amount} 算力币
              </b>
              <small>
                {row.accountId} · {row.flags.join(" / ")} · {row.status}
              </small>
            </div>
            <div className={styles.acts}>
              {row.status === "valid" && (
                <button className="btn alt" onClick={() => void exclude(row.investmentId)}>
                  剔除
                </button>
              )}
            </div>
          </li>
        ))}
      </ul>
    </Sect>
  );
}

type UserRowItem = {
  accountId: string;
  nickname: string;
  source: "sso" | "local" | "dev";
  status: "active" | "frozen";
  balance: number;
  investedWorks: number;
  votesCast: number;
  worksSubmitted: number;
  identity: "creator" | "investor" | "both" | "newcomer";
  riskFlags: string[];
  deviceId: string | null;
  createdAt: string;
};

/** 身份是行为派生出来的标签，不锁能力：作者照样能投别人的作品。 */
const IDENTITY_LABEL: Record<UserRowItem["identity"], string> = {
  creator: "创作者",
  investor: "投资人",
  both: "双身份",
  newcomer: "旁观",
};

const IDENTITY_FILTERS: { key: "" | UserRowItem["identity"]; label: string }[] = [
  { key: "", label: "全部" },
  { key: "creator", label: "创作者" },
  { key: "investor", label: "投资人" },
  { key: "both", label: "双身份" },
  { key: "newcomer", label: "旁观" },
];

function Users() {
  const [who, setWho] = useState<"" | UserRowItem["identity"]>("");
  const [keyword, setKeyword] = useState("");
  // 提交态和输入框分开：边打字边请求会把后端打满，也看不清结果
  const [query, setQuery] = useState("");
  const params = `limit=200${who ? `&identity=${who}` : ""}${query ? `&q=${encodeURIComponent(query)}` : ""}`;
  const users = useLoad<{ items: UserRowItem[]; total: number }>(`/admin/users?${params}`, [who, query]);
  const [note, setNote] = useState("");
  const [armed, setArmed] = useState<string | null>(null);
  if (users.error) return <Sect error={users.error} onRetry={users.reload} />;
  if (!users.data) return <p className={styles.hint}>加载中…</p>;

  async function toggle(row: UserRowItem) {
    if (row.status !== "frozen" && armed !== row.accountId) {
      setArmed(row.accountId);
      setNote(`再点一次确认冻结 ${row.nickname}：冻结后不能再投票、写评语、投稿，已投的票保留。`);
      return;
    }
    setArmed(null);
    const next = row.status === "frozen" ? "active" : "frozen";
    try {
      await call(`/admin/users/${row.accountId}/status`, {
        method: "POST",
        body: JSON.stringify({
          status: next,
          reason: next === "frozen" ? "运营手动封停" : "解除封停",
        }),
      });
      setNote(next === "frozen" ? `已冻结 ${row.nickname}` : `已解冻 ${row.nickname}`);
      users.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "操作失败");
    }
  }

  return (
    <Sect>
      {note && <p className={styles.note}>{note}</p>}
      <p className={styles.hint}>
        共 {users.data.total} 个账号。身份按行为算：投过稿是创作者，投过票是投资人，两边都有就是双身份——标签只用来筛人，不锁能力。
        冻结只停「继续作恶」的能力，已投的票要不要退，去「可疑投票」单条剔除。
      </p>
      <div className={styles.row}>
        <input
          placeholder="按昵称或用户 ID 查（回车）"
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") setQuery(keyword.trim());
          }}
        />
        <button className="btn" onClick={() => setQuery(keyword.trim())}>
          查
        </button>
        {query && (
          <button
            className="btn alt"
            onClick={() => {
              setKeyword("");
              setQuery("");
            }}
          >
            清除
          </button>
        )}
        <button
          className="btn alt"
          onClick={() =>
            void download(
              `/admin/users/export?${params}`,
              `vibe-2026-users${who ? `-${who}` : ""}.csv`,
            )
          }
        >
          导出当前筛选（CSV）
        </button>
      </div>
      <div className={styles.chips}>
        {IDENTITY_FILTERS.map((f) => (
          <button
            key={f.key || "all"}
            className={styles.chip}
            data-on={who === f.key ? "1" : "0"}
            onClick={() => setWho(f.key)}
          >
            {f.label}
          </button>
        ))}
      </div>
      {!users.data.items.length && <p className={styles.hint}>这个筛选下没有用户。</p>}
      <ul className={styles.list}>
        {users.data.items.map((row) => (
          <li key={row.accountId}>
            <div>
              <b>
                {row.nickname} · {row.balance} 算力币
                {row.status === "frozen" && " · 已冻结"}
                <em className={styles.idtag} data-id={row.identity}>
                  {IDENTITY_LABEL[row.identity]}
                </em>
              </b>
              <small>
                {row.accountId} · {row.source} · 投了 {row.votesCast} 票 / {row.investedWorks} 件
                {row.worksSubmitted ? ` · 挂牌 ${row.worksSubmitted} 件` : ""}
                {row.riskFlags.length ? ` · ${row.riskFlags.join(" / ")}` : ""}
              </small>
            </div>
            <div className={styles.acts}>
              <button
                className={row.status === "frozen" ? "btn" : "btn alt"}
                onClick={() => void toggle(row)}
              >
                {row.status === "frozen"
                  ? "解冻"
                  : armed === row.accountId
                    ? "确认冻结"
                    : "冻结"}
              </button>
            </div>
          </li>
        ))}
      </ul>
    </Sect>
  );
}


type EventRowItem = {
  uid: string;
  type: string;
  payload: Record<string, unknown> | null;
  deviceId: string | null;
  requestId: string | null;
  createdAt: string;
};

const EVENT_TYPES = [
  "user.register",
  "user.login",
  "work.submit",
  "vote.invest",
  "share.redeem",
  "admin.decide",
];

/** 行为事件流：排查「这个人到底干了什么」的原始底座，只读。 */
function Events() {
  const [uid, setUid] = useState("");
  const [type, setType] = useState("");
  const [limit, setLimit] = useState("100");
  const [query, setQuery] = useState({ uid: "", type: "", limit: "100" });
  const events = useLoad<{ items: EventRowItem[]; total: number }>(
    `/admin/events?limit=${query.limit}${query.uid ? `&uid=${encodeURIComponent(query.uid)}` : ""}${
      query.type ? `&event_type=${encodeURIComponent(query.type)}` : ""
    }`,
    [query],
  );

  if (events.error) return <Sect error={events.error} onRetry={events.reload} />;

  return (
    <Sect>
      <p className={styles.hint}>
        按人、按类型翻原始事件，排查「这个账号什么时候注册、投了谁、是不是同一台设备」用。
        只读不改数据；要处置去「可疑投票」剔除或「用户与封停」冻结。
      </p>
      <div className={styles.row}>
        <input placeholder="用户 ID（留空看全部）" value={uid} onChange={(e) => setUid(e.target.value)} />
        <select value={type} onChange={(e) => setType(e.target.value)}>
          <option value="">全部类型</option>
          {EVENT_TYPES.map((item) => (
            <option key={item} value={item}>
              {item}
            </option>
          ))}
        </select>
        <select value={limit} onChange={(e) => setLimit(e.target.value)}>
          {["50", "100", "200", "500"].map((n) => (
            <option key={n} value={n}>
              最近 {n} 条
            </option>
          ))}
        </select>
        <button className="btn" onClick={() => setQuery({ uid: uid.trim(), type, limit })}>
          查
        </button>
      </div>
      {!events.data ? (
        <p className={styles.hint}>加载中…</p>
      ) : !events.data.items.length ? (
        <p className={styles.hint}>这个筛选下没有事件。</p>
      ) : (
        <ul className={styles.list}>
          {events.data.items.map((row, index) => (
            <li key={`${row.requestId ?? row.createdAt}-${index}`}>
              <div>
                <b>{row.type}</b>
                <small>
                  {row.createdAt.replace("T", " ").slice(0, 19)} · {row.uid}
                  {row.deviceId ? ` · 设备 ${row.deviceId}` : ""}
                  {row.requestId ? ` · rid ${row.requestId.slice(0, 8)}` : ""}
                </small>
                {row.payload && Object.keys(row.payload).length > 0 && (
                  <small>{JSON.stringify(row.payload)}</small>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </Sect>
  );
}

function pad(n: number) {
  return String(n).padStart(2, "0");
}

/** datetime-local 要的是本地时间 `YYYY-MM-DDTHH:mm`，不能直接用带时区的 ISO。 */
function toLocalInput(iso: string) {
  const date = new Date(iso);
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function EventWindow() {
  type Window = {
    opensAt: string;
    reallocateUntil: string;
    closeAt: string;
    awardsAt: string;
    phase: string;
    overridden: boolean;
    defaults: Record<string, string>;
  };
  const [data, setData] = useState<Window | null>(null);
  const [form, setForm] = useState<Record<string, string>>({});
  const [note, setNote] = useState("");
  const [armed, setArmed] = useState(false);

  const load = useCallback(() => {
    call<Window>("/admin/window")
      .then((next) => {
        setData(next);
        setForm({
          opensAt: toLocalInput(next.opensAt),
          reallocateUntil: toLocalInput(next.reallocateUntil),
          closeAt: toLocalInput(next.closeAt),
          awardsAt: toLocalInput(next.awardsAt),
        });
      })
      .catch((e: Error) => setNote(e.message));
  }, []);
  useEffect(load, [load]);

  const labels: [string, string][] = [
    ["opensAt", "开盘（此前只能看作品）"],
    ["reallocateUntil", "锁仓（停调仓 + 隐藏排名）"],
    ["closeAt", "截止（停止投票，进结算）"],
    ["awardsAt", "放榜（公开排名）"],
  ];

  async function save() {
    setNote("");
    try {
      const body: Record<string, string> = {};
      for (const [key] of labels) body[key] = new Date(form[key]).toISOString();
      const next = await call<Window>("/admin/window", {
        method: "PATCH",
        body: JSON.stringify(body),
      });
      setNote("已保存，10 秒内全进程生效（不用重启）");
      setData(next);
    } catch (e) {
      setNote(e instanceof Error ? e.message : "保存失败");
    }
  }

  async function reset() {
    if (!armed) {
      setArmed(true);
      setNote("再点一次「确认恢复默认」才会执行");
      return;
    }
    try {
      const next = await call<Window>("/admin/window", {
        method: "PATCH",
        body: JSON.stringify({ reset: true }),
      });
      setData(next);
      setArmed(false);
      setNote("已回落到 env 默认值");
      load();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "恢复失败");
    }
  }

  if (!data) return <p className={styles.hint}>{note || "加载中…"}</p>;
  return (
    <section className={styles.block}>
      <h3>时间窗{data.overridden ? "（有后台覆盖）" : "（默认值）"}</h3>
      <p className={styles.hint}>
        改完立即生效、不用重启容器；四个点必须严格递增。当前阶段：{data.phase}
      </p>
      {labels.map(([key, label]) => (
        <div className={styles.row} key={key}>
          <span>{label}</span>
          <input
            type="datetime-local"
            value={form[key] ?? ""}
            onChange={(e) => setForm((prev) => ({ ...prev, [key]: e.target.value }))}
          />
          <span className={styles.hint}>默认 {data.defaults[key].slice(5, 16).replace("T", " ")}</span>
        </div>
      ))}
      <div className={styles.row}>
        <button className="btn" onClick={() => void save()}>
          保存时间窗
        </button>
        <button className="btn alt" onClick={() => void reset()}>
          {armed ? "确认恢复默认" : "恢复 env 默认"}
        </button>
      </div>
      {note && <p className={styles.note}>{note}</p>}
    </section>
  );
}

function EventSwitch() {
  const [flags, setFlags] = useState<{
    tradingEnabled: boolean;
    awardsPublished: boolean;
    headline: string;
    pickOfTheDay: string;
    phase: string;
  } | null>(null);
  const [headline, setHeadline] = useState("");
  const [note, setNote] = useState("");

  const load = useCallback(() => {
    call<typeof flags>("/admin/event")
      .then((next) => {
        setFlags(next);
        setHeadline(next?.headline ?? "");
      })
      .catch((e: Error) => setNote(e.message));
  }, []);
  useEffect(load, [load]);

  async function patch(body: Record<string, unknown>) {
    try {
      await call("/admin/event", { method: "PATCH", body: JSON.stringify(body) });
      setNote("已保存");
      load();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "保存失败");
    }
  }

  if (!flags) return <p className={styles.hint}>{note || "加载中…"}</p>;
  return (
    <Sect>
      {note && <p className={styles.note}>{note}</p>}
      <p className={styles.hint}>当前阶段：{flags.phase}</p>
      <div className={styles.row}>
        <span>交易开关（关闭后停止投票）</span>
        <button
          className={flags.tradingEnabled ? "btn" : "btn alt"}
          onClick={() => void patch({ tradingEnabled: !flags.tradingEnabled })}
        >
          {flags.tradingEnabled ? "开启中 · 点击关闭" : "已关闭 · 点击开启"}
        </button>
      </div>
      <div className={styles.row}>
        <span>放榜（开启后公开获奖名单）</span>
        <button
          className={flags.awardsPublished ? "btn" : "btn alt"}
          onClick={() => void patch({ awardsPublished: !flags.awardsPublished })}
        >
          {flags.awardsPublished ? "已放榜 · 点击收回" : "未放榜 · 点击放榜"}
        </button>
      </div>
      <div className={styles.row}>
        <input
          value={headline}
          onChange={(e) => setHeadline(e.target.value)}
          placeholder="今日快讯文案"
        />
        <button className="btn" onClick={() => void patch({ headline })}>
          更新快讯
        </button>
      </div>
      <EventWindow />
      <GrantParams />
    </Sect>
  );
}

/** 发钞与挂牌参数：改完 10 秒内生效，不用重启容器。 */
function GrantParams() {
  const [params, setParams] = useState<{
    initialNotes: number;
    noteValue: number;
    shareDailyLimit: number;
    submitUntil: string;
    overridden: boolean;
  } | null>(null);
  const [note, setNote] = useState("");

  const load = useCallback(() => {
    call<typeof params>("/admin/params")
      .then(setParams)
      .catch((e: Error) => setNote(e.message));
  }, []);
  useEffect(load, [load]);

  async function patch(body: Record<string, unknown>) {
    try {
      const next = await call<typeof params>("/admin/params", {
        method: "PATCH",
        body: JSON.stringify(body),
      });
      setParams(next);
      setNote("已保存，10 秒内全量生效");
    } catch (e) {
      setNote(e instanceof Error ? e.message : "保存失败");
    }
  }

  if (!params) return <p className={styles.hint}>{note || "加载中…"}</p>;
  return (
    <>
      <h2>发钞与挂牌</h2>
      {note && <p className={styles.note}>{note}</p>}
      <p className={styles.hint}>
        每次注资固定 {params.noteValue} 算力币（= {params.noteValue} 票），不可改（历史票与结算口径已写死）；
        张数按自然日计算，{params.overridden ? "当前有后台覆盖值" : "当前全用 env 默认值"}。
      </p>
      <div className={styles.row}>
        <span>登录即领张数</span>
        <input
          type="number"
          min={0}
          max={10}
          value={params.initialNotes}
          onChange={(e) => setParams({ ...params, initialNotes: Number(e.target.value) })}
        />
        <button className="btn" onClick={() => void patch({ initialNotes: params.initialNotes })}>
          保存
        </button>
      </div>
      <div className={styles.row}>
        <span>每日邀请奖励上限</span>
        <input
          type="number"
          min={0}
          max={10}
          value={params.shareDailyLimit}
          onChange={(e) => setParams({ ...params, shareDailyLimit: Number(e.target.value) })}
        />
        <button
          className="btn"
          onClick={() => void patch({ shareDailyLimit: params.shareDailyLimit })}
        >
          保存
        </button>
      </div>
      <div className={styles.row}>
        <span>作品挂牌截止</span>
        <input
          type="datetime-local"
          value={params.submitUntil.slice(0, 16)}
          onChange={(e) =>
            setParams({
              ...params,
              submitUntil: e.target.value ? `${e.target.value}:00+08:00` : params.submitUntil,
            })
          }
        />
        <button className="btn" onClick={() => void patch({ submitUntil: params.submitUntil })}>
          保存
        </button>
      </div>
      <div className={styles.row}>
        <span>全部回落 env 默认值</span>
        <button className="btn alt" onClick={() => void patch({ reset: true })}>
          恢复默认
        </button>
      </div>
    </>
  );
}

type Grant = {
  grantId: string;
  award: string;
  recipient: string;
  form: string;
  credential?: string | null;
  status: string;
  note?: string | null;
  createdBy?: string | null;
  createdAt: string;
};

const FORM_LABEL: Record<string, string> = {
  token_pack: "算力包直充",
  voucher: "兑换码",
  cash: "现金/转账",
  trophy: "实物奖杯",
  other: "其他",
};
const GRANT_STATUS: Record<string, string> = {
  pending: "待发",
  sent: "已发",
  failed: "失败",
};

/** 发奖台账：奖金由合作方出，站内只记「谁得了什么、怎么发的、凭证号」。 */
function Awards() {
  const ledger = useLoad<Grant[]>("/admin/awards");
  const [award, setAward] = useState("2026 年度 Vibe 王 Top 1");
  const [recipient, setRecipient] = useState("");
  const [form, setForm] = useState("token_pack");
  const [credential, setCredential] = useState("");
  const [note, setNote] = useState("");

  async function create() {
    if (!recipient.trim()) return setNote("先填获奖人");
    try {
      await call("/admin/awards", {
        method: "POST",
        body: JSON.stringify({ award, recipient, form, credential: credential || null }),
      });
      setRecipient("");
      setCredential("");
      setNote("已登记");
      ledger.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "登记失败");
    }
  }

  async function update(grantId: string, body: Record<string, unknown>) {
    try {
      await call(`/admin/awards/${grantId}`, { method: "PATCH", body: JSON.stringify(body) });
      ledger.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "更新失败");
    }
  }

  if (ledger.error) return <Sect error={ledger.error} onRetry={ledger.reload} />;
  if (!ledger.data) return <p className={styles.hint}>加载中…</p>;
  return (
    <Sect>
      <h2>登记发奖</h2>
      {note && <p className={styles.note}>{note}</p>}
      <div className={styles.row}>
        <input value={award} onChange={(e) => setAward(e.target.value)} placeholder="奖项名" />
        <input
          value={recipient}
          onChange={(e) => setRecipient(e.target.value)}
          placeholder="获奖人 / 作品署名"
        />
        <select value={form} onChange={(e) => setForm(e.target.value)}>
          {Object.entries(FORM_LABEL).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
        <input
          value={credential}
          onChange={(e) => setCredential(e.target.value)}
          placeholder="兑换码 / 流水号 / 物流单号"
        />
        <button className="btn" onClick={() => void create()}>
          登记
        </button>
      </div>

      <h2>发放记录（{ledger.data.length}）</h2>
      {!ledger.data.length && <p className={styles.hint}>还没有记录。放榜后在这里逐条登记。</p>}
      <ul className={styles.list}>
        {ledger.data.map((grant) => (
          <li key={grant.grantId}>
            <div>
              <b>{grant.award}</b>
              <p className={styles.hint}>
                {grant.recipient} · {FORM_LABEL[grant.form] ?? grant.form}
                {grant.credential ? ` · ${grant.credential}` : ""}
                {grant.createdBy ? ` · 经办 ${grant.createdBy}` : ""}
              </p>
            </div>
            <div className={styles.row}>
              <span className={styles.note}>{GRANT_STATUS[grant.status] ?? grant.status}</span>
              {grant.status !== "sent" && (
                <button className="btn" onClick={() => void update(grant.grantId, { status: "sent" })}>
                  标记已发
                </button>
              )}
              {grant.status === "sent" && (
                <button
                  className="btn alt"
                  onClick={() => void update(grant.grantId, { status: "failed" })}
                >
                  标记失败
                </button>
              )}
            </div>
          </li>
        ))}
      </ul>
    </Sect>
  );
}

/** 播报与评语：午间快讯一键生成，评语一键导出做研报。 */
function Ops() {
  const [text, setText] = useState("");
  const [stats, setStats] = useState<Record<string, number> | null>(null);
  const [note, setNote] = useState("");
  const [includeExcluded, setIncludeExcluded] = useState(false);

  async function generate() {
    try {
      const data = await call<{ day: string; text: string; stats: Record<string, number> }>(
        "/admin/broadcast",
      );
      setText(data.text);
      setStats(data.stats);
      setNote("");
    } catch (e) {
      setNote(e instanceof Error ? e.message : "生成失败");
    }
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setNote("已复制，可直接发群");
    } catch {
      setNote("复制失败，请手动选中");
    }
  }

  return (
    <Sect>
      <h2>午间播报</h2>
      {note && <p className={styles.note}>{note}</p>}
      <p className={styles.hint}>
        口径：只说作品数与入场人数，不报票数、不报金额、不报排名，收盘统一揭晓。
      </p>
      <div className={styles.row}>
        <button className="btn" onClick={() => void generate()}>
          生成今日文案
        </button>
        {text && (
          <button className="btn alt" onClick={() => void copy()}>
            复制
          </button>
        )}
      </div>
      {text && <textarea readOnly value={text} rows={4} />}
      {stats && (
        <p className={styles.hint}>
          在架 {stats.listedWorks} 件 · 投资人 {stats.investors} 位 · 今日投资{" "}
          {stats.todayInvestments} 笔 · 今日新增 {stats.todayNewUsers} 人
        </p>
      )}

      <h2>评语研报导出</h2>
      <p className={styles.hint}>
        每条投票都带 ≥8 字体验评语，导出后可直接做《年度投资人评语研报》。
      </p>
      <div className={styles.row}>
        <label>
          <input
            type="checkbox"
            checked={includeExcluded}
            onChange={(e) => setIncludeExcluded(e.target.checked)}
          />{" "}
          含已剔除的投票
        </label>
        <button
          className="btn"
          onClick={() =>
            void download(
              `/admin/comments/export?includeExcluded=${includeExcluded}`,
              `vibe-2026-comments-${new Date().toISOString().slice(0, 10)}.csv`,
            ).catch((e: Error) => setNote(e.message))
          }
        >
          导出评语 CSV
        </button>
      </div>
    </Sect>
  );
}

function Settle({ isOwner }: { isOwner: boolean }) {
  const awards = useLoad<{
    totalPool: number;
    creatorPoolShare: number;
    creatorWeights: number[];
    investorWeights: number[];
    overridden: boolean;
    defaults: Record<string, unknown>;
  }>("/admin/awards/config");
  const [awardForm, setAwardForm] = useState<{
    totalPool: string;
    creatorPoolShare: string;
    creatorWeights: string[];
    investorWeights: string[];
  } | null>(null);
  const [awardNote, setAwardNote] = useState("");

  // 第一次读到配置时铺进表单，之后用户改的输入不被覆盖
  useEffect(() => {
    if (!awards.data || awardForm) return;
    setAwardForm({
      totalPool: String(awards.data.totalPool || ""),
      creatorPoolShare: String(Math.round(awards.data.creatorPoolShare * 1000) / 10),
      creatorWeights: awards.data.creatorWeights.map((w) => String(w)),
      investorWeights: awards.data.investorWeights.map((w) => String(w)),
    });
  }, [awards.data, awardForm]);

  async function saveAwards(reset = false) {
    if (!isOwner) {
      setAwardNote("奖池只给超级管理员改，这一步请找李梨");
      return;
    }
    try {
      if (reset) {
        await call("/admin/awards/config", {
          method: "PATCH",
          body: JSON.stringify({ reset: true }),
        });
        setAwardForm(null);
        awards.reload();
        setAwardNote("已回滚到默认口径");
        return;
      }
      if (!awardForm) return;
      const share = Number(awardForm.creatorPoolShare) / 100;
      await call("/admin/awards/config", {
        method: "PATCH",
        body: JSON.stringify({
          totalPool: Number(awardForm.totalPool || 0),
          creatorPoolShare: share,
          creatorWeights: awardForm.creatorWeights.map(Number),
          investorWeights: awardForm.investorWeights.map(Number),
        }),
      });
      awards.reload();
      setAwardNote("已保存，结算预览和导出立即用新口径");
    } catch (e) {
      setAwardNote(e instanceof Error ? e.message : "保存失败");
    }
  }

  const settlement = useLoad<{
    ranked: { workId: string; votes: number }[];
    creators: { workId: string; rank: number; share: number }[];
    investors: { accountId: string; share: number }[];
    creatorTotal: number;
    investorTotal: number;
  }>("/admin/settlement");
  const snapshots = useLoad<{ items: { day: string; takenAt: string; phase: string }[] }>(
    "/admin/snapshots",
  );
  const [pool, setPool] = useState("");
  const [note, setNote] = useState("");

  async function exportCsv() {
    if (!isOwner) {
      setNote("结算导出只给超级管理员，避免口径被改过之后又出一份名单");
      return;
    }
    try {
      const token = localStorage.getItem(KEY) ?? "";
      const query = pool ? `?totalPool=${encodeURIComponent(pool)}` : "";
      const response = await fetch(`${API}/admin/settlement/export${query}`, {
        headers: { authorization: `Bearer ${token}` },
      });
      if (!response.ok) throw new Error(`导出失败（${response.status}）`);
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `vibe-2026-settlement-${new Date().toISOString().slice(0, 10)}.csv`;
      link.click();
      URL.revokeObjectURL(url);
      setNote("名单已下载");
    } catch (e) {
      setNote(e instanceof Error ? e.message : "导出失败");
    }
  }

  async function takeSnapshot() {
    try {
      await call("/admin/snapshots", { method: "POST" });
      setNote("已补打今天的快照");
      snapshots.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "补打失败");
    }
  }

  return (
    <Sect>
      {note && <p className={styles.note}>{note}</p>}
      <h2>奖池与分配</h2>
      <p className={styles.hint}>
        总池金额填 0 表示还没定，结算与导出只出比例。名次权重是相对值，按各自总和归一化：
        默认 25/15/12/10/8 加起来等于创作者池 70%，所以改池子占比不用连带改这五个数。
      </p>
      {awardForm && (
        <>
          <div className={styles.row}>
            <input
              value={awardForm.totalPool}
              onChange={(e) => setAwardForm({ ...awardForm, totalPool: e.target.value })}
              placeholder="奖金总额（元），0 = 未定"
              inputMode="decimal"
            />
            <label>
              创作者池占总池{" "}
              <input
                value={awardForm.creatorPoolShare}
                onChange={(e) =>
                  setAwardForm({ ...awardForm, creatorPoolShare: e.target.value })
                }
                inputMode="decimal"
                style={{ width: "4em" }}
              />{" "}
              %
            </label>
          </div>
          <div className={styles.row}>
            <span>创作者 Top1–5 权重</span>
            {awardForm.creatorWeights.map((w, i) => (
              <input
                key={`cw-${i}`}
                value={w}
                onChange={(e) => {
                  const next = [...awardForm.creatorWeights];
                  next[i] = e.target.value;
                  setAwardForm({ ...awardForm, creatorWeights: next });
                }}
                inputMode="decimal"
                style={{ width: "4em" }}
              />
            ))}
          </div>
          <div className={styles.row}>
            <span>投资人 Top1–5 权重</span>
            {awardForm.investorWeights.map((w, i) => (
              <input
                key={`iw-${i}`}
                value={w}
                onChange={(e) => {
                  const next = [...awardForm.investorWeights];
                  next[i] = e.target.value;
                  setAwardForm({ ...awardForm, investorWeights: next });
                }}
                inputMode="decimal"
                style={{ width: "4em" }}
              />
            ))}
          </div>
          <div className={styles.row}>
            <button
              className="btn"
              onClick={() => void saveAwards()}
              disabled={!isOwner}
              title={isOwner ? undefined : "仅超级管理员可改"}
            >
              保存奖池口径
            </button>
            <button
              className="btn alt"
              onClick={() => void saveAwards(true)}
              disabled={!isOwner}
              title={isOwner ? undefined : "仅超级管理员可改"}
            >
              回滚默认
            </button>
            {awards.data?.overridden && <small>（当前为后台覆盖值）</small>}
            {!isOwner && <small>奖池与分配只有超级管理员能改</small>}
          </div>
          {awardNote && <p className={styles.note}>{awardNote}</p>}
        </>
      )}

      <h2>结算预览</h2>
      {!settlement.data ? (
        <p className={styles.hint}>{settlement.error || "加载中…"}</p>
      ) : (
        <>
          <p className={styles.hint}>
            创作者池占比 {(settlement.data.creatorTotal * 100).toFixed(0)}% · 投资人池占比{" "}
            {(settlement.data.investorTotal * 100).toFixed(0)}%
          </p>
          <div className={styles.row}>
            <input
              value={pool}
              onChange={(e) => setPool(e.target.value)}
              placeholder="奖金总额（元），留空只出比例"
              inputMode="numeric"
            />
            <button
              className="btn"
              onClick={() => void exportCsv()}
              disabled={!isOwner}
              title={isOwner ? undefined : "仅超级管理员可导出"}
            >
              下载发奖名单 CSV
            </button>
            {!isOwner && <small>导出只给超级管理员</small>}
          </div>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>创作者名次</th>
                <th>作品</th>
                <th>占奖金池</th>
              </tr>
            </thead>
            <tbody>
              {settlement.data.creators.map((row) => (
                <tr key={`${row.workId}-${row.rank}`}>
                  <td>{row.rank}</td>
                  <td>{row.workId}</td>
                  <td>{(row.share * 100).toFixed(0)}%</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      <h2>每日快照</h2>
      <div className={styles.row}>
        <button onClick={() => void takeSnapshot()}>补打今天</button>
      </div>
      <ul className={styles.list}>
        {(snapshots.data?.items ?? []).map((row) => (
          <li key={row.day}>
            <div>
              <b>{row.day}</b>
              <small>
                {row.phase} · {row.takenAt}
              </small>
            </div>
          </li>
        ))}
      </ul>
    </Sect>
  );
}

type AdminAccount = {
  id: string;
  email: string;
  name: string;
  role: "owner" | "ops";
  status: "active" | "disabled";
  createdAt: string;
  lastLoginAt: string | null;
  createdBy: string | null;
};

/**
 * 后台账号管理（仅超级管理员）。
 *
 * 运营各用各的账号，不是共用一个密钥：审计能指到人，角色决定能不能碰钱。
 * 停用是当场生效的（后端每次请求回查账号状态），不用等令牌过期。
 */
function Accounts({ selfId }: { selfId: string | null }) {
  const list = useLoad<{ items: AdminAccount[] }>("/admin/accounts");
  const [note, setNote] = useState("");
  const [form, setForm] = useState({ email: "", name: "", password: "", role: "ops" });
  const [resetting, setResetting] = useState("");
  const [newPassword, setNewPassword] = useState("");

  async function create() {
    setNote("");
    try {
      await call<AdminAccount>("/admin/accounts", {
        method: "POST",
        body: JSON.stringify({ ...form, email: form.email.trim(), name: form.name.trim() }),
      });
      setForm({ email: "", name: "", password: "", role: "ops" });
      setNote("已建立，把邮箱和初始密码发给他，让他登录后自己改");
      list.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "建立失败");
    }
  }

  async function patch(id: string, body: Record<string, string>, done: string) {
    setNote("");
    try {
      await call<AdminAccount>(`/admin/accounts/${id}`, {
        method: "PATCH",
        body: JSON.stringify(body),
      });
      setNote(done);
      list.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "操作失败");
    }
  }

  return (
    <Sect>
      {note && <p className={styles.note}>{note}</p>}
      <h2>新增账号</h2>
      <p className={styles.hint}>
        运营只做日常：审稿、复核可疑投票、封停、开关盘、发奖台账、规则文案与限流。
        超管多三件：改奖池、导出结算、管这份名单。密码至少 8 位且带字母和数字。
      </p>
      <div className={styles.row}>
        <input
          value={form.email}
          placeholder="邮箱"
          onChange={(e) => setForm({ ...form, email: e.target.value })}
        />
        <input
          value={form.name}
          placeholder="显示名（进审计）"
          onChange={(e) => setForm({ ...form, name: e.target.value })}
        />
        <input
          type="password"
          value={form.password}
          placeholder="初始密码"
          onChange={(e) => setForm({ ...form, password: e.target.value })}
        />
        <select
          value={form.role}
          onChange={(e) => setForm({ ...form, role: e.target.value })}
        >
          <option value="ops">运营</option>
          <option value="owner">超级管理员</option>
        </select>
        <button
          className="btn"
          onClick={() => void create()}
          disabled={!form.email.trim() || !form.name.trim() || form.password.length < 8}
        >
          新增
        </button>
      </div>

      <h2>现有账号</h2>
      <table className={styles.table}>
        <thead>
          <tr>
            <th>显示名</th>
            <th>邮箱</th>
            <th>角色</th>
            <th>状态</th>
            <th>最近登录</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {(list.data?.items ?? []).map((row) => (
            <tr key={row.id}>
              <td>
                {row.name}
                {row.id === selfId && <small>（我）</small>}
              </td>
              <td>{row.email}</td>
              <td>
                <em className={styles.role} data-role={row.role}>
                  {ROLE_LABEL[row.role]}
                </em>
              </td>
              <td>{row.status === "active" ? "在用" : "已停用"}</td>
              <td>{row.lastLoginAt ?? "—"}</td>
              <td className={styles.acts}>
                <button
                  onClick={() =>
                    void patch(
                      row.id,
                      { role: row.role === "owner" ? "ops" : "owner" },
                      `${row.name} 已改为${row.role === "owner" ? "运营" : "超级管理员"}`,
                    )
                  }
                >
                  {row.role === "owner" ? "降为运营" : "升为超管"}
                </button>
                <button
                  onClick={() =>
                    void patch(
                      row.id,
                      { status: row.status === "active" ? "disabled" : "active" },
                      `${row.name} 已${row.status === "active" ? "停用" : "恢复"}`,
                    )
                  }
                >
                  {row.status === "active" ? "停用" : "恢复"}
                </button>
                <button
                  onClick={() => {
                    setResetting(row.id);
                    setNewPassword("");
                  }}
                >
                  重置密码
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {resetting && (
        <div className={styles.row}>
          <span>给 {list.data?.items.find((r) => r.id === resetting)?.name} 设新密码</span>
          <input
            type="password"
            value={newPassword}
            placeholder="新密码（≥8 位，字母+数字）"
            onChange={(e) => setNewPassword(e.target.value)}
          />
          <button
            className="btn"
            disabled={newPassword.length < 8}
            onClick={() => {
              void patch(resetting, { password: newPassword }, "密码已重置，旧密码立即失效");
              setResetting("");
            }}
          >
            确认重置
          </button>
          <button className="btn alt" onClick={() => setResetting("")}>
            取消
          </button>
        </div>
      )}

      <p className={styles.hint}>
        停用当场生效：对方手里的令牌下一次请求就会被拒，不用等 12 小时过期。
        最后一个在用的超级管理员不能被降级或停用，这是防止把自己锁在门外。
      </p>
    </Sect>
  );
}

function Audit() {
  const [note, setNote] = useState("");
  const audit = useLoad<{
    items: {
      auditId: string;
      action: string;
      actorId: string | null;
      target: string | null;
      detail: string | null;
      createdAt: string;
    }[];
    total: number;
  }>("/admin/audit?limit=100");
  async function exportCsv() {
    try {
      const token = localStorage.getItem(KEY) ?? "";
      const response = await fetch(`${API}/admin/audit/export?limit=2000`, {
        headers: { authorization: `Bearer ${token}` },
      });
      if (!response.ok) throw new Error(`导出失败（${response.status}）`);
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `vibe-2026-audit-${new Date().toISOString().slice(0, 10)}.csv`;
      link.click();
      URL.revokeObjectURL(url);
      setNote("已下载 CSV（含操作人署名）");
    } catch (e) {
      setNote(e instanceof Error ? e.message : "导出失败");
    }
  }

  if (audit.error) return <Sect error={audit.error} onRetry={audit.reload} />;
  if (!audit.data) return <p className={styles.hint}>加载中…</p>;
  return (
    <Sect>
      <p className={styles.hint}>共 {audit.data.total} 条，最近 100 条。</p>
      <div className={styles.row}>
        <button className="btn" onClick={() => void exportCsv()}>
          导出 CSV（最多 2000 条）
        </button>
        {note && <span className={styles.note}>{note}</span>}
      </div>
      <table className={styles.table}>
        <thead>
          <tr>
            <th>动作</th>
            <th>操作人</th>
            <th>对象</th>
            <th>详情</th>
          </tr>
        </thead>
        <tbody>
          {audit.data.items.map((row) => (
            <tr key={row.auditId}>
              <td>{row.action}</td>
              <td>{row.actorId ?? "—"}</td>
              <td>{row.target ?? "—"}</td>
              <td>{row.detail ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Sect>
  );
}

type RulesCopyData = {
  lead: string;
  note: string;
  timeline: { when: string; title: string; detail: string }[];
  voting: { key: string; value: string }[];
  fairPlay: { key: string; value: string }[];
  tokendance: { key: string; value: string }[];
  settlement: string[];
  privacy: string[];
  overridden: boolean;
  defaults: Record<string, unknown>;
};


/** 作品状态 → 人话；名单要能直接给甲方看，不能出现 listed 这种代码值 */
const WORK_STATUS: Record<string, string> = {
  pending: "待审",
  listed: "在架",
  rejected: "已驳回",
  halted: "停牌复核",
};

type TokendanceData = {
  items: {
    workId: string;
    number: string;
    title: string;
    author: string;
    authorId: string;
    appUrl: string;
    modelSlug: string | null;
    tokenPay: boolean;
    status: string;
    createdAt: string;
  }[];
  total: number;
  usageNote: string;
};

/**
 * 观猹赛道名单：与甲方对账、评奖都以这份为准。
 *
 * 消耗数据故意不做成可编辑字段——系统里手填一份、甲方后台又有一份，
 * 出现两个数就对不清账。拿不到官方导出就明写「待甲方提供」。
 */
function Tokendance() {
  const list = useLoad<TokendanceData>("/admin/tokendance");
  const [note, setNote] = useState("");

  async function exportCsv() {
    setNote("");
    try {
      await download("/admin/tokendance.csv", "观猹赛道名单.csv");
      setNote("已下载 CSV");
    } catch (e) {
      setNote(e instanceof Error ? e.message : "导出失败");
    }
  }

  if (list.error) return <Sect error={list.error} onRetry={list.reload} />;
  if (!list.data) return <p className={styles.hint}>加载中…</p>;
  return (
    <Sect>
      <p className={styles.hint}>
        参评作品 {list.data.total} 件。归因地址一址一作、登记后不可改；导出即对账口径。
      </p>
      <div className={styles.row}>
        <button className="btn" onClick={() => void exportCsv()}>
          导出 CSV
        </button>
        {note && <span className={styles.note}>{note}</span>}
      </div>
      <p className={styles.hint}>{list.data.usageNote}</p>
      {!list.data.items.length && <p className={styles.hint}>还没有作品参评观猹专项奖。</p>}
      {!!list.data.items.length && (
        <table className={styles.table}>
          <thead>
            <tr>
              <th>编号</th>
              <th>作品</th>
              <th>作者</th>
              <th>App URL</th>
              <th>模型</th>
              <th>已接入</th>
              <th>状态</th>
              <th>报名时间</th>
            </tr>
          </thead>
          <tbody>
            {list.data.items.map((row) => (
              <tr key={row.workId}>
                <td>{row.number}</td>
                <td>{row.title}</td>
                <td>{row.author}</td>
                <td>{row.appUrl}</td>
                <td>{row.modelSlug ?? "—"}</td>
                <td>{row.tokenPay ? "是" : "否"}</td>
                <td>{WORK_STATUS[row.status] ?? row.status}</td>
                <td>{row.createdAt}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Sect>
  );
}

type TdUserRow = {
  accountId: string;
  nickname: string;
  email?: string | null;
  bound: boolean;
  userId?: string | null;
  keyStatus?: "active" | "invalid" | null;
  balance?: number | null;
  calls7d: number;
  cost7d: number;
  appUrls?: { appUrl?: string; calls?: number; tokens?: number }[];
  lastCallAt?: string | null;
  checkedAt?: string | null;
  hasTrackWork: boolean;
  workId?: string | null;
  workTitle?: string | null;
};
type TdUsersData = {
  items: TdUserRow[];
  total: number;
  refreshedAt?: string | null;
  usageNote: string;
};
type TdRefresh = { refreshed: number; failed: number; skipped: number; refreshedAt: string };
type TdCheck = {
  workId: string;
  ok: boolean;
  items: { key: string; label: string; ok: boolean; detail?: string | null; blocking: boolean }[];
};

/** 观猹用户：全部用户一屏，已绑定的带余额与近 7 天消耗，未绑定的明确标"无数据"。 */
function TokendanceUsers() {
  const [only, setOnly] = useState("all");
  const list = useLoad<TdUsersData>(`/admin/tokendance/users?only=${only}`, [only]);
  const [note, setNote] = useState("");
  const [checking, setChecking] = useState("");
  const [checkNote, setCheckNote] = useState("");

  async function checkWork(workId: string) {
    setChecking(workId);
    setCheckNote("");
    try {
      const result = await call<TdCheck>("/works/" + workId + "/tokendance/check", {
        method: "POST",
      });
      setCheckNote(
        `自检${result.ok ? "通过" : "有问题"}：` +
          result.items
            .map((item) => `${item.ok ? "✓" : item.blocking ? "✗" : "!"} ${item.label}${item.detail ? "（" + item.detail + "）" : ""}`)
            .join("；"),
      );
    } catch (e) {
      setCheckNote(e instanceof Error ? e.message : "自检失败");
    } finally {
      setChecking("");
    }
  }

  async function refresh(accountId?: string) {
    setNote("");
    try {
      const result = await call<TdRefresh>("/admin/tokendance/refresh", {
        method: "POST",
        body: JSON.stringify(accountId ? { accountId } : { limit: 20 }),
      });
      setNote(
        `刷新完成：成功 ${result.refreshed}，失败 ${result.failed}，跳过 ${result.skipped}（${result.refreshedAt}）`,
      );
      list.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "刷新失败");
    }
  }

  return (
    <Sect>
      <p className={styles.hint}>
        共 {list.data?.total ?? 0} 个账号。观猹官方没有平台级接口，这里的数字是用每个人的 Key
        逐个拉回来的快照，未绑定的人没有数据（不是 0）。
      </p>
      <div className={styles.row}>
        <select value={only} onChange={(e) => setOnly(e.target.value)}>
          <option value="all">全部用户</option>
          <option value="bound">只看已绑定</option>
          <option value="unbound">只看未绑定</option>
          <option value="invalid">只看 Key 失效</option>
          <option value="track">只看参赛者</option>
        </select>
        <button className="btn" onClick={() => void refresh()}>
          刷新前 20 个
        </button>
        {list.data?.refreshedAt && (
          <span className={styles.note}>最近刷新 {list.data.refreshedAt}</span>
        )}
      </div>
      {note && <p className={styles.note}>{note}</p>}
      {list.error && <p className={styles.note}>{list.error}</p>}
      {!list.data && <p className={styles.hint}>加载中…</p>}
      {list.data && !list.data.items.length && <p className={styles.hint}>这个筛选下没有账号。</p>}
      {!!list.data?.items.length && (
        <table className={styles.table}>
          <thead>
            <tr>
              <th>账号</th>
              <th>昵称</th>
              <th>邮箱</th>
              <th>观猹</th>
              <th>余额</th>
              <th>近 7 天调用</th>
              <th>近 7 天消耗</th>
              <th>按 App URL 的 tokens</th>
              <th>最后调用</th>
              <th>赛道</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {list.data.items.map((row) => (
              <tr key={row.accountId}>
                <td>{row.accountId}</td>
                <td>{row.nickname}</td>
                <td>{row.email ?? "—"}</td>
                <td>
                  {row.bound
                    ? row.keyStatus === "invalid"
                      ? "Key 已失效"
                      : `已绑定 ${row.userId?.slice(-6) ?? ""}`
                    : "未绑定"}
                </td>
                <td>{row.balance == null ? "—" : `¥${row.balance.toFixed(2)}`}</td>
                <td>{row.bound ? row.calls7d : "—"}</td>
                <td>{row.bound ? `¥${row.cost7d.toFixed(2)}` : "—"}</td>
                <td>
                  {row.bound && row.appUrls?.length
                    ? row.appUrls.map((a, idx) => (
                        <div key={`${a.appUrl ?? "unknown"}-${idx}`}>
                          <code>{a.appUrl}</code> · {(a.tokens ?? 0).toLocaleString()} tokens
                        </div>
                      ))
                    : "—"}
                </td>
                <td>{row.lastCallAt ?? "—"}</td>
                <td>
                  {row.hasTrackWork ? (
                    <button
                      className="btn alt"
                      disabled={!row.workId || checking === row.workId}
                      onClick={() => row.workId && void checkWork(row.workId)}
                      title={row.workTitle ?? undefined}
                    >
                      {checking === row.workId ? "自检中…" : "自检"}
                    </button>
                  ) : (
                    "—"
                  )}
                </td>
                <td>
                  {row.bound && (
                    <button className="btn alt" onClick={() => void refresh(row.accountId)}>
                      刷新
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {list.data && <p className={styles.hint}>{list.data.usageNote}</p>}
      {checkNote && <p className={styles.note}>{checkNote}</p>}
      <TokendanceLeaderboard />
    </Sect>
  );
}

type TdAppRow = {
  appUrl: string;
  calls: number;
  cost: number;
  accounts: number;
  workId?: string | null;
  workTitle?: string | null;
  author?: string | null;
};
type TdAppData = { items: TdAppRow[]; refreshedAt?: string | null; usageNote: string };

/** 来源消耗榜：哪个作品/地址把 token 吃了。对不上作品的多半是地址填错。 */
function TokendanceLeaderboard() {
  const list = useLoad<TdAppData>("/admin/tokendance/leaderboard?limit=30");
  return (
    <div>
      <h3>调用来源榜（近 7 天）</h3>
      <p className={styles.hint}>
        按 App URL 聚合各用户的用量快照。能对上作品的显示作品名；对不上的通常是作者把地址填错了，
        或者调用不是从参评作品发出来的。
      </p>
      {list.error && <p className={styles.note}>{list.error}</p>}
      {!list.data && <p className={styles.hint}>加载中…</p>}
      {list.data && !list.data.items.length && <p className={styles.hint}>还没有调用记录。</p>}
      {!!list.data?.items.length && (
        <table className={styles.table}>
          <thead>
            <tr>
              <th>调用来源</th>
              <th>作品</th>
              <th>作者</th>
              <th>调用次数</th>
              <th>消耗</th>
              <th>涉及账号</th>
            </tr>
          </thead>
          <tbody>
            {list.data.items.map((row) => (
              <tr key={row.appUrl}>
                <td>{row.appUrl}</td>
                <td>{row.workTitle ?? "（对不上作品）"}</td>
                <td>{row.author ?? "—"}</td>
                <td>{row.calls}</td>
                <td>¥{row.cost.toFixed(2)}</td>
                <td>{row.accounts}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

type TdCodeRow = {
  code: string;
  faceValue: number;
  batch: string;
  status: string;
  accountId?: string | null;
  credits?: number | null;
  note?: string | null;
  createdAt: string;
  claimedAt?: string | null;
  redeemedAt?: string | null;
};
type TdCodesData = { stats: Record<string, number>; items: TdCodeRow[] };
type TdImport = { added: number; duplicate: number; received: number; stats: Record<string, number> };
type TdBatchRow = {
  batch: string;
  faceValueMin: number;
  faceValueMax: number;
  total: number;
  unused: number;
  closed: boolean;
};
type TdBatchData = { items: TdBatchRow[]; closed: string[] };

type TdPayRowUI = {
  sessionId: string;
  accountId: string;
  nickname: string | null;
  amount: number;
  status: string;
  createdAt: string;
  checkedAt: string | null;
  paidAt: string | null;
  polls: number;
  note: string | null;
};
type TdPayData = { items: TdPayRowUI[]; total: number; statusCounts: Record<string, number> };

const PAY_STATUS: Record<string, string> = {
  pending: "待支付",
  paid: "已到账",
  failed: "失败",
  closed: "已关闭",
  refunded: "已退款",
};

function fmtTime(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value
    : date.toLocaleString("zh-CN", { hour12: false });
}

/** 观猹充值记录：钱是用户直接付给观猹的，不经我们手；但每一笔都得能查到是谁、多少、最后成没成。 */
function TokendancePayments() {
  const PAGE = 100;
  const [status, setStatus] = useState("");
  const [accountId, setAccountId] = useState("");
  const [offset, setOffset] = useState(0);
  const [note, setNote] = useState("");
  const query = new URLSearchParams({ limit: String(PAGE), offset: String(offset) });
  if (status) query.set("status", status);
  if (accountId.trim()) query.set("accountId", accountId.trim());
  const list = useLoad<TdPayData>(`/admin/tokendance/payments?${query.toString()}`, [
    status,
    accountId,
    offset,
  ]);
  const counts = list.data?.statusCounts ?? {};
  const total = list.data?.total ?? 0;

  async function exportCsv() {
    setNote("");
    try {
      await download(
        "/admin/tokendance/payments.csv",
        `观猹充值记录-${new Date().toISOString().slice(0, 10)}.csv`,
      );
    } catch (e) {
      setNote(e instanceof Error ? e.message : "导出失败");
    }
  }

  return (
    <Sect>
      <p className={styles.hint}>
        这里是「发起过的充值」，不是观猹的收款账本：钱直接进观猹，我们只记会话、金额和查询结果。
        只有状态为「已到账」才算真的付进去了；用户在观猹侧自己充的、没经过这个页面的，这里看不到。
      </p>
      <p className={styles.hint}>
        待支付 {counts.pending ?? 0}　已到账 {counts.paid ?? 0}　失败 {counts.failed ?? 0}　
        已关闭 {counts.closed ?? 0}　已退款 {counts.refunded ?? 0}
      </p>
      <div className={styles.row}>
        <select
          value={status}
          onChange={(e) => {
            setStatus(e.target.value);
            setOffset(0);
          }}
        >
          <option value="">全部状态</option>
          {Object.entries(PAY_STATUS).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
        <input
          type="text"
          placeholder="按 accountId 精确查某人"
          value={accountId}
          onChange={(e) => {
            setAccountId(e.target.value);
            setOffset(0);
          }}
        />
        <button className="btn alt" onClick={() => void exportCsv()}>
          导出 CSV
        </button>
        <button className="btn alt" onClick={() => list.reload()}>
          刷新
        </button>
      </div>
      {note && <p className={styles.note}>{note}</p>}
      {list.error && <p className={styles.note}>{list.error}</p>}
      <table className={styles.table}>
        <thead>
          <tr>
            <th>发起时间</th>
            <th>用户</th>
            <th>金额</th>
            <th>状态</th>
            <th>确认时间</th>
            <th>查询</th>
            <th>会话</th>
          </tr>
        </thead>
        <tbody>
          {(list.data?.items ?? []).map((row) => (
            <tr key={row.sessionId}>
              <td>{fmtTime(row.createdAt)}</td>
              <td>
                {row.nickname ?? "—"}
                <br />
                <small>{row.accountId}</small>
              </td>
              <td>¥{row.amount}</td>
              <td>{PAY_STATUS[row.status] ?? row.status}</td>
              <td>{fmtTime(row.checkedAt)}</td>
              <td>{row.polls}</td>
              <td>
                <small>{row.sessionId}</small>
              </td>
            </tr>
          ))}
          {!list.data?.items.length && (
            <tr>
              <td colSpan={7}>暂无记录</td>
            </tr>
          )}
        </tbody>
      </table>
      {total > PAGE && (
        <div className={styles.row}>
          <button
            className="btn alt"
            disabled={offset === 0}
            onClick={() => setOffset(Math.max(0, offset - PAGE))}
          >
            上一页
          </button>
          <span className={styles.note}>
            {offset + 1}–{Math.min(offset + PAGE, total)} / 共 {total}
          </span>
          <button
            className="btn alt"
            disabled={offset + PAGE >= total}
            onClick={() => setOffset(offset + PAGE)}
          >
            下一页
          </button>
        </div>
      )}
    </Sect>
  );
}

type TdClaimBatch = {
  claimed: number;
  failed: number;
  skipped: number;
  noCode: number;
  finishedAt: string;
};

const CODE_STATUS: Record<string, string> = {
  unused: "未发放",
  claimed: "已领取",
  redeemed: "已到账",
  invalid: "码无效",
  pending: "待确认",
};

/** 兑换码池：观猹给码 → 入库 → 参赛者在个人中心自助领 → 我们服务端代兑。 */
function TokendanceCodes() {
  const [status, setStatus] = useState("");
  const list = useLoad<TdCodesData>(
    `/admin/tokendance/codes${status ? `?status=${status}` : ""}`,
    [status],
  );
  const [text, setText] = useState("");
  const [batch, setBatch] = useState("");
  const [face, setFace] = useState<number | "">("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  async function importCodes() {
    setBusy(true);
    setNote("");
    try {
      const result = await call<TdImport>("/admin/tokendance/codes/import", {
        method: "POST",
        body: JSON.stringify({
          text,
          batch: batch || "default",
          faceValue: face === "" ? null : face,
        }),
      });
      setNote(
        `导入完成：新增 ${result.added}，重复 ${result.duplicate}，共收到 ${result.received} 行`,
      );
      setText("");
      list.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "导入失败");
    } finally {
      setBusy(false);
    }
  }

  const batches = useLoad<TdBatchData>("/admin/tokendance/batches", []);

  async function toggleBatch(name: string, closed: boolean) {
    setNote("");
    try {
      await call(`/admin/tokendance/batches/${encodeURIComponent(name)}`, {
        method: "PATCH",
        body: JSON.stringify({ status: closed ? "closed" : "open" }),
      });
      setNote(
        closed
          ? `已停发批次 ${name}：池里剩下的码不再发给用户`
          : `已恢复批次 ${name}，余量可以继续领`,
      );
      batches.reload();
      list.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "操作失败");
    }
  }

  async function resolveCode(code: string, faceValue: number, outcome: "redeemed" | "void") {
    setNote("");
    let credits: number | undefined;
    if (outcome === "redeemed") {
      const input = window.prompt("确认已到账，实际到账多少元？", String(faceValue));
      if (input == null) return;
      credits = Number(input);
      if (!Number.isFinite(credits) || credits <= 0) {
        setNote("金额要填一个大于 0 的数字");
        return;
      }
    }
    try {
      await call(`/admin/tokendance/codes/${encodeURIComponent(code)}/resolve`, {
        method: "POST",
        body: JSON.stringify({ outcome, credits }),
      });
      setNote(outcome === "redeemed" ? "已标记为到账" : "已释放，用户可以重新领一枚");
      list.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "处理失败");
    }
  }

  async function claimBatch() {
    setBusy(true);
    setNote("");
    try {
      const result = await call<TdClaimBatch>("/admin/tokendance/claim/batch", {
        method: "POST",
        body: JSON.stringify({}),
      });
      setNote(
        `代兑完成：成功 ${result.claimed}，失败 ${result.failed}，跳过 ${result.skipped}，无码 ${result.noCode}`,
      );
      list.reload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "批量代兑失败");
    } finally {
      setBusy(false);
    }
  }

  async function exportCsv() {
    setNote("");
    try {
      await download("/admin/tokendance/codes.csv", "观猹兑换码.csv");
      setNote("已下载 CSV");
    } catch (e) {
      setNote(e instanceof Error ? e.message : "导出失败");
    }
  }

  const stats = list.data?.stats;
  return (
    <Sect>
      <p className={styles.hint}>
        参赛者在「我的」页自助领取 ¥58，我们服务端代兑；运营也可以在这里批量代兑。
        重复导入同一枚码不会覆盖已用状态，所以可以放心把整批再导一遍。面额必须按观猹发码时的真实面额填，
        不要沿用默认值。
      </p>
      {stats && (
        <p className={styles.hint}>
          未发放 {stats.unused ?? 0}　已领取未到账 {stats.claimed ?? 0}　已到账{" "}
          {stats.redeemed ?? 0}　码无效 {stats.invalid ?? 0}　待确认 {stats.pending ?? 0}
        </p>
      )}

      {!!batches.data?.items.length && (
        <div>
          <p className={styles.hint}>
            批次停发后，池里这一批剩下的码不再发给用户；已经领走的照旧，不影响已到账的人。
          </p>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>批次</th>
                <th>面额</th>
                <th>总量</th>
                <th>余量</th>
                <th>状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {batches.data.items.map((row) => (
                <tr key={row.batch}>
                  <td>{row.batch}</td>
                  <td>
                    {row.faceValueMin === row.faceValueMax
                      ? `¥${row.faceValueMin}`
                      : `¥${row.faceValueMin}–${row.faceValueMax}`}
                  </td>
                  <td>{row.total}</td>
                  <td>{row.unused}</td>
                  <td>{row.closed ? "已停发" : "发放中"}</td>
                  <td>
                    <button
                      className="btn alt"
                      onClick={() => void toggleBatch(row.batch, !row.closed)}
                    >
                      {row.closed ? "恢复" : "停发"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {batches.error && <p className={styles.note}>{batches.error}</p>}

      <div className={styles.row}>
        <input
          type="text"
          placeholder="批次名（如 linkgen-50-1221-a）"
          value={batch}
          onChange={(e) => setBatch(e.target.value)}
        />
        <input
          type="number"
          min={1}
          value={face}
          placeholder="50"
          onChange={(e) => setFace(e.target.value === "" ? "" : Number(e.target.value))}
          style={{ width: 100 }}
          aria-label="面额（元，必填）"
        />
        <span className={styles.note}>元 / 枚</span>
      </div>
      <textarea
        placeholder={"一行一枚，可带面额与批次：\nCODE1\nCODE2,58,batch-a"}
        value={text}
        onChange={(e) => setText(e.target.value)}
        rows={5}
        style={{ width: "100%" }}
      />
      <div className={styles.row}>
        <button className="btn" disabled={busy || !text.trim()} onClick={() => void importCodes()}>
          {busy ? "导入中…" : "导入码池"}
        </button>
        <button className="btn alt" onClick={() => void exportCsv()}>
          导出 CSV
        </button>
        <button className="btn" onClick={() => void claimBatch()} disabled={busy}>
          {busy ? "代兑中…" : "批量代兑 ¥58"}
        </button>
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">全部状态</option>
          {Object.entries(CODE_STATUS).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </div>
      {note && <p className={styles.note}>{note}</p>}
      {list.error && <p className={styles.note}>{list.error}</p>}
      {!list.data && <p className={styles.hint}>加载中…</p>}
      {list.data && !list.data.items.length && <p className={styles.hint}>码池还是空的。</p>}
      {!!list.data?.items.length && (
        <table className={styles.table}>
          <thead>
            <tr>
              <th>兑换码</th>
              <th>面额</th>
              <th>批次</th>
              <th>状态</th>
              <th>领取账号</th>
              <th>到账</th>
              <th>入库</th>
              <th>领取时间</th>
              <th>到账时间</th>
              <th>对账</th>
            </tr>
          </thead>
          <tbody>
            {list.data.items.map((row) => (
              <tr key={row.code}>
                <td>{row.code}</td>
                <td>¥{row.faceValue}</td>
                <td>{row.batch}</td>
                <td>{CODE_STATUS[row.status] ?? row.status}</td>
                <td>{row.accountId ?? "—"}</td>
                <td>{row.credits == null ? "—" : `¥${row.credits.toFixed(2)}`}</td>
                <td>{row.createdAt}</td>
                <td>{row.claimedAt ?? "—"}</td>
                <td>{row.redeemedAt ?? "—"}</td>
                <td>
                  {row.status === "pending" ? (
                    <>
                      <button
                        className="btn alt"
                        onClick={() => void resolveCode(row.code, row.faceValue, "redeemed")}
                      >
                        已到账
                      </button>{" "}
                      <button
                        className="btn alt"
                        onClick={() => void resolveCode(row.code, row.faceValue, "void")}
                      >
                        没到账
                      </button>
                    </>
                  ) : (
                    "—"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Sect>
  );
}

type LimitsData = {
  limits: Record<string, number>;
  windows: Record<string, number>;
  overridden: boolean;
  defaults: Record<string, number>;
};

// 额度键 → 人话。键名和后端 domain/limits.py 的 FIELDS 一一对应
const LIMIT_LABELS: [string, string][] = [
  ["read", "浏览接口"],
  ["auth", "登录 / 注册"],
  ["invest", "投票下单"],
  ["reallocate", "改投 / 调仓"],
  ["review", "写评语"],
  ["work", "新建 / 改作品"],
  ["upload", "上传素材"],
  ["share", "分享领钞"],
  ["admin", "后台请求"],
  ["ipTotal", "同 IP 总请求（跨账号总闸）"],
  ["signupEmailIp", "开号 · 邮箱 · 同 IP"],
  ["signupEmailNet", "开号 · 邮箱 · 同网段"],
  ["signupEmailDevice", "开号 · 邮箱 · 同设备"],
  ["signupGuestIp", "开号 · 游客 · 同 IP"],
  ["signupGuestNet", "开号 · 游客 · 同网段"],
  ["signupGuestDevice", "开号 · 游客 · 同设备"],
  ["signupAlertPerHour", "全站每小时新号告警线"],
  ["loginEmail", "登录 · 同一邮箱（15 分钟）"],
  ["resetEmail", "找回密码 · 同一邮箱（1 小时）"],
  ["resetIp", "找回密码 · 同 IP（1 小时）"],
];

/**
 * 规则与限流：两件「活动期间一定会变」的事放一页。
 *
 * 规则文案只开放结构化纯文本（时间线 / 两组键值 / 两组句子），不接受 HTML——
 * 一旦允许富文本，规则页就变成一个公开的注入点。
 * 限流只调次数不调窗口：窗口变了，事后拿审计复盘就对不上口径。
 */
function CopyAndLimits() {
  const copy = useLoad<RulesCopyData>("/admin/rules-copy");
  const limits = useLoad<LimitsData>("/admin/limits");
  const [form, setForm] = useState<RulesCopyData | null>(null);
  const [numbers, setNumbers] = useState<Record<string, string> | null>(null);
  const [note, setNote] = useState("");

  useEffect(() => {
    if (copy.data && !form) setForm(JSON.parse(JSON.stringify(copy.data)));
  }, [copy.data, form]);

  useEffect(() => {
    if (limits.data && !numbers)
      setNumbers(
        Object.fromEntries(
          Object.entries(limits.data.limits).map(([key, value]) => [key, String(value)]),
        ),
      );
  }, [limits.data, numbers]);

  function edit(patch: Partial<RulesCopyData>) {
    setForm((prev) => (prev ? { ...prev, ...patch } : prev));
  }

  async function saveCopy(reset = false) {
    if (!form) return;
    try {
      await call("/admin/rules-copy", {
        method: "PATCH",
        body: JSON.stringify(
          reset
            ? { reset: true }
            : {
                lead: form.lead,
                note: form.note,
                timeline: form.timeline,
                voting: form.voting,
                fairPlay: form.fairPlay,
                tokendance: form.tokendance,
                settlement: form.settlement,
                privacy: form.privacy,
              },
        ),
      });
      setForm(null);
      copy.reload();
      setNote(reset ? "已回滚到默认文案" : "已保存，规则页 10 秒内生效");
    } catch (e) {
      setNote(e instanceof Error ? e.message : "保存失败");
    }
  }

  async function saveLimits(reset = false) {
    if (!numbers) return;
    try {
      await call("/admin/limits", {
        method: "PATCH",
        body: JSON.stringify(
          reset
            ? { reset: true }
            : {
                limits: Object.fromEntries(
                  Object.entries(numbers).map(([key, value]) => [key, Number(value)]),
                ),
              },
        ),
      });
      setNumbers(null);
      limits.reload();
      setNote(reset ? "限流额度已回滚默认" : "已保存，10 秒内按新额度计数");
    } catch (e) {
      setNote(e instanceof Error ? e.message : "保存失败");
    }
  }

  if (copy.error || limits.error) {
    const error = copy.error || limits.error;
    return (
      <Sect
        error={error}
        onRetry={() => {
          copy.reload();
          limits.reload();
        }}
      />
    );
  }
  if (!form || !numbers) return <Sect>读取中…</Sect>;

  return (
    <>
      <Sect>
        <h2>规则页文案</h2>
        <p className={styles.hint}>
          改完点保存，规则页 10 秒内生效。只收纯文本，不认 HTML；上线后改这几块不用发版。
          {copy.data?.overridden && <b> 当前是改过的版本。</b>}
        </p>
        {note && <p className={styles.note}>{note}</p>}

        <div className={styles.block}>
          <h3>总纲与防刷说明</h3>
          <textarea
            rows={2}
            value={form.lead}
            onChange={(e) => edit({ lead: e.target.value })}
          />
          <textarea
            rows={2}
            value={form.note}
            onChange={(e) => edit({ note: e.target.value })}
          />
        </div>

        <div className={styles.block}>
          <h3>时间线</h3>
          {form.timeline.map((row, index) => (
            <div className={styles.row} key={index}>
              <input
                value={row.when}
                placeholder="时间"
                onChange={(e) =>
                  edit({
                    timeline: form.timeline.map((item, i) =>
                      i === index ? { ...item, when: e.target.value } : item,
                    ),
                  })
                }
              />
              <input
                value={row.title}
                placeholder="阶段"
                onChange={(e) =>
                  edit({
                    timeline: form.timeline.map((item, i) =>
                      i === index ? { ...item, title: e.target.value } : item,
                    ),
                  })
                }
              />
              <input
                value={row.detail}
                placeholder="说明"
                onChange={(e) =>
                  edit({
                    timeline: form.timeline.map((item, i) =>
                      i === index ? { ...item, detail: e.target.value } : item,
                    ),
                  })
                }
              />
              <button
                className="btn alt"
                onClick={() =>
                  edit({ timeline: form.timeline.filter((_, i) => i !== index) })
                }
              >
                删
              </button>
            </div>
          ))}
          <button
            className="btn alt"
            onClick={() =>
              edit({
                timeline: [...form.timeline, { when: "", title: "", detail: "" }],
              })
            }
          >
            加一条
          </button>
        </div>

        {(
          [
            ["投票规则", "voting"],
            ["防刷与判罚标准", "fairPlay"],
            ["观猹专项奖", "tokendance"],
          ] as const
        ).map(([label, key]) => (
          <div className={styles.block} key={key}>
            <h3>{label}</h3>
            {form[key].map((row, index) => (
              <div className={styles.row} key={index}>
                <input
                  value={row.key}
                  placeholder="条目名"
                  onChange={(e) =>
                    edit({
                      [key]: form[key].map((item, i) =>
                        i === index ? { ...item, key: e.target.value } : item,
                      ),
                    } as Partial<RulesCopyData>)
                  }
                />
                <input
                  value={row.value}
                  placeholder="说明"
                  onChange={(e) =>
                    edit({
                      [key]: form[key].map((item, i) =>
                        i === index ? { ...item, value: e.target.value } : item,
                      ),
                    } as Partial<RulesCopyData>)
                  }
                />
                <button
                  className="btn alt"
                  onClick={() =>
                    edit({
                      [key]: form[key].filter((_, i) => i !== index),
                    } as Partial<RulesCopyData>)
                  }
                >
                  删
                </button>
              </div>
            ))}
            <button
              className="btn alt"
              onClick={() =>
                edit({
                  [key]: [...form[key], { key: "", value: "" }],
                } as Partial<RulesCopyData>)
              }
            >
              加一条
            </button>
          </div>
        ))}

        <div className={styles.block}>
          <h3>榜单与结算（一行一条）</h3>
          <textarea
            rows={5}
            value={form.settlement.join("\n")}
            onChange={(e) => edit({ settlement: e.target.value.split("\n") })}
          />
          <h3>隐私与数据（一行一条）</h3>
          <textarea
            rows={4}
            value={form.privacy.join("\n")}
            onChange={(e) => edit({ privacy: e.target.value.split("\n") })}
          />
        </div>

        <div className={styles.row}>
          <button className="btn" onClick={() => void saveCopy()}>
            保存文案
          </button>
          <button className="btn alt" onClick={() => void saveCopy(true)}>
            回滚默认
          </button>
        </div>
      </Sect>

      <Sect>
        <h2>接口限流额度</h2>
        <p className={styles.hint}>
          窗口固定在代码里（右列显示，别处改不了），这里只调次数。保存后 10 秒内生效，
          不用重启；改坏了点「回滚默认」。
          {limits.data?.overridden && <b> 当前是改过的版本。</b>}
        </p>
        <table className={styles.table}>
          <thead>
            <tr>
              <th>动作</th>
              <th>窗口</th>
              <th>次数上限</th>
              <th>默认</th>
            </tr>
          </thead>
          <tbody>
            {LIMIT_LABELS.filter(([key]) => key in numbers).map(([key, label]) => (
              <tr key={key}>
                <td>{label}</td>
                <td>{limits.data?.windows[key] ?? "—"} 秒</td>
                <td>
                  <input
                    inputMode="numeric"
                    value={numbers[key] ?? ""}
                    onChange={(e) =>
                      setNumbers({ ...numbers, [key]: e.target.value.replace(/[^0-9]/g, "") })
                    }
                  />
                </td>
                <td>{limits.data?.defaults[key] ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className={styles.row}>
          <button className="btn" onClick={() => void saveLimits()}>
            保存额度
          </button>
          <button className="btn alt" onClick={() => void saveLimits(true)}>
            回滚默认
          </button>
        </div>
      </Sect>
    </>
  );
}

/** 邮件通道：Resend 有没有配好、发件人是谁、能不能发一封测试信。 */
function MailChannel() {
  const [state, setState] = useState<{
    enabled: boolean;
    mocked: boolean;
    sender: string;
    reason: string;
  } | null>(null);
  const [error, setError] = useState("");
  const [to, setTo] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    setError("");
    call<{ enabled: boolean; mocked: boolean; sender: string; reason: string }>(
      "/admin/mail/status",
    )
      .then(setState)
      .catch((e) => setError(e instanceof Error ? e.message : "读取失败"));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function sendTest() {
    if (busy || !to.trim()) return;
    setBusy(true);
    setError("");
    setNote("");
    try {
      const result = await call<{ messageId: string | null; message: string }>("/admin/mail/test", {
        method: "POST",
        body: JSON.stringify({ to: to.trim() }),
      });
      setNote(`${result.message}${result.messageId ? `（id ${result.messageId}）` : ""}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "发送失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Sect error={error} onRetry={load}>
      <h2>邮件通道（Resend）</h2>
      <p className={styles.hint}>
        找回密码的验证码走这条通道。Key 在服务器 .env 的 <code>VIBE_RESEND_API_KEY</code>
        ，换 Key 要重启 api 容器；这里只负责看状态和自己发一封测试信。
      </p>
      <table className={styles.table}>
        <tbody>
          <tr>
            <th>状态</th>
            <td>{state === null ? "读取中…" : state.enabled ? "已就绪" : `未配置（${state.reason}）`}</td>
          </tr>
          <tr>
            <th>发件人</th>
            <td>{state?.sender || "—"}</td>
          </tr>
          <tr>
            <th>模式</th>
            <td>{state?.mocked ? "mock（只打日志，不发真信）" : "真实发信"}</td>
          </tr>
        </tbody>
      </table>
      <div className={styles.row}>
        <input
          type="email"
          placeholder="收测试信的邮箱"
          value={to}
          onChange={(e) => setTo(e.target.value)}
        />
        <button className="btn" disabled={busy || !state?.enabled} onClick={() => void sendTest()}>
          {busy ? "发送中…" : "发送测试"}
        </button>
      </div>
      {note && <p className={styles.hint}>{note}</p>}
    </Sect>
  );
}

function Sect({
  children,
  error,
  onRetry,
}: {
  children?: React.ReactNode;
  error?: string;
  onRetry?: () => void;
}) {
  if (error)
    return (
      <section className={`panel ${styles.sect}`}>
        <p className={styles.error}>
          {error}
          {onRetry && <button onClick={onRetry}>重试</button>}
        </p>
      </section>
    );
  return <section className={`panel ${styles.sect}`}>{children}</section>;
}
