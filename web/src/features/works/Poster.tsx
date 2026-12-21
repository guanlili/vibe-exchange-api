import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, type Work } from "../../api/client";
import { useAuth } from "../../components/auth";
import { Dialog } from "../../components/Dialog";
import { drawPoster, workLink, type PosterImage } from "./posterDraw";
import styles from "./Poster.module.css";

/** 封面可能来自 COS 且不带 CORS 头：加载失败就返回 null，海报降级成纯排版版。 */
function loadCover(url: string | null | undefined): Promise<PosterImage | null> {
  if (!url) return Promise.resolve(null);
  return new Promise((resolve) => {
    const img = new Image();
    img.crossOrigin = "anonymous";
    const timer = window.setTimeout(() => resolve(null), 4000);
    img.onload = () => {
      window.clearTimeout(timer);
      resolve({ width: img.width, height: img.height, source: img });
    };
    img.onerror = () => {
      window.clearTimeout(timer);
      resolve(null);
    };
    img.src = url;
  });
}

export function PosterPanel({ work, back }: { work: Work; back: () => void }) {
  const { signedIn } = useAuth();
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  // 分享者自己的邀请码：顺手把作品海报也变成拉新入口，谁扫到就归到谁
  const report = useQuery({
    queryKey: ["investorReport"],
    queryFn: api.investorReport,
    enabled: signedIn,
    retry: false,
  });
  const inviteCode = signedIn ? (report.data?.inviteCode ?? "") : "";
  const link = workLink(work.workId, inviteCode);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        // 先带封面画一版；封面没 CORS 头会污染画布，toDataURL 抛错就退回纯排版版
        const cover = await loadCover(work.coverUrl);
        let data = "";
        try {
          data = await drawPoster(work, link, cover);
        } catch {
          data = await drawPoster(work, link, null);
        }
        if (alive) setUrl(data);
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : "海报生成失败");
      }
    })();
    return () => {
      alive = false;
    };
  }, [work.workId, inviteCode]);

  async function save() {
    setNote("");
    try {
      const resp = await fetch(url);
      const blob = await resp.blob();
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `VIBE-${work.number}-${work.title}.png`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 4000);
      setNote("已保存。手机若没进相册，长按上面这张图选「保存图片」。");
    } catch {
      setNote("下载失败，长按上面这张图保存即可。");
    }
  }

  async function copyText() {
    const text = `《${work.title}》— ${work.author}\n${work.description}\n${link}`;
    try {
      await navigator.clipboard.writeText(text);
      setNote("文案已复制，去微信粘贴即可。");
    } catch {
      setNote("复制失败，可以手动长按上面的链接复制。");
    }
  }

  return (
    <Dialog title="分享到朋友圈">
      <div className={styles.panel}>
        <button className="btn alt" onClick={back}>
          ← 返回作品
        </button>
        {error && <p className={styles.note}>{error}</p>}
        {!url && !error && <p className={styles.note}>正在生成海报…</p>}
        {/* 按钮放图上方：手机一屏看不到图下面的按钮，先给动作再给预览 */}
        {url && (
          <div className={styles.actions}>
            <button className="btn" onClick={() => void save()}>
              保存到相册
            </button>
            <button className="btn alt" onClick={() => void copyText()}>
              复制文案
            </button>
          </div>
        )}
        {note && <p className={styles.note}>{note}</p>}
        {url && <img className={styles.poster} src={url} alt={`${work.title} 分享海报`} />}
        {url && (
          <p className={styles.note}>
            微信不允许网页直接发朋友圈：先保存图片，再打开微信「发现 → 朋友圈 → 从相册选择」发布，
            顺手贴上复制好的文案。微信内打开时，也可以点右上角「···」分享给朋友或群。
          </p>
        )}
      </div>
    </Dialog>
  );
}
