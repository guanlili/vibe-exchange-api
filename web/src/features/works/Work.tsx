import { Invest } from "./Invest";
import { PosterPanel } from "./Poster";
import { Scramble } from "../../components/Scramble";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type CSSProperties } from "react";
import { api, type Work } from "../../api/client";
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
        <sub>
          年度榜单于 12.31 揭晓
        </sub>
      </div>
    </article>
  );
}
export function WorkDialog({ workId }: { workId: string }) {
  const { drawn } = useNavigation();
  const { signedIn, userId } = useAuth();
  const [invest, setInvest] = useState(false);
  const [poster, setPoster] = useState(false);
  const query = useQuery({
    queryKey: ["work", workId],
    queryFn: () => api.work(workId),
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
            {w.modelSlug ? ` · 指定模型 ${w.modelSlug}` : " · 以作品内实际调用为准"}
            　·　不可更换
          </p>
          <p>
            用你的 Token 钱包即可按量游玩：在作品里连接 TokenPay 钱包，新用户可在{" "}
            <a href="https://tokendance.space/" target="_blank" rel="noreferrer">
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
          ) : (
            <a
              href={w.demoUrl}
              target="_blank"
              rel="noreferrer"
              onClick={(e) => {
                // 观猹赛道：先同步开窗口占位（iOS Safari 会拦异步 window.open），再异步拿本人明文 Key 拼进 hash 重定向；普通作品走原生链接
                if (!w.tokendanceTrack) return;
                e.preventDefault();
                // 不能带 noopener/noreferrer："noopener" 会让 window.open 返回 null，
                // 下面就没法用 win.location.replace 补 Key（只会在新标签页里打开没 Key 的原地址）。
                // 改成手动断开 opener，效果等价且仍能拿到窗口句柄。
                const win = window.open(w.demoUrl, "_blank");
                if (win) win.opener = null;
                void api
                  .tokendanceStatus()
                  .then((status) => {
                    const key = status.keyPlain;
                    const url = key
                      ? w.demoUrl +
                        (w.demoUrl.includes("#") ? "&" : "#") +
                        "td_key=" +
                        encodeURIComponent(key)
                      : w.demoUrl;
                    if (win) win.location.replace(url);
                    else window.open(url, "_blank", "noopener,noreferrer");
                  })
                  .catch(() => {
                    // 未绑定/未登录/接口失败：不阻塞玩家，占位窗口已按原地址打开；不打印 Key
                    if (win) win.location.replace(w.demoUrl);
                  });
              }}
            >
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
            {self ? "不能支持自己的作品" : w.status === "paused" ? "暂停展示" : "我要注资"}
          </button>
        )}
      </div>
      <div className="actions">
        <button className="btn alt" onClick={() => setPoster(true)}>
          分享朋友圈
        </button>
      </div>
    </Dialog>
  );
}
