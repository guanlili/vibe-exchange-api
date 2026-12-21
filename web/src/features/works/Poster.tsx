import { useEffect, useState } from "react";
import QRCode from "qrcode";
import type { Work } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import styles from "./Poster.module.css";

/** 朋友圈海报：1080×1920 竖版，一屏讲清「这是什么作品、谁做的、去哪看」。 */
const W = 1080;
const H = 1920;

const GOLD = "#ffda8b";
const IVORY = "#fff3d4";
const MUTED = "#adbfaf";

function wrap(
  ctx: CanvasRenderingContext2D,
  text: string,
  maxWidth: number,
  maxLines: number,
): string[] {
  const lines: string[] = [];
  let line = "";
  for (const ch of Array.from(text)) {
    if (ch === "\n") {
      lines.push(line);
      line = "";
      if (lines.length >= maxLines) break;
      continue;
    }
    const next = line + ch;
    if (ctx.measureText(next).width > maxWidth && line) {
      lines.push(line);
      line = ch;
      if (lines.length >= maxLines) break;
    } else {
      line = next;
    }
  }
  if (lines.length < maxLines && line) lines.push(line);
  if (lines.length >= maxLines) {
    const last = lines[maxLines - 1];
    if (last.length > 1) lines[maxLines - 1] = last.slice(0, -1) + "…";
    return lines.slice(0, maxLines);
  }
  return lines;
}

function roundRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

/** 封面可能来自 COS 且不带 CORS 头：加载失败就返回 null，海报降级成纯排版版。 */
function loadCover(
  url: string | null | undefined,
): Promise<HTMLImageElement | null> {
  if (!url) return Promise.resolve(null);
  return new Promise((resolve) => {
    const img = new Image();
    img.crossOrigin = "anonymous";
    const done = (value: HTMLImageElement | null) => resolve(value);
    const timer = window.setTimeout(() => done(null), 4000);
    img.onload = () => {
      window.clearTimeout(timer);
      done(img);
    };
    img.onerror = () => {
      window.clearTimeout(timer);
      done(null);
    };
    img.src = url;
  });
}

export function workLink(workId: string): string {
  // hash 路由：作品是靠 ?panel=<id> 打开的，分享出去必须带上
  return `${location.origin}${location.pathname}#/?panel=${encodeURIComponent(workId)}`;
}

async function drawPoster(
  work: Work,
  link: string,
  cover: HTMLImageElement | null,
): Promise<string> {
  const canvas = document.createElement("canvas");
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("当前浏览器不支持生成海报");

  // 底：墨绿渐变 + 顶部暖光
  const bg = ctx.createLinearGradient(0, 0, 0, H);
  bg.addColorStop(0, "#04241d");
  bg.addColorStop(0.55, "#021711");
  bg.addColorStop(1, "#01100d");
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, W, H);
  const glow = ctx.createRadialGradient(W / 2, 120, 0, W / 2, 120, 780);
  glow.addColorStop(0, "rgba(255,218,139,0.20)");
  glow.addColorStop(1, "rgba(255,218,139,0)");
  ctx.fillStyle = glow;
  ctx.fillRect(0, 0, W, 900);

  // 眉标
  ctx.fillStyle = GOLD;
  ctx.fillRect(80, 96, 64, 4);
  ctx.font = '24px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = "rgba(255,243,212,0.72)";
  ctx.letterSpacing = "6px";
  ctx.fillText("VIBE 2026 · 年度小赏", 164, 106);
  ctx.letterSpacing = "0px";

  // 底部二维码组的位置先定好：正文的可用高度要靠它算
  const qrSize = 210;
  const qrX = 80;
  const qrY = H - qrSize - 160;

  // 正文先量尺寸再选起点：没封面时整块在「眉标之下、二维码之上」垂直居中，
  // 否则短标题+短简介会全挤在顶部、中间空一大片。
  const titleSize = cover ? 66 : 76;
  const titleLine = cover ? 88 : 102;
  const descFont = cover ? 34 : 38;
  const descLine = cover ? 56 : 62;
  const desc = (work.description || "").replace(/\s+/g, " ").trim();

  ctx.font = `bold ${titleSize}px Georgia, "Songti SC", "Noto Serif SC", serif`;
  const titleLines = wrap(ctx, work.title, W - 160, 3);
  ctx.font = `${descFont}px "PingFang SC", "Microsoft Yahei", sans-serif`;
  const descLines = wrap(ctx, desc, W - 160, cover ? 4 : 7);
  const contentH =
    titleLines.length * titleLine +
    14 +
    56 +
    62 +
    descLines.length * descLine +
    (work.tokendanceTrack ? 96 : 0);

  const bodyTop = 300;
  const bodyBottom = qrY - 90;
  let y = bodyTop;
  if (cover) {
    const boxW = W - 160;
    const boxH = 440;
    y = 200;
    ctx.save();
    roundRect(ctx, 80, y, boxW, boxH, 28);
    ctx.clip();
    // cover
    const ratio = Math.max(boxW / cover.width, boxH / cover.height);
    const dw = cover.width * ratio;
    const dh = cover.height * ratio;
    ctx.drawImage(cover, 80 + (boxW - dw) / 2, y + (boxH - dh) / 2, dw, dh);
    const shade = ctx.createLinearGradient(0, y + boxH * 0.55, 0, y + boxH);
    shade.addColorStop(0, "rgba(2,23,17,0)");
    shade.addColorStop(1, "rgba(2,23,17,0.72)");
    ctx.fillStyle = shade;
    ctx.fillRect(80, y, boxW, boxH);
    ctx.restore();
    y += boxH + 84;
  } else {
    // 内容偏多时不硬居中（会顶到眉标），从最低安全位开始
    y = Math.max(bodyTop - 40, bodyTop + (bodyBottom - bodyTop - contentH) / 2);
  }

  // 没封面且正文短时，中部会空出一大块：用超大号作品编号做底纹，把空白兜住
  const gapTop = y + contentH;
  if (!cover && qrY - 70 - gapTop > 200) {
    ctx.save();
    ctx.globalAlpha = 0.07;
    ctx.fillStyle = GOLD;
    ctx.font = 'bold 150px Georgia, "Songti SC", "Noto Serif SC", serif';
    ctx.textAlign = "center";
    ctx.fillText(work.number, W / 2, (gapTop + qrY - 70) / 2 + 52);
    ctx.restore();
    ctx.textAlign = "left";
  }

  // 标题
  ctx.fillStyle = GOLD;
  ctx.font = `bold ${titleSize}px Georgia, "Songti SC", "Noto Serif SC", serif`;
  for (const line of titleLines) {
    ctx.fillText(line, 80, y);
    y += titleLine;
  }
  y += 14;

  // 金线
  const rule = ctx.createLinearGradient(80, 0, 520, 0);
  rule.addColorStop(0, "rgba(255,218,139,0.75)");
  rule.addColorStop(1, "rgba(255,218,139,0)");
  ctx.fillStyle = rule;
  ctx.fillRect(80, y, 440, 2);
  y += 56;

  // 作者 · 分类 · 编号
  ctx.font = '30px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = "rgba(255,243,212,0.78)";
  ctx.fillText(`${work.author} · ${work.category} · ${work.number}`, 80, y);
  y += 62;

  // 一句话：有封面时给底部二维码让位，最多 4 行；无封面时可以用到 7 行
  ctx.font = `${descFont}px "PingFang SC", "Microsoft Yahei", sans-serif`;
  ctx.fillStyle = "rgba(255,243,212,0.86)";
  for (const line of descLines) {
    ctx.fillText(line, 80, y);
    y += descLine;
  }

  // 观猹赛道
  if (work.tokendanceTrack) {
    y += 26;
    const label = work.modelSlug
      ? `2026 Token 老吃家 · ${work.modelSlug}`
      : "2026 Token 老吃家 · AI 能力由 TokenDance 提供";
    ctx.font = '26px "PingFang SC", "Microsoft Yahei", sans-serif';
    const textW = ctx.measureText(label).width;
    ctx.strokeStyle = "rgba(255,218,139,0.62)";
    ctx.lineWidth = 2;
    roundRect(ctx, 80, y - 34, textW + 48, 58, 29);
    ctx.stroke();
    ctx.fillStyle = GOLD;
    ctx.fillText(label, 104, y + 6);
    y += 70;
  }

  // 底部：二维码 + 提示
  let qr: string | null = null;
  try {
    qr = await QRCode.toDataURL(link, {
      margin: 0,
      width: qrSize * 2,
      errorCorrectionLevel: "M",
    });
  } catch {
    qr = null;
  }
  if (qr) {
    const img = new Image();
    img.src = qr;
    await img.decode().catch(() => undefined);
    ctx.fillStyle = "#ffffff";
    roundRect(ctx, qrX - 14, qrY - 14, qrSize + 28, qrSize + 28, 18);
    ctx.fill();
    ctx.drawImage(img, qrX, qrY, qrSize, qrSize);
  }
  const textX = qr ? qrX + qrSize + 56 : 80;
  ctx.fillStyle = GOLD;
  ctx.font = 'bold 38px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillText(qr ? "扫码看作品 · 投票支持" : "扫码看作品", textX, qrY + 78);
  ctx.font = '26px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = "rgba(173,191,175,0.9)";
  const linkLines = wrap(
    ctx,
    link.replace(/^https?:\/\//, ""),
    W - textX - 80,
    2,
  );
  let ly = qrY + 128;
  for (const line of linkLines) {
    ctx.fillText(line, textX, ly);
    ly += 38;
  }

  // 页脚
  ctx.strokeStyle = "rgba(255,218,139,0.28)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(80, H - 118);
  ctx.lineTo(W - 80, H - 118);
  ctx.stroke();
  ctx.font = '25px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = "rgba(173,191,175,0.85)";
  ctx.fillText("2026.12.21 – 12.31　·　票数与融资金额 12.31 揭晓", 80, H - 66);

  return canvas.toDataURL("image/png");
}

export function PosterPanel({ work, back }: { work: Work; back: () => void }) {
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const link = workLink(work.workId);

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
  }, [work.workId]);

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
        {url && (
          <img
            className={styles.poster}
            src={url}
            alt={`${work.title} 分享海报`}
          />
        )}
        {url && (
          <p className={styles.note}>
            微信不允许网页直接发朋友圈：先保存图片，再打开微信「发现 → 朋友圈 →
            从相册选择」发布，
            顺手贴上复制好的文案。微信内打开时，也可以点右上角「···」分享给朋友或群。
          </p>
        )}
      </div>
    </Dialog>
  );
}
