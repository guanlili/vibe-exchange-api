/**
 * 海报本地预览：不打开浏览器也能看到 drawPoster 画出来的图，改版式时先跑它再看。
 *
 * 用法（在 web/ 目录）：
 *   npm i --no-save @napi-rs/canvas
 *   node --experimental-strip-types scripts/preview-poster.mts
 * 产物：/tmp/poster-*.png
 *
 * 说明：@napi-rs/canvas 只用于本地预览，故意不写进 package.json，免得进构建镜像。
 */
import fs from "node:fs";
import { createCanvas, loadImage } from "@napi-rs/canvas";
import { configurePoster, drawPoster, workLink } from "../src/features/works/posterDraw.ts";

configurePoster({
  canvas: () => createCanvas(1080, 1920) as unknown as HTMLCanvasElement,
  image: async (url: string) => {
    const img = await loadImage(url);
    return { width: img.width, height: img.height, source: img as unknown as CanvasImageSource };
  },
});

const origin = "http://115.190.122.24";
const pathname = "/vibe/";

const short = {
  workId: "w-001",
  number: "VIBE-001",
  title: "猫猫驾驶舱",
  author: "阿木",
  category: "AI 游戏",
  description: "让猫咪当你的副驾，用声音驾驶飞船穿过星云。",
  tokendanceTrack: false,
  modelSlug: null,
};

const long = {
  workId: "w-100",
  number: "VIBE-100",
  title: "把一整座城市的公交时刻表画成会呼吸的水墨长卷",
  author: "李知微",
  category: "AI 视觉",
  description:
    "用扩散模型把公交时刻表渲染成水墨长卷，早高峰浓墨、深夜留白，站点的每一次到站都会在画面上留下一笔。支持按城市切换，也可以导出成手机壁纸。",
  tokendanceTrack: true,
  modelSlug: "glm-4.5-air",
};

const save = (name: string, dataUrl: string) => {
  const buf = Buffer.from(dataUrl.split(",")[1], "base64");
  fs.writeFileSync(`/tmp/poster-${name}.png`, buf);
  console.log(`/tmp/poster-${name}.png`, buf.length);
};

save("short", await drawPoster(short, workLink(short.workId, origin, pathname), null));
save("long", await drawPoster(long, workLink(long.workId, origin, pathname), null));

// 造一张封面，验证有封面分支
const cc = createCanvas(1200, 800);
const cx = cc.getContext("2d");
const g = cx.createLinearGradient(0, 0, 1200, 800);
g.addColorStop(0, "#2b6f7a");
g.addColorStop(1, "#c98b3a");
cx.fillStyle = g;
cx.fillRect(0, 0, 1200, 800);
cx.fillStyle = "rgba(255,255,255,0.85)";
cx.beginPath();
cx.arc(600, 400, 160, 0, Math.PI * 2);
cx.fill();
const coverPath = "/tmp/poster-cover-src.png";
fs.writeFileSync(coverPath, cc.toBuffer("image/png"));
const cover = await loadImage(coverPath);
save(
  "cover",
  await drawPoster(short, workLink(short.workId, origin, pathname), {
    width: cover.width,
    height: cover.height,
    source: cover as unknown as CanvasImageSource,
  }),
);
