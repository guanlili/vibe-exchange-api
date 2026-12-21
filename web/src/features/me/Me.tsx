import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import QRCode from "qrcode";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, authSession, type MyWork } from "../../api/client";
import { readCredentials, saveCredentials, type Credentials } from "../../api/account";
import { AccountForm } from "../../components/AccountForm";
import { Amount } from "../../components/Amount";
import { Status } from "../../components/Status";
import { Icon } from "../../components/Icon";
import { useAuth, signIn } from "../../components/auth";
import { useNavigation } from "../../components/navigation";
import styles from "./Me.module.css";

/** 观猹授权 state 的本地暂存键：移动端只能同标签跳转，回来要靠它接上。 */
const TD_STATE_KEY = "vibe:tokendance:state";

/** 移动端只能用支付宝深链，PC 才能扫聚合码 —— 官方文档对两端的要求不一样。 */
const IS_MOBILE = /Mobi|Android|iPhone|iPad|iPod/i.test(
  typeof navigator === "undefined" ? "" : navigator.userAgent,
);

const PAY_STATUS: Record<string, string> = {
  pending: "待支付",
  paid: "已到账",
  failed: "失败",
  closed: "已关闭",
  refunded: "已退款",
};

const QUOTA_PERIOD: Record<string, string> = { month: "月", day: "日", week: "周" };

/** 我的：票、投出去的钱、分享领票、邀请码。活动里用户真正会回来刷的就是这一页。 */
export function MePage() {
  const { signedIn, nickname, userId } = useAuth();
  const cache = useQueryClient();
  const { open } = useNavigation();
  const [entering, setEntering] = useState(false);
  const [enterError, setEnterError] = useState("");
  const [copied, setCopied] = useState("");
  const [shareResult, setShareResult] = useState("");
  const [creds, setCreds] = useState<Credentials | null>(null);
  const [emailForm, setEmailForm] = useState({ email: "", password: "" });
  const [emailBusy, setEmailBusy] = useState(false);
  const [emailNote, setEmailNote] = useState("");

  const wallet = useQuery({
    queryKey: ["wallet"],
    queryFn: api.wallet,
    enabled: signedIn,
    retry: false,
  });
  const report = useQuery({
    queryKey: ["investorReport"],
    queryFn: api.investorReport,
    enabled: signedIn,
    retry: false,
  });
  const market = useQuery({
    queryKey: ["market"],
    queryFn: api.market,
    enabled: signedIn,
    retry: false,
  });
  const works = useQuery({
    queryKey: ["works", "me"],
    queryFn: () => api.list({}, undefined),
  });
  const ledger = useQuery({
    queryKey: ["walletLedger"],
    queryFn: api.walletLedger,
    enabled: signedIn,
    retry: false,
  });
  const mine = useQuery({
    queryKey: ["myWorks"],
    queryFn: api.myWorks,
    enabled: signedIn,
    retry: false,
  });

  // 观猹（TokenDance）账户：绑自己的 Key，看自己的 token，领 ¥58
  const tdStatus = useQuery({
    queryKey: ["tokendance", userId],
    queryFn: api.tokendanceStatus,
    enabled: signedIn && !!userId,
    retry: false,
  });
  // 充值留痕：钱付给观猹，但「我发起过一笔、付没付成」必须我自己能查回来
  const payLog = useQuery({
    queryKey: ["tokendance", "payments", userId],
    queryFn: () => api.tokendancePayments(),
    enabled: signedIn && !!userId,
    retry: false,
  });
  const [tdCode, setTdCode] = useState("");
  const [tdState, setTdState] = useState("");
  const [tdNote, setTdNote] = useState("");
  const [tdClaim, setTdClaim] = useState("");
  // 移动端浏览器会把「异步回调里 window.open」当弹窗直接拦掉，一条也不开。
  // 所以统一在本标签跳转：state 先落 sessionStorage，跳回来重载还能接上。
  const authorize = useMutation({
    mutationFn: () => api.tokendanceAuthorize("auto"),
    onSuccess: (data) => {
      if (data.alreadyBound) {
        setTdNote("已经绑定过观猹 Key，本期不换 Key，直接刷新当前状态。");
        void cache.invalidateQueries({ queryKey: ["tokendance"] });
        return;
      }
      setTdState(data.state);
      try {
        sessionStorage.setItem(TD_STATE_KEY, data.state);
      } catch {
        // 隐私模式下 sessionStorage 可能不可写，退回内存态（同页不重载也能用）
      }
      window.location.assign(data.authUrl);
      setTdNote(
        "已跳转观猹授权页。授权成功后，把观猹给的一次性授权码整段粘贴到下面，点绑定即可（我们会自动用它换 Key，不用你复制 Key）。",
      );
    },
    onError: (e: Error) => setTdNote(e.message),
  });

  useEffect(() => {
    let saved: string | null = null;
    try {
      saved = sessionStorage.getItem(TD_STATE_KEY);
    } catch {
      saved = null;
    }
    if (!saved) return;
    setTdState(saved);
    setTdNote("授权页已经打开过。把观猹给的一次性授权码整段粘贴到下面，点绑定即可（我们自动换成 Key，不用你复制 Key）。");
  }, []);
  const bind = useMutation({
    mutationFn: (body?: { code: string; state?: string }) =>
      api.tokendanceBind(body ?? { code: tdCode.trim(), state: tdState || undefined }),
    onSuccess: () => {
      setTdCode("");
      setTdState("");
      try {
        sessionStorage.removeItem(TD_STATE_KEY);
      } catch {
        // 忽略：清不掉也只是多留一个已作废的 state
      }
      setTdNote("绑定成功，¥58 会在后台自动领取；这把 Key 只属于你，复制后填到外站作品里。");
      void cache.invalidateQueries({ queryKey: ["tokendance"] });
    },
    onError: (e: Error) => setTdNote(e.message),
  });
  const [payAmount, setPayAmount] = useState(10);
  const [pay, setPay] = useState<Awaited<ReturnType<typeof api.tokendancePay>> | null>(null);
  const [payQr, setPayQr] = useState("");
  const [payNote, setPayNote] = useState("");
  const createPay = useMutation({
    mutationFn: () => api.tokendancePay(payAmount),
    onSuccess: async (data) => {
      setPay(data);
      setPayNote("支付完成后这里会自动更新，不用刷新页面。");
      if (data.paymentUrl && !IS_MOBILE) {
        try {
          setPayQr(await QRCode.toDataURL(data.paymentUrl, { margin: 1, width: 200 }));
        } catch {
          setPayQr("");
        }
      }
    },
    onError: (e: Error) => setPayNote(e.message),
  });

  // 只有 paid 才算成功：跳出支付宝、用户返回页面都不代表付过了
  useEffect(() => {
    if (!pay || pay.status !== "pending") return;
    const timer = window.setInterval(() => {
      void api
        .tokendancePayStatus(pay.id)
        .then((next) => {
          setPay(next);
          if (next.status === "paid") {
            setPayNote("已到账，余额已更新。");
            void cache.invalidateQueries({ queryKey: ["tokendance"] });
          } else if (next.status === "failed" || next.status === "closed" || next.status === "refunded") {
            setPayNote("这次支付没有完成，可以重新发起一次。");
          }
        })
        .catch(() => {
          // 轮询失败不打扰用户，下一轮继续
        });
    }, 3000);
    return () => window.clearInterval(timer);
  }, [pay?.id, pay?.status, cache]);

  const unbind = useMutation({
    mutationFn: api.tokendanceUnbind,
    onSuccess: () => {
      setTdNote("已解绑。建议同时去观猹控制台把这把 Key 删掉，官方没有代删接口。");
      void cache.invalidateQueries({ queryKey: ["tokendance"] });
    },
    onError: (e: Error) => setTdNote(e.message),
  });
  const redeem = useMutation({
    mutationFn: api.tokendanceClaim,
    onSuccess: (data) => {
      setTdClaim(`${data.message} 当前余额 ¥${data.balance.toFixed(2)}`);
      void cache.invalidateQueries({ queryKey: ["tokendance"] });
    },
    onError: (e: Error) => setTdClaim(e.message),
  });

  // 登录账号的凭据状态：决定显示「设置密码」还是「修改密码」
  useEffect(() => {
    if (!signedIn) {
      setCreds(null);
      return;
    }
    let alive = true;
    const token = localStorage.getItem("vibe-token") ?? "";
    readCredentials(token)
      .then((data) => {
        if (alive) setCreds(data);
      })
      .catch(() => {
        if (alive) setCreds(null);
      });
    return () => {
      alive = false;
    };
  }, [signedIn]);

  // 开盘前和锁仓后后端都不发钞，这里直接把入口说明白，别让人点出一个 409
  const phase = market.data?.phase;
  const shareOpen = !phase || phase === "voting";
  const intent = useMutation({ mutationFn: () => api.shareIntent() });
  const claim = useMutation({
    mutationFn: (shareId: string) => api.shareClaim(shareId),
    onSuccess: (data) => {
      setShareResult(
        data.granted
          ? `已入账 ${data.granted} 张（今日第 ${data.todayGranted}/${data.dailyLimit} 次）`
          : `今日 ${data.dailyLimit} 次已领完，明天再来`,
      );
      for (const key of [["wallet"], ["investorReport"]])
        void cache.invalidateQueries({ queryKey: key });
    },
    onError: (e: Error) => setShareResult(e.message),
  });

  async function enter() {
    if (entering) return;
    setEntering(true);
    setEnterError("");
    try {
      const s = await authSession();
      signIn(s.token, s.nickname, s.userId);
      for (const key of [["wallet"], ["investorReport"]])
        void cache.invalidateQueries({ queryKey: key });
    } catch (e) {
      setEnterError(e instanceof Error ? e.message : "进入失败，请稍后重试");
    } finally {
      setEntering(false);
    }
  }

  /** 已登录账号补邮箱密码：游客号也能升格成正式账号，uid 和余额都不变。 */
  async function saveEmailPassword(event: React.FormEvent) {
    event.preventDefault();
    if (emailBusy) return;
    setEmailBusy(true);
    setEmailNote("");
    try {
      const token = localStorage.getItem("vibe-token") ?? "";
      const saved = await saveCredentials(token, emailForm.email.trim(), emailForm.password);
      setCreds(saved);
      setEmailForm({ email: "", password: "" });
      setEmailNote("已保存，可以用这个邮箱登录了");
    } catch (e) {
      setEmailNote(e instanceof Error ? e.message : "保存失败，请稍后重试");
    } finally {
      setEmailBusy(false);
    }
  }

  async function copy(text: string, tag: string) {
    try {
      if (!navigator.clipboard?.writeText) throw new Error("clipboard unavailable");
      await navigator.clipboard.writeText(text);
      setCopied(tag === "tdkey" ? "已复制" : "已复制");
      setTimeout(() => setCopied(""), 2000);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      let ok = false;
      try {
        ok = document.execCommand("copy");
      } catch {
        ok = false;
      }
      document.body.removeChild(ta);
      setCopied(ok ? "已复制" : "复制失败，请手动选中");
      setTimeout(() => setCopied(""), 2000);
    }
  }

  if (!signedIn)
    return (
      <div className={styles.me}>
        <div className={styles.banner}>
          <div>
            <small>VIBE　/　MY PAGE</small>
            <h1>我的投资</h1>
            <p>领 3 张百元大钞，投给你看好的作品</p>
          </div>
        </div>
        <section className="panel" aria-label="登录">
          <h2>先进入活动</h2>
          <p className={styles.hint}>
            每个账号开局 3 张 × 100 票，同一件作品只能投一次，12 月 28 日锁仓。
          </p>
          <AccountForm title="登录" hint="用邮箱和密码登录；没账号就点「注册」，同一个邮箱只能注册一次。" />
          <div className={styles.actions}>
            <button className="btn alt" disabled={entering} onClick={enter}>
              {entering ? "进入中…" : "不注册，先用游客身份逛逛"}
            </button>
          </div>
          {enterError && <p className={styles.error}>{enterError}</p>}
          <p className={styles.hint}>
            游客身份也能投票，但换设备就找不回来了。想长期保存持仓，进「我的」补一个邮箱密码即可。
          </p>
        </section>
      </div>
    );

  const holdings = wallet.data?.holdings ?? [];
  const titles = new Map(
    (works.data?.items ?? []).map((work) => [work.workId, work]),
  );

  return (
    <div className={styles.me}>
      <div className={styles.banner}>
        <div>
          <small>VIBE　/　MY PAGE</small>
          <h1>{nickname} 的投资</h1>
          <p>票只在本活动有效，12 月 31 日按榜单结算</p>
        </div>
        <Link viewTransition className="btn" to="/hall">
          去挂牌大厅 <Icon name="go" />
        </Link>
      </div>

      {!wallet.data ? (
        <Status query={wallet} />
      ) : (
        <>
          <section className={`panel ${styles.stats}`} aria-label="账户概况">
            <div>
              <label>可用票</label>
              <strong>
                <Amount value={wallet.data.balance} initial="balance" />
              </strong>
              <small>{wallet.data.balance / 100} 张</small>
            </div>
            <div>
              <label>已投作品</label>
              <strong>
                <Amount value={wallet.data.investedWorks} initial="invested" />
              </strong>
              <small>件</small>
            </div>
            <div>
              <label>剩余改投</label>
              <strong>
                {wallet.data.reallocationLimit - wallet.data.reallocationsUsed}
              </strong>
              <small>次 / 上限 {wallet.data.reallocationLimit}</small>
            </div>
          </section>

          <section className="panel" aria-label="账号设置">
            <div className={styles.heading}>
              <h2>账号</h2>
              <small>{creds?.hasPassword ? "已设置邮箱密码" : "还没设置邮箱密码"}</small>
            </div>
            {creds?.hasPassword ? (
              <p className={styles.hint}>
                登录邮箱：<b>{creds.email}</b>　换设备时用它登录，票和持仓都跟着账号走。
              </p>
            ) : (
              <p className={styles.hint}>
                你现在是游客身份。补一个邮箱和密码，就把这个号变成正式账号，余额和持仓都不变。
              </p>
            )}
            <form onSubmit={saveEmailPassword} className={styles.accountForm}>
              <input
                type="email"
                required
                placeholder="邮箱"
                value={emailForm.email}
                onChange={(e) => setEmailForm({ ...emailForm, email: e.target.value })}
              />
              <input
                type="password"
                required
                minLength={8}
                placeholder={creds?.hasPassword ? "新密码（至少 8 位，含字母和数字）" : "密码（至少 8 位，含字母和数字）"}
                value={emailForm.password}
                onChange={(e) => setEmailForm({ ...emailForm, password: e.target.value })}
              />
              <button className="btn alt" type="submit" disabled={emailBusy}>
                {emailBusy ? "保存中…" : creds?.hasPassword ? "修改邮箱密码" : "设置邮箱密码"}
              </button>
            </form>
            {emailNote && <p className={styles.hint}>{emailNote}</p>}
          </section>

          <section className="panel" aria-label="观猹账户">
            <div className={styles.heading}>
              <h2>观猹账户</h2>
              <small>绑定你自己的观猹 Key，token 用量和 ¥58 都算在你名下</small>
            </div>
            {tdStatus.isLoading ? (
              <p className={styles.hint}>读取中…</p>
            ) : !tdStatus.data?.enabled ? (
              <p className={styles.hint}>观猹通道暂未开启，稍后再来。</p>
            ) : !tdStatus.data.key.bound || tdStatus.data.key.status === "invalid" ? (
              <>
                {tdStatus.data.key.status === "invalid" && (
                  <p className={styles.warn}>
                    这把 Key 已经失效（可能在观猹控制台被删除或停用了），所以余额和消耗都查不到，
                    ¥58 也兑不进去。请重新授权一把新的 Key。
                  </p>
                )}
                <p className={styles.hint}>
                  观猹没有统一登录，所以这里是「授权一把 Key」：去观猹授权一次，把观猹给的「一次性授权码」粘回来，
                  我们自动换成只属于你的 Key，之后就能查到你自己的余额与消耗，也能把奖品（¥58）兑进你账户。
                  绑定成功后会自动领 ¥58；Key 会明文展示在这一页，方便你复制到外站作品里直连观猹网关。
                </p>
                <div className={styles.actions}>
                  <button
                    className="btn"
                    disabled={authorize.isPending}
                    onClick={() => authorize.mutate()}
                  >
                    {authorize.isPending ? "生成授权链接…" : "去观猹授权"}
                  </button>
                  {(import.meta.env.VITE_BROWSER_DEMO === "true" ||
                    import.meta.env.VITE_BROWSER_DEMO === "1") && (
                    <button
                      className="btn alt"
                      type="button"
                      disabled={bind.isPending}
                      onClick={() => bind.mutate({ code: "mock-td-key-demo" })}
                    >
                      {bind.isPending ? "模拟绑定中…" : "本地演示：一键模拟绑定"}
                    </button>
                  )}
                </div>
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (!tdCode.trim()) return;
                    bind.mutate();
                  }}
                  className={styles.accountForm}
                >
                  <input
                    type="text"
                    placeholder={tdState ? "粘贴观猹给的「一次性授权码」" : "先点上面的授权，再回来粘贴授权码"}
                    value={tdCode}
                    onChange={(e) => setTdCode(e.target.value)}
                    autoComplete="off"
                  />
                  <button className="btn alt" type="submit" disabled={bind.isPending || !tdCode.trim()}>
                    {bind.isPending ? "绑定中…" : "绑定"}
                  </button>
                </form>
                {tdNote && <p className={styles.hint}>{tdNote}</p>}
              </>
            ) : (
              <>
                <div className={styles.stats}>
                <div>
                  <label>Key（明文，仅你可见）</label>
                  <p className={styles.link}>
                    <code>{tdStatus.data.keyPlain || tdStatus.data.key.keyMasked}</code>
                    {tdStatus.data.keyPlain && (
                      <button onClick={() => void copy(tdStatus.data!.keyPlain, "tdkey")}>
                        {copied || "复制 Key"}
                      </button>
                    )}
                  </p>
                  <small className={styles.hint}>
                    把这把 Key 填到外站作品里，由作品直连观猹网关并带 X-App-URL。
                    {tdStatus.data.key.keyName && `（${tdStatus.data.key.keyName}）`}
                  </small>
                </div>
                <div>
                  <label>余额</label>
                  <strong>{tdStatus.data.key.balance == null ? "—" : `¥${tdStatus.data.key.balance.toFixed(2)}`}</strong>
                  <small>
                    累计充值 ¥{(tdStatus.data.key.credits ?? 0).toFixed(2)} · 已用 ¥
                    {(tdStatus.data.key.creditsUsed ?? 0).toFixed(2)}
                  </small>
                </div>
                <div>
                  <label>近 7 天</label>
                  <strong>{tdStatus.data.usage.calls} 次调用</strong>
                  <small>消耗 ¥{tdStatus.data.usage.cost.toFixed(2)}</small>
                </div>
                {tdStatus.data.usage.models.length > 0 && (
                  <p className={styles.hint}>
                    模型：
                    {tdStatus.data.usage.models
                      .slice(0, 5)
                      .map((m) => `${String(m.model)}×${String(m.calls)}`)
                      .join("　")}
                  </p>
                )}
                {tdStatus.data.usage.appUrls.length > 0 && (
                  <div>
                    <small className={styles.hint}>按 App URL 的 token 消耗（近 7 天）：</small>
                    <ul className={styles.hint}>
                      {tdStatus.data.usage.appUrls.map((a) => (
                        <li key={String(a.appUrl)}>
                          <code>{String(a.appUrl)}</code> · {String(a.calls)} 次 ·{" "}
                          {Number(a.tokens ?? 0).toLocaleString()} tokens
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {tdStatus.data.usage.lastCallAt && (
                  <p className={styles.hint}>最后调用：{tdStatus.data.usage.lastCallAt}</p>
                )}
                {(tdStatus.data.key.quotaLimit != null ||
                  tdStatus.data.key.effectiveRpm != null) && (
                  <p className={styles.hint}>
                    额度：
                    {tdStatus.data.key.quotaLimit == null
                      ? "不限量"
                      : `每${QUOTA_PERIOD[tdStatus.data.key.quotaPeriod ?? ""] ?? ""} ¥${tdStatus.data.key.quotaLimit.toFixed(0)}`}
                    {tdStatus.data.key.effectiveRpm
                      ? ` · 限速 ${tdStatus.data.key.effectiveRpm} 次/分钟`
                      : ""}
                  </p>
                )}
                </div>
                <div className={styles.actions}>
                  <button
                    className="btn alt"
                    disabled={redeem.isPending || !tdStatus.data.claim.eligible}
                    onClick={() => redeem.mutate()}
                  >
                    {redeem.isPending
                      ? "领取中…"
                      : tdStatus.data.claim.eligible
                        ? "领取观猹赛道 ¥58"
                        : tdStatus.data.claim.reason === "already_redeemed"
                          ? "已经领过了"
                          : tdStatus.data.claim.reason === "no_key"
                            ? "先绑定观猹 Key"
                            : "暂不可领"}
                  </button>
                  <button
                    className="btn alt"
                    disabled={unbind.isPending}
                    onClick={() => unbind.mutate()}
                  >
                    {unbind.isPending ? "解绑中…" : "解绑"}
                  </button>
                </div>
                {tdClaim && <p className={styles.hint}>{tdClaim}</p>}
                <div className={styles.payBox}>
                  <h3>续充观猹额度</h3>
                  <p className={styles.hint}>
                    ¥58 用完后可以在这里续。钱由你直接付给观猹，不经过我们；
                    付完这里的余额会自动刷新。
                  </p>
                  <div className={styles.actions}>
                    <input
                      type="number"
                      min={1}
                      max={10000}
                      value={payAmount}
                      onChange={(e) => setPayAmount(Number(e.target.value) || 1)}
                      style={{ width: 110 }}
                      aria-label="充值金额（元）"
                    />
                    <button
                      className="btn"
                      disabled={createPay.isPending}
                      onClick={() => createPay.mutate()}
                    >
                      {createPay.isPending ? "生成中…" : "生成收款码"}
                    </button>
                  </div>
                  {pay && !IS_MOBILE && payQr && (
                    <img className={styles.qr} src={payQr} alt="支付二维码" width={200} height={200} />
                  )}
                  {pay && IS_MOBILE && pay.alipayUrl && pay.status === "pending" && (
                    <div className={styles.actions}>
                      <a className="btn" href={pay.alipayUrl}>
                        打开支付宝付 ¥{pay.amount}
                      </a>
                    </div>
                  )}
                  {pay && (
                    <p className={styles.hint}>
                      {pay.status === "paid"
                        ? "已到账"
                        : `状态：${pay.status}。${
                            IS_MOBILE ? "付完回到这里会自动更新。" : "扫码付完这里会自动更新。"
                          }`}
                    </p>
                  )}
                  {payNote && <p className={styles.hint}>{payNote}</p>}
                  {!!payLog.data?.items.length && (
                    <div className={styles.payLog}>
                      <h4>我的充值记录</h4>
                      <ul>
                        {payLog.data.items.slice(0, 5).map((row) => (
                          <li key={row.sessionId}>
                            <span>
                              {new Date(row.createdAt).toLocaleString("zh-CN", {
                                hour12: false,
                                month: "2-digit",
                                day: "2-digit",
                                hour: "2-digit",
                                minute: "2-digit",
                              })}
                            </span>
                            <span>¥{row.amount}</span>
                            <em data-status={row.status}>
                              {PAY_STATUS[row.status] ?? row.status}
                            </em>
                          </li>
                        ))}
                      </ul>
                      <p className={styles.hint}>
                        钱是你直接付给观猹的，这里只是我们这边的发起记录；显示「已到账」才算真的付进去了。
                      </p>
                    </div>
                  )}
                </div>
              </>
            )}
          </section>

          <section className={`panel ${styles.share}`} aria-label="邀请领票">
            <div className={styles.heading}>
              <h2>邀请好友得票</h2>
              <small>每日最多 3 张，每张 100 票</small>
            </div>
            <p className={styles.hint}>
              把你的专属邀请链接发给朋友，朋友点开就算一次有效邀请，当天最多领 3 次。
            </p>
            {!shareOpen && (
              <p className={styles.hint}>
                {phase === "before_open"
                  ? "活动 12 月 21 日开盘后才能邀请领票。"
                  : "已封榜锁仓，不能再领票。"}
              </p>
            )}
            <div className={styles.actions}>
              <button
                className="btn"
                disabled={intent.isPending || !shareOpen}
                onClick={() =>
                  intent.mutate(undefined, {
                    onSuccess: (data) => {
                      setShareResult("");
                      void copy(data.link, "link");
                    },
                    onError: (e: Error) => setShareResult(e.message),
                  })
                }
              >
                {intent.isPending ? "生成中…" : "生成邀请链接"}
              </button>
              {intent.data && (
                <button
                  className="btn alt"
                  disabled={claim.isPending || !intent.data.remainingToday}
                  onClick={() => claim.mutate(intent.data!.shareId)}
                >
                  {claim.isPending ? "领取中…" : "我已完成邀请，领票"}
                </button>
              )}
            </div>
            {intent.data && (
              <p className={styles.link}>
                <code>{intent.data.link}</code>
                <button onClick={() => void copy(intent.data!.link, "link")}>
                  {copied === "link" ? "已复制" : "复制"}
                </button>
                <span>今日还可领 {intent.data.remainingToday} 次</span>
              </p>
            )}
            {shareResult && <p className={styles.error}>{shareResult}</p>}
            {report.data && (
              <p className={styles.link}>
                <span>邀请码 {report.data.inviteCode}</span>
                <button onClick={() => void copy(report.data!.inviteCode, "invite")}>
                  {copied === "invite" ? "已复制" : "复制邀请链接"}
                </button>
              </p>
            )}
          </section>

          <section className={`panel ${styles.holdings}`} aria-label="我的持仓">
            <div className={styles.heading}>
              <h2>我投过的作品</h2>
              <small>票数不公开，收盘后统一揭晓</small>
            </div>
            {!holdings.length ? (
              <p className={styles.hint}>
                还没投过作品，
                <Link to="/hall">去大厅挑一件</Link>。
              </p>
            ) : (
              <ul>
                {holdings.map((row) => {
                  const work = titles.get(row.workId);
                  return (
                    <li key={row.workId}>
                      <button onClick={() => open(row.workId)}>
                        <em>{work?.number ?? "—"}</em>
                        <b>{work?.title ?? row.workId}</b>
                      </button>
                      <span>{row.amount} 票</span>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
          <section className={`panel ${styles.works}`} aria-label="我的作品">
            <div className={styles.heading}>
              <h2>我的作品</h2>
              <small>最多 3 件，改稿后重新进审核</small>
            </div>
            {!mine.data?.length ? (
              <p className={styles.hint}>
                还没挂牌作品，<Link to="/hall">去挂牌大厅</Link>看看别人怎么写的。
              </p>
            ) : (
              <ul>
                {mine.data.map((work) => (
                  <MyWorkRow
                    key={work.workId}
                    work={work}
                    onSaved={() => void cache.invalidateQueries({ queryKey: ["myWorks"] })}
                  />
                ))}
              </ul>
            )}
          </section>

          <section className={`panel ${styles.ledger}`} aria-label="百元大钞流水">
            <div className={styles.heading}>
              <h2>百元大钞流水</h2>
              <small>
                {ledger.data?.items ? `共 ${ledger.data.items.length} 条` : "最近 60 条"}
              </small>
            </div>
            {!ledger.data ? (
              <Status query={ledger} />
            ) : (
              <>
                {ledger.data.expired && (
                  <p className={styles.hint}>
                    活动已收盘，未投出的 {ledger.data.expiredAmount} 元（
                    {ledger.data.expiredAmount / 100} 张）已作废。
                  </p>
                )}
                {!(ledger.data.items ?? []).length ? (
                  <p className={`${styles.hint} ${styles.empty}`}>还没有流水。</p>
                ) : (
                  <ul>
                    {(ledger.data.items ?? []).map((item) => (
                      <li key={item.ledgerId}>
                        <div>
                          {item.label}
                          {item.memo ? <small className={styles.hint}> · {item.memo}</small> : null}
                        </div>
                        <b className={item.delta >= 0 ? styles.plus : styles.minus}>
                          {item.delta >= 0 ? "+" : ""}
                          {item.delta}
                        </b>
                        <span>余 {item.balanceAfter}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </>
            )}
          </section>
        </>
      )}
    </div>
  );
}

const STATUS_TEXT: Record<string, string> = {
  pending: "待审核",
  listed: "已挂牌",
  paused: "已停牌",
  rejected: "已驳回",
};

/** 我的作品一行：状态、驳回原因，以及「改稿重提」。 */
function MyWorkRow({ work, onSaved }: { work: MyWork; onSaved: () => void }) {
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(work.title);
  const [description, setDescription] = useState("");
  const [note, setNote] = useState("");

  const save = useMutation({
    mutationFn: () =>
      api.editWork(work.workId, {
        title: title.trim() || undefined,
        description: description.trim() || undefined,
      }),
    onSuccess: () => {
      setNote("已重新提交审核，通过后自动上架");
      setEditing(false);
      onSaved();
    },
    onError: (e: Error) => setNote(e.message),
  });

  const tagClass =
    work.reviewStatus === "rejected"
      ? `${styles.tag} ${styles.rejected}`
      : work.reviewStatus === "halted"
        ? `${styles.tag} ${styles.paused}`
        : work.reviewStatus === "listed"
          ? `${styles.tag} ${styles.listed}`
          : styles.tag;

  // 观猹投稿自检：只在参评作品上出现，点一次逐项看哪里不对
  const [check, setCheck] = useState<{
    ok: boolean;
    items: { key: string; label: string; ok: boolean; detail?: string | null; blocking: boolean }[];
  } | null>(null);
  const runCheck = useMutation({
    mutationFn: () => api.tokendanceCheck(work.workId),
    onSuccess: (data) => setCheck(data),
    onError: (e: Error) => setNote(e.message),
  });

  return (
    <li>
      <div className={styles.row}>
        <div>
          <em>{work.number}</em>
          <b>{work.title}</b>
        </div>
        <span className={tagClass}>{STATUS_TEXT[work.status] ?? work.status}</span>
      </div>
      <small>
        {work.category} · {work.investors} 位投资人投过 · 提交于 {work.createdAt.slice(0, 10)}
      </small>
      {work.rejectReason && <small>驳回原因：{work.rejectReason}</small>}
      {work.haltedReason && <small>停牌说明：{work.haltedReason}</small>}
      {editing ? (
        <div className={styles.workForm}>
          <input
            value={title}
            aria-label="作品名"
            onChange={(event) => setTitle(event.target.value)}
          />
          <textarea
            value={description}
            aria-label="作品介绍"
            placeholder="补充改了什么（演示链接、截图、功能说明）"
            onChange={(event) => setDescription(event.target.value)}
          />
          <div className={styles.actions}>
            <button
              className="btn"
              disabled={save.isPending}
              onClick={() => save.mutate()}
            >
              {save.isPending ? "提交中…" : "提交重审"}
            </button>
            <button className="btn alt" onClick={() => setEditing(false)}>
              取消
            </button>
          </div>
        </div>
      ) : (
        <div className={styles.actions}>
          <button className="btn alt" onClick={() => setEditing(true)}>
            {work.reviewStatus === "rejected" ? "改稿重提" : "编辑作品"}
          </button>
          <button
            className="btn alt"
            disabled={runCheck.isPending}
            onClick={() => runCheck.mutate()}
          >
            {runCheck.isPending ? "自检中…" : "观猹自检"}
          </button>
        </div>
      )}
      {check && (
        <ul className={styles.hint}>
          {check.items.map((item) => (
            <li key={item.key}>
              {item.ok ? "✓" : item.blocking ? "✗" : "!"} {item.label}
              {item.detail ? ` — ${item.detail}` : ""}
            </li>
          ))}
        </ul>
      )}
      {note && <small>{note}</small>}
    </li>
  );
}
