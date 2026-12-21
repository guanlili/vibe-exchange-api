import QRCode from "qrcode";

/** 朋友圈海报：1080×1920 竖版，一屏讲清「这是什么作品、谁做的、去哪投票」。 */
const W = 1080;
const H = 1920;
const M = 80; // 左右留白

const GOLD = "#ffda8b";
const GOLD_DIM = "#f0c07a";
const IVORY = "#fff3d4";
const MUTED = "#a8bcae";
const INK = "#021711";

const QR_SIZE = 212;
const QR_Y = H - QR_SIZE - 130;

export type PosterImage = { width: number; height: number; source: CanvasImageSource };

export type PosterWork = {
  workId: string;
  number: string;
  title: string;
  author: string;
  category: string;
  description?: string | null;
  coverUrl?: string | null;
  tokendanceTrack?: boolean;
  modelSlug?: string | null;
};

type CanvasFactory = () => HTMLCanvasElement;
type ImageLoader = (url: string) => Promise<PosterImage | null>;

const browserCanvas: CanvasFactory = () => document.createElement("canvas");

const browserImage: ImageLoader = (url) =>
  new Promise((resolve) => {
    const img = new Image();
    img.crossOrigin = "anonymous";
    const timer = setTimeout(() => resolve(null), 4000);
    img.onload = () => {
      clearTimeout(timer);
      resolve({ width: img.width, height: img.height, source: img });
    };
    img.onerror = () => {
      clearTimeout(timer);
      resolve(null);
    };
    img.src = url;
  });

let makeCanvas: CanvasFactory = browserCanvas;
let loadImage: ImageLoader = browserImage;

/** 预览/自测时把 canvas 与图片解码换成 node 实现；浏览器里不用调。 */
export function configurePoster(opts: { canvas?: CanvasFactory; image?: ImageLoader }) {
  if (opts.canvas) makeCanvas = opts.canvas;
  if (opts.image) loadImage = opts.image;
}

export function resetPoster() {
  makeCanvas = browserCanvas;
  loadImage = browserImage;
}

export function workLink(
  workId: string,
  ref = "",
  origin = location.origin,
  pathname = location.pathname,
): string {
  // hash 路由：作品是靠 ?panel=<id> 打开的，分享出去必须带上。
  // 邀请码放在 # 之前：活动站启动时从 location.search 读 ref，先存再谈路由。
  const code = ref.trim();
  const invite = code ? `?ref=${encodeURIComponent(code)}` : "";
  return `${origin}${pathname}${invite}#/?panel=${encodeURIComponent(workId)}`;
}

function wrapAll(ctx: CanvasRenderingContext2D, text: string, maxWidth: number): string[] {
  const lines: string[] = [];
  let line = "";
  for (const ch of Array.from(text)) {
    if (ch === "\n") {
      lines.push(line);
      line = "";
      continue;
    }
    const next = line + ch;
    if (ctx.measureText(next).width > maxWidth && line) {
      lines.push(line);
      line = ch;
    } else {
      line = next;
    }
  }
  if (line) lines.push(line);
  return lines;
}

/** 标题放不下就降字号，别把作品名截成「水墨长…」 */
function fitTitle(
  ctx: CanvasRenderingContext2D,
  title: string,
  sizes: number[],
  maxLines: number,
): { size: number; lines: string[] } {
  let size = sizes[0];
  let lines: string[] = [];
  for (const s of sizes) {
    ctx.font = `bold ${s}px "Songti SC", Georgia, "Noto Serif SC", serif`;
    const all = wrapAll(ctx, title, W - M * 2);
    size = s;
    lines = all;
    if (all.length <= maxLines) break;
  }
  if (lines.length > maxLines) {
    lines = lines.slice(0, maxLines);
    lines[maxLines - 1] = lines[maxLines - 1].slice(0, -1) + "…";
  }
  return { size, lines };
}

function wrap(ctx: CanvasRenderingContext2D, text: string, maxWidth: number, maxLines: number): string[] {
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
  if (lines.length >= maxLines && lines[maxLines - 1].length > 1) {
    lines[maxLines - 1] = lines[maxLines - 1].slice(0, -1) + "…";
  }
  return lines.slice(0, maxLines);
}

function roundRect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

function diamond(ctx: CanvasRenderingContext2D, cx: number, cy: number, r: number) {
  ctx.beginPath();
  ctx.moveTo(cx, cy - r);
  ctx.lineTo(cx + r, cy);
  ctx.lineTo(cx, cy + r);
  ctx.lineTo(cx - r, cy);
  ctx.closePath();
}

/** 底：墨绿渐变 + 顶部暖光 + 极淡噪点，避免死板的大色块 */
function paintBackground(ctx: CanvasRenderingContext2D) {
  const bg = ctx.createLinearGradient(0, 0, 0, H);
  bg.addColorStop(0, "#062b22");
  bg.addColorStop(0.42, "#03201a");
  bg.addColorStop(1, "#010c09");
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, W, H);

  const glow = ctx.createRadialGradient(W / 2, 60, 0, W / 2, 60, 900);
  glow.addColorStop(0, "rgba(255,218,139,0.22)");
  glow.addColorStop(0.55, "rgba(255,218,139,0.06)");
  glow.addColorStop(1, "rgba(255,218,139,0)");
  ctx.fillStyle = glow;
  ctx.fillRect(0, 0, W, 1000);

  // 底部一点冷光，压住下缘
  const cool = ctx.createRadialGradient(W / 2, H, 0, W / 2, H, 900);
  cool.addColorStop(0, "rgba(80,180,150,0.10)");
  cool.addColorStop(1, "rgba(80,180,150,0)");
  ctx.fillStyle = cool;
  ctx.fillRect(0, H - 800, W, 800);

  // 噪点：细颗粒，手机上看不出颗粒，但不会是一片塑料色
  for (let i = 0; i < 900; i++) {
    const x = Math.random() * W;
    const y = Math.random() * H;
    ctx.fillStyle = Math.random() > 0.5 ? "rgba(255,255,255,0.045)" : "rgba(255,218,139,0.035)";
    ctx.fillRect(x, y, 1.6, 1.6);
  }

  // 内框 + 四角金线
  ctx.strokeStyle = "rgba(255,218,139,0.14)";
  ctx.lineWidth = 1;
  ctx.strokeRect(46, 46, W - 92, H - 92);
  ctx.strokeStyle = "rgba(255,218,139,0.55)";
  ctx.lineWidth = 2.5;
  const L = 54;
  const corners: [number, number, number, number][] = [
    [46, 46, 1, 1],
    [W - 46, 46, -1, 1],
    [46, H - 46, 1, -1],
    [W - 46, H - 46, -1, -1],
  ];
  for (const [x, y, dx, dy] of corners) {
    ctx.beginPath();
    ctx.moveTo(x, y + dy * L);
    ctx.lineTo(x, y);
    ctx.lineTo(x + dx * L, y);
    ctx.stroke();
  }
}

function paintTopBar(ctx: CanvasRenderingContext2D, number: string) {
  ctx.fillStyle = GOLD;
  ctx.fillRect(M, 96, 8, 34);

  ctx.textAlign = "left";
  ctx.font = 'bold 30px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = GOLD;
  ctx.fillText("VIBE 2026", M + 26, 126);

  const w = ctx.measureText("VIBE 2026").width;
  ctx.font = '24px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = "rgba(255,243,212,0.66)";
  ctx.fillText("／年度小赏", M + 26 + w + 14, 126);

  ctx.textAlign = "right";
  ctx.font = '22px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = "rgba(168,188,174,0.72)";
  ctx.fillText(number, W - M, 124);
  ctx.textAlign = "left";

  const line = ctx.createLinearGradient(M, 0, W - M, 0);
  line.addColorStop(0, "rgba(255,218,139,0.34)");
  line.addColorStop(0.7, "rgba(255,218,139,0.10)");
  line.addColorStop(1, "rgba(255,218,139,0)");
  ctx.fillStyle = line;
  ctx.fillRect(M, 168, W - M * 2, 1.5);
}

/** 正文块：标题 / 金线 / 作者行 / 一句话 / 观猹标识，返回结束 y */
function paintBody(
  ctx: CanvasRenderingContext2D,
  opts: {
    work: PosterWork;
    startY: number;
    titleLines: string[];
    descLines: string[];
    titleSize: number;
    titleLine: number;
    descSize: number;
    descLine: number;
  },
): number {
  const { work, titleLines, descLines, titleSize, titleLine, descSize, descLine } = opts;
  let y = opts.startY;

  ctx.textAlign = "left";
  ctx.fillStyle = GOLD;
  ctx.font = `bold ${titleSize}px "Songti SC", Georgia, "Noto Serif SC", serif`;
  for (const line of titleLines) {
    ctx.fillText(line, M, y);
    y += titleLine;
  }
  y += 22;

  const rule = ctx.createLinearGradient(M, 0, M + 200, 0);
  rule.addColorStop(0, "rgba(255,218,139,0.85)");
  rule.addColorStop(1, "rgba(255,218,139,0.05)");
  ctx.fillStyle = rule;
  ctx.fillRect(M, y, 200, 2);
  ctx.fillStyle = "rgba(255,218,139,0.9)";
  diamond(ctx, M + 216, y + 1, 5);
  ctx.fill();
  y += 56;

  // 作者名用金色，后面的分类编号压低，层级一眼分清
  ctx.font = 'bold 30px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = GOLD_DIM;
  ctx.fillText(work.author, M, y);
  const aw = ctx.measureText(work.author).width;
  ctx.font = '26px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = "rgba(168,188,174,0.9)";
  ctx.fillText(`· ${work.category} · ${work.number}`, M + aw + 12, y);
  y += 62;

  ctx.font = `${descSize}px "PingFang SC", "Microsoft Yahei", sans-serif`;
  ctx.fillStyle = "rgba(255,243,212,0.84)";
  for (const line of descLines) {
    ctx.fillText(line, M, y);
    y += descLine;
  }

  if (work.tokendanceTrack) {
    y += 22;
    // 改名后标签变长（+6 字），模型名也可能很长：先按 26px 量一次，撑出画布就缩字号
    const label = work.modelSlug
      ? `2026 Token 老吃家 · ${work.modelSlug}`
      : "2026 Token 老吃家 · AI 能力由 TokenDance 提供";
    ctx.font = '26px "PingFang SC", "Microsoft Yahei", sans-serif';
    let tw = ctx.measureText(label).width;
    const boxMax = W - M * 2;
    if (tw + 46 > boxMax) {
      const size = Math.max(16, Math.floor((26 * (boxMax - 46)) / tw));
      ctx.font = `${size}px "PingFang SC", "Microsoft Yahei", sans-serif`;
      tw = ctx.measureText(label).width;
    }
    ctx.strokeStyle = "rgba(255,218,139,0.55)";
    ctx.lineWidth = 1.6;
    roundRect(ctx, M, y - 32, tw + 46, 54, 27);
    ctx.stroke();
    ctx.fillStyle = GOLD;
    ctx.fillText(label, M + 23, y + 6);
    y += 66;
  }

  return y;
}

/** 留白里的引导：一条极淡的竖虚线 + 中点菱形，把视线从正文带到二维码 */
function paintGuide(ctx: CanvasRenderingContext2D, fromY: number, toY: number) {
  if (toY - fromY < 260) return;
  const cx = W / 2;
  ctx.save();
  ctx.setLineDash([2, 11]);
  ctx.strokeStyle = "rgba(255,218,139,0.22)";
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(cx, fromY + 44);
  ctx.lineTo(cx, toY - 44);
  ctx.stroke();
  ctx.restore();

  ctx.fillStyle = "rgba(255,218,139,0.5)";
  diamond(ctx, cx, (fromY + toY) / 2, 8);
  ctx.fill();
}

/** 留白太大时，中间立一块"为它投一票"的号召，别让海报中间空成一张纸 */
function paintCta(ctx: CanvasRenderingContext2D, fromY: number, toY: number) {
  const cx = W / 2;
  const cy = (fromY + toY) / 2;

  ctx.textAlign = "center";
  ctx.fillStyle = "rgba(255,218,139,0.45)";
  ctx.fillRect(cx - 28, cy - 104, 56, 1.5);
  ctx.fillRect(cx - 28, cy + 64, 56, 1.5);

  ctx.font = '26px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = "rgba(168,188,174,0.85)";
  ctx.fillText("2026 VIBE 年度小赏", cx, cy - 52);

  ctx.font = 'bold 66px "Songti SC", Georgia, "Noto Serif SC", serif';
  ctx.fillStyle = GOLD;
  ctx.fillText("为它投一票", cx, cy + 34);

  ctx.font = '26px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = "rgba(168,188,174,0.72)";
  ctx.fillText("打开作品 · 投出你的支持", cx, cy + 108);
  ctx.textAlign = "left";
}

async function paintQr(ctx: CanvasRenderingContext2D, link: string) {
  let qr: PosterImage | null = null;
  try {
    const dataUrl = await QRCode.toDataURL(link, { margin: 0, width: QR_SIZE * 2, errorCorrectionLevel: "M" });
    qr = await loadImage(dataUrl);
  } catch {
    qr = null;
  }

  // 白卡 + 投影，二维码不至于"贴"在深色背景上
  const cardX = M;
  const cardY = QR_Y - 30;
  const cardS = QR_SIZE + 60;
  ctx.save();
  ctx.shadowColor = "rgba(0,0,0,0.45)";
  ctx.shadowBlur = 28;
  ctx.shadowOffsetY = 10;
  ctx.fillStyle = "#ffffff";
  roundRect(ctx, cardX, cardY, cardS, cardS, 24);
  ctx.fill();
  ctx.restore();

  if (qr) ctx.drawImage(qr.source, cardX + 30, cardY + 30, QR_SIZE, QR_SIZE);

  const textX = cardX + cardS + 46;
  ctx.textAlign = "left";
  ctx.fillStyle = GOLD;
  ctx.font = 'bold 44px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillText("扫码投票", textX, QR_Y + 62);

  ctx.font = '26px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = "rgba(168,188,174,0.92)";
  ctx.fillText("长按识别 · 打开这个作品", textX, QR_Y + 112);

  ctx.font = '22px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = "rgba(168,188,174,0.6)";
  let ly = QR_Y + 158;
  for (const line of wrap(ctx, link.replace(/^https?:\/\//, ""), W - textX - M, 2)) {
    ctx.fillText(line, textX, ly);
    ly += 32;
  }
}

function paintFooter(ctx: CanvasRenderingContext2D) {
  const y = H - 116;
  const line = ctx.createLinearGradient(M, 0, W - M, 0);
  line.addColorStop(0, "rgba(255,218,139,0)");
  line.addColorStop(0.5, "rgba(255,218,139,0.26)");
  line.addColorStop(1, "rgba(255,218,139,0)");
  ctx.fillStyle = line;
  ctx.fillRect(M, y, W - M * 2, 1);

  ctx.font = '24px "PingFang SC", "Microsoft Yahei", sans-serif';
  ctx.fillStyle = "rgba(168,188,174,0.78)";
  ctx.textAlign = "left";
  ctx.fillText("2026.12.21 – 12.31", M, y + 54);
  ctx.textAlign = "right";
  ctx.fillText("票数与融资金额 12.31 揭晓", W - M, y + 54);
  ctx.textAlign = "left";
}

export async function drawPoster(work: PosterWork, link: string, cover: PosterImage | null): Promise<string> {
  const canvas = makeCanvas();
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("当前浏览器不支持生成海报");

  paintBackground(ctx);
  paintTopBar(ctx, work.number);

  const descSize = cover ? 34 : 40;
  const descLine = cover ? 52 : 66;
  const desc = (work.description || "").replace(/\s+/g, " ").trim();

  const fitted = fitTitle(ctx, work.title, cover ? [72, 64, 56] : [92, 84, 74, 66], 3);
  const titleSize = fitted.size;
  const titleLines = fitted.lines;
  const titleLine = Math.round(titleSize * 1.18);
  ctx.font = `${descSize}px "PingFang SC", "Microsoft Yahei", sans-serif`;
  const descLines = wrap(ctx, desc, W - M * 2, cover ? 4 : 6);

  // 正文一律从眉标下 300 起排：标题 3 行 + 简介 6 行的最坏情况也只到 1253，碰不到二维码
  const bodyTop = 300;

  let y: number;
  if (cover) {
    const boxX = M;
    const boxY = 210;
    const boxW = W - M * 2;
    const boxH = 452;
    ctx.save();
    ctx.shadowColor = "rgba(0,0,0,0.5)";
    ctx.shadowBlur = 40;
    ctx.shadowOffsetY = 16;
    ctx.fillStyle = "#06231c";
    roundRect(ctx, boxX, boxY, boxW, boxH, 26);
    ctx.fill();
    ctx.restore();

    ctx.save();
    roundRect(ctx, boxX, boxY, boxW, boxH, 26);
    ctx.clip();
    const ratio = Math.max(boxW / cover.width, boxH / cover.height);
    const dw = cover.width * ratio;
    const dh = cover.height * ratio;
    ctx.drawImage(cover.source, boxX + (boxW - dw) / 2, boxY + (boxH - dh) / 2, dw, dh);
    const shade = ctx.createLinearGradient(0, boxY + boxH * 0.62, 0, boxY + boxH);
    shade.addColorStop(0, "rgba(2,23,17,0)");
    shade.addColorStop(1, "rgba(2,23,17,0.42)");
    ctx.fillStyle = shade;
    ctx.fillRect(boxX, boxY, boxW, boxH);
    ctx.restore();

    ctx.strokeStyle = "rgba(255,218,139,0.22)";
    ctx.lineWidth = 1.4;
    roundRect(ctx, boxX, boxY, boxW, boxH, 26);
    ctx.stroke();

    y = boxY + boxH + 92;
  } else {
    y = bodyTop;
  }

  const endY = paintBody(ctx, { work, startY: y, titleLines, descLines, titleSize, titleLine, descSize, descLine });

  if (QR_Y - 40 - endY >= 340) {
    paintCta(ctx, endY, QR_Y - 40);
  } else {
    paintGuide(ctx, endY, QR_Y - 40);
  }

  await paintQr(ctx, link);
  paintFooter(ctx);

  return canvas.toDataURL("image/png");
}
