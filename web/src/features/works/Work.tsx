import { Invest } from "./Invest";
import { PosterPanel } from "./Poster";
import { Scramble } from "../../components/Scramble";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type CSSProperties } from "react";
import { api, type Work } from "../../api/client";
import { jumpToAuthorize } from "../../api/tokendance";
import { useNavigation } from "../../components/navigation";
import { useAuth } from "../../components/auth";
import { Status } from "../../components/Status";
import { Dialog } from "../../components/Dialog";
import { Draw } from "../hall/Draw";
import styles from "./Work.module.css";

export function Cover({ work: w }: { work: Work }) {
  const [failed, setFailed] = useState(false);
  if (w.coverUrl && !failed)
    return (
      <img
        className={"cover " + styles.photo}
        src={w.coverUrl}
        alt=""
        loading="lazy"
        onError={() => setFailed(true)}
      />
    );
  const i = Number(w.number.split("-")[1]) - 1;
  if (
    import.meta.env.DEV &&
    !import.meta.env.VITE_API_ORIGIN &&
    i >= 0 &&
    i < 9
  )
    return (
      <div
        className="cover"
        style={{
          backgroundPosition: `${(i % 3) * 50}% ${Math.floor(i / 3) * 50}%`,
        }}
      />
    );
  return (
    <div
      className={"cover " + styles.fallback}
      style={
        {
          "--h": (i * 137) % 360,
          "--angle": ((i * 73) % 180) + "deg",
        } as CSSProperties
      }
    >
      <i />
      <b>{w.title}</b>
    </div>
  );
}
export function WorkCard({ work: w }: { work: Work }) {
  const { open } = useNavigation();
  const cache = useQueryClient();
  const reveal = (e: { currentTarget: Element }) => {
    cache.setQueryData(["work", w.workId], w);
    const art = e.currentTarget
      .closest("article")
      ?.querySelector<HTMLElement>(".cover");
    if (art && "startViewTransition" in document) {
      art.style.viewTransitionName = "work-art";
      setTimeout(() => art.style.removeProperty("view-transition-name"), 700);
    }
    open(w.workId);
  };
  return (
    <article
      data-work={w.workId}
      className="card"
      onClick={(e) => reveal(e)}
      onPointerMove={(e) => {
        if (e.pointerType !== "mouse") return;
        const el = e.currentTarget,
          box = el.getBoundingClientRect();
        el.style.setProperty("--x", e.clientX - box.left + "px");
        el.style.setProperty("--y", e.clientY - box.top + "px");
      }}
    >
      <div className="art">
        <Cover work={w} />
        <span>{w.number}</span>
      </div>
      <div className="desc">
        <div>
          <button className={styles.title}>
            <b>{w.title}</b>
          </button>
          <small>
            {w.category}
            {w.tokendanceTrack ? " · 观猹赛道" : ""}
          </small>
        </div>
        <p>
          {w.author}
          {w.status === "paused" ? " · 停牌复核中" : ""}
        </p>
        <sub>年度榜单于 12.31 揭晓</sub>
      </div>
    </article>
  );
}
export function WorkDialog({ workId }: { workId: string }) {
  const { drawn } = useNavigation();
  const { signedIn, userId } = useAuth();
  const cache = useQueryClient();
  const [invest, setInvest] = useState(false);
  const [poster, setPoster] = useState(false);
  const [gate, setGate] = useState(false);
  const query = useQuery({
    queryKey: ["work", workId],
    queryFn: () => api.work(workId),
  });
  // 闸门里的「去授权领取」。已绑定（状态缓存滞后）就关闸放行
  const authJump = useMutation({
    mutationFn: jumpToAuthorize,
    onSuccess: (jumped) => {
      if (!jumped) setGate(false);
    },
  });
  const w = query.data;
  if (!w)
    return (
      <Dialog title="作品详情">
        <Status query={query} />
      </Dialog>
    );
  if (invest) return <Invest work={w} back={() => setInvest(false)} />;
  if (poster) return <PosterPanel work={w} back={() => setPoster(false)} />;
  const self = signedIn && userId === w.authorId;
  // 参评老吃家的作品按真实 Token 调用计费体验：没有可用 Key 就先过授权这道闸。
  // 演示视频（/api/）只是回放，不消耗 Token，不拦。
  const gated = w.tokendanceTrack && !w.demoUrl.startsWith("/api/") && !self;
  async function tryPlay(target: Work) {
    try {
      const st = await cache.fetchQuery({
        queryKey: ["tokendance", userId],
        queryFn: api.tokendanceStatus,
        staleTime: 60_000,
      });
      if (st.enabled && st.key.bound && st.key.status === "active") {
        window.open(target.demoUrl, "_blank", "noreferrer");
        return;
      }
    } catch {
      // 查不到状态按无 Key 处理——体验 AI 作品前这道闸必须过
    }
    setGate(true);
  }
  return (
    <Dialog title={drawn ? <Scramble text={w.title} /> : w.title}>
      <Cover work={w} />
      <div className={styles.badges}>
        <span className={styles.badge} data-live={w.status === "listed"}>
          {w.status === "paused" ? "暂停展示" : "年度作品"}
        </span>
      </div>
      <p>
        {w.number}　·　{w.category}　·　{w.author}
      </p>
      {w.tokendanceTrack && (
        <div className={styles.track}>
          <b>2026 Token 老吃家</b>
          <p>
            AI 能力由 TokenDance 提供
            {w.modelSlug
              ? ` · 指定模型 ${w.modelSlug}`
              : " · 以作品内实际调用为准"}
            　·　不可更换
          </p>
          <p>
            用你的 Token 钱包即可按量游玩：在作品里连接 TokenPay
            钱包，新用户可在{" "}
            <a
              href="https://tokendance.space/"
              target="_blank"
              rel="noreferrer"
            >
              观猹领取 ¥58 体验金 ↗
            </a>
            。模型由创作者写死，是为了让所有玩家的作答条件一致——这是评奖口径的一部分。
          </p>
        </div>
      )}
      <p>{w.description}</p>
      <div className="row">
        <strong>
          {w.demoUrl.startsWith("/api/") ? "演示视频" : "在线演示"}
        </strong>
        <span>
          {self ? (
            <span>这是你自己的作品，不用自己玩；作品页地址已在后台登记。</span>
          ) : gated ? (
            <button onClick={() => void tryPlay(w)}>开始玩 ↗</button>
          ) : (
            <a href={w.demoUrl} target="_blank" rel="noreferrer">
              {w.demoUrl.startsWith("/api/")
                ? "▶ 打开演示视频"
                : "打开演示地址 ↗"}
            </a>
          )}
        </span>
      </div>
      <p>
        票数与融资金额在 12.31 揭晓前保密。注资余额归零时，至少要持有 2
        件不同作品。
      </p>
      <div className="actions">
        <Draw exclude={w.workId} />
        {!signedIn ? (
          <button className="btn" onClick={() => setInvest(true)}>
            登录后注资
          </button>
        ) : (
          <button
            className="btn"
            disabled={w.status === "paused" || self}
            onClick={() => setInvest(true)}
          >
            {self
              ? "不能支持自己的作品"
              : w.status === "paused"
                ? "暂停展示"
                : "我要注资"}
          </button>
        )}
      </div>
      <div className="actions">
        <button className="btn alt" onClick={() => setPoster(true)}>
          分享朋友圈
        </button>
      </div>
      {gate && (
        <Dialog title="还没有可用的 API Key">
          <p>
            这件作品按真实 Token 调用计费体验。你还没有绑定观猹
            Key——去观猹登录授权即可领取，新用户有 ¥58
            体验金；绑定后回来就能直接玩。
          </p>
          <p>只投票、写评语不需要 Key，不受影响。</p>
          <div className="actions">
            <button className="btn alt" onClick={() => setGate(false)}>
              先不玩了
            </button>
            <button
              className="btn"
              disabled={authJump.isPending}
              onClick={() => authJump.mutate()}
            >
              {authJump.isPending ? "跳转中…" : "去授权领取"}
            </button>
          </div>
        </Dialog>
      )}
    </Dialog>
  );
}
