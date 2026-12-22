import { useCallback, useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, authSession, type Work } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { signIn, useAuth } from "../../components/auth";
import { useNavigation } from "../../components/navigation";
import { useMarket } from "../market/Market";
import { Cover } from "./Work";
import { buildTokenDancePrompt, validAppUrl } from "./tokendance-prompt";
import styles from "./SubmitPanel.module.css";

type Upload = { url: string; name: string } | null;
type Draft = {
  fields: {
    title: string;
    pitch: string;
    category: string;
    tokenPay: boolean;
    tokendanceTrack: boolean;
    appUrl: string;
    modelSlug: string;
  };
  cover: Upload;
  video: Upload;
  demoLink: string;
};

// 草稿在会话内持久：面板因任何原因关闭再打开，写过的内容原样恢复；
// 提交成功后才清空。
let draft: Draft | null = null;

function readAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1] ?? "");
    reader.onerror = () => reject(new Error("读取文件失败"));
    reader.readAsDataURL(file);
  });
}

const COVER_MAX_INPUT = 12 * 1024 * 1024; // 手机直出照片通常 3–8MB，别让用户自己去压
const COVER_MAX_EDGE = 1600;
const COVER_UPLOAD_BYTES = 2.6 * 1024 * 1024; // 后端图片上限 3MB，留点 base64 余量

/** 封面本地预处理：超尺寸/超大就缩到 1600px 长边再传。
 *
 * 早先是「>3MB 直接拒绝」，创作者拿手机拍一张就 4–6MB，等于封面永远传不上去；
 * 而后端上限又不能放宽（匿名图床风险）。折中就是浏览器里先压：
 * PNG/WebP 转 WebP 保留透明，其余转 JPEG，画质 0.86，肉眼看不出差别。 */
async function prepareCover(
  file: File,
): Promise<{ data: string; type: string }> {
  const orig = file.type === "image/jpg" ? "image/jpeg" : file.type;
  if (orig === "image/gif" || file.size <= COVER_UPLOAD_BYTES) {
    return { data: await readAsBase64(file), type: orig };
  }
  const bitmap = await createImageBitmap(file).catch(() => null);
  if (!bitmap) return { data: await readAsBase64(file), type: orig };
  const scale = Math.min(
    1,
    COVER_MAX_EDGE / Math.max(bitmap.width, bitmap.height),
  );
  const width = Math.max(1, Math.round(bitmap.width * scale));
  const height = Math.max(1, Math.round(bitmap.height * scale));
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const g = canvas.getContext("2d");
  if (!g) {
    bitmap.close?.();
    return { data: await readAsBase64(file), type: orig };
  }
  g.drawImage(bitmap, 0, 0, width, height);
  bitmap.close?.();
  const asWebp = orig === "image/png" || orig === "image/webp";
  const mime = asWebp ? "image/webp" : "image/jpeg";
  const blob = await new Promise<Blob | null>((resolve) =>
    canvas.toBlob((b) => resolve(b), mime, 0.86),
  );
  if (!blob) return { data: await readAsBase64(file), type: orig };
  const shrunk = new File([blob], asWebp ? "cover.webp" : "cover.jpg", {
    type: mime,
  });
  return { data: await readAsBase64(shrunk), type: mime };
}

function PromptCopy({ prompt }: { prompt: string }) {
  const [status, setStatus] = useState<
    "idle" | "copying" | "copied" | "manual"
  >("idle");

  async function copy() {
    setStatus("copying");
    try {
      await navigator.clipboard.writeText(prompt);
      setStatus("copied");
    } catch {
      setStatus("manual");
    }
  }

  return (
    <div className={styles.promptCopy}>
      <button
        className="btn alt"
        type="button"
        disabled={!prompt || status === "copying"}
        onClick={copy}
      >
        复制接入提示词
      </button>
      <p role="status">
        {!prompt
          ? "请先填写有效的作品 App URL 和模型 ID。"
          : status === "manual"
            ? "浏览器未允许自动复制，请选中下方提示词手动复制。"
            : status === "copied"
              ? "已复制，粘贴给项目里的 AI 编程助手即可。"
              : "提示词会带上作品地址和模型 ID，无需提供 API Key。"}
      </p>
      {status === "manual" && (
        <textarea
          aria-label="接入提示词"
          readOnly
          rows={6}
          value={prompt}
          onFocus={(e) => e.currentTarget.select()}
        />
      )}
    </div>
  );
}

export function SubmitPanel() {
  const { open } = useNavigation();
  const { signedIn, nickname, userId } = useAuth();
  const cache = useQueryClient();
  const demoMode = import.meta.env.VITE_BROWSER_DEMO === "true";
  const [authBusy, setAuthBusy] = useState(false);
  const [authError, setAuthError] = useState("");
  const market = useMarket();

  /** 未登录时的原地一键进入：不跳走、草稿不丢 */
  async function oneClick() {
    if (authBusy) return;
    setAuthBusy(true);
    setAuthError("");
    try {
      if (!import.meta.env.DEV && !demoMode)
        throw new Error("主站登录接口尚未配置；当前活动登录仅支持本地模拟。");
      const s = await authSession();
      signIn(s.token, s.nickname, s.userId);
      void cache.invalidateQueries({ queryKey: ["investorReport"] });
    } catch (e) {
      setAuthError(e instanceof Error ? e.message : "登录暂不可用");
    } finally {
      setAuthBusy(false);
    }
  }
  const categories = market.data?.categories ?? [];
  const nextNumber =
    "VIBE-" + String((market.data?.listed ?? 128) + 1).padStart(3, "0");

  const [fields, setFields] = useState(
    draft?.fields ?? {
      title: "",
      pitch: "",
      category: "",
      tokenPay: false,
      tokendanceTrack: false,
      appUrl: "",
      modelSlug: "",
    },
  );
  const [cover, setCover] = useState<Upload>(draft?.cover ?? null);
  const [coverBusy, setCoverBusy] = useState(false);
  const [coverError, setCoverError] = useState("");
  const [demoLink, setDemoLink] = useState(draft?.demoLink ?? "");
  const [video, setVideo] = useState<Upload>(draft?.video ?? null);
  const [videoBusy, setVideoBusy] = useState(false);
  const [videoError, setVideoError] = useState("");
  const [done, setDone] = useState<{
    workId: string;
    number: string;
    status: string;
  } | null>(null);
  const coverInput = useRef<HTMLInputElement>(null);
  const videoInput = useRef<HTMLInputElement>(null);
  const set = (patch: Partial<typeof fields>) =>
    setFields((f) => ({ ...f, ...patch }));

  // 每次改动即存草稿：面板因任何原因关闭再打开，内容原样恢复
  useEffect(() => {
    draft = { fields, cover, video, demoLink };
  }, [fields, cover, video, demoLink]);

  // 文件选择器的「取消」：2023-05 起各内核都在 file input 上派发 cancel 事件
  // （MDN Baseline，微信 X5 内核覆盖）——之前没有可靠信号，这就是「改了好几轮
  // 都关不掉」的原因。React 的 InputHTMLAttributes 尚未收录该 prop，走 ref 原生监听。
  // 按甲方口径：取消＝放弃本次挂牌，整个面板关闭；内容在草稿里，重开原样恢复
  const pickerClosed = useCallback(() => open(""), [open]);
  useEffect(() => {
    const inputs = [coverInput.current, videoInput.current];
    for (const el of inputs) el?.addEventListener("cancel", pickerClosed);
    return () => {
      for (const el of inputs) el?.removeEventListener("cancel", pickerClosed);
    };
  }, [pickerClosed]);

  const pitchLength = Array.from(fields.pitch.trim()).length;
  const coverReady = !!cover?.url;
  const demoReady = /^https:\/\/.+/.test(demoLink.trim());
  // 分类只能是活动既有那几类；「其他」也不再让填自定义名，否则库里会混进自造分类
  const category = fields.category;
  const tokenPay = fields.category !== "视频" && fields.tokenPay;
  // 观猹赛道：视频类没有可调用的 AI 交互，后端也会拒；前端直接不给选
  const canTrack = fields.category !== "视频";
  const track = canTrack && fields.tokendanceTrack;
  const appUrl = fields.appUrl.trim();
  const modelSlug = fields.modelSlug.trim();
  const appUrlReady = validAppUrl(appUrl);
  const trackReady = !track || (appUrlReady && modelSlug.length > 0);
  const valid =
    fields.title.trim().length >= 2 &&
    pitchLength >= 8 &&
    categories.includes(fields.category) &&
    coverReady &&
    demoReady &&
    trackReady;

  const previewWork: Work = {
    workId: "preview",
    title: fields.title.trim() || "你的作品",
    category: category || "待选分类",
    description: fields.pitch.trim() || "写一段安利，让投资人一眼心动。",
    author: nickname || "你",
    authorId: userId || "preview-user",
    number: nextNumber,
    status: "listed",
    coverUrl: cover?.url ?? null,
    demoUrl: demoLink,
    videoUrl: video?.url ?? null,
    tokenPay,
    tokendanceTrack: track,
    modelSlug: track ? modelSlug : null,
    avatarUrl: null,
  };

  async function pickCover(file: File | undefined) {
    if (!file) return;
    setCoverError("");
    if (!/image\/(png|jpeg|jpg|webp|gif)/.test(file.type))
      return setCoverError("仅支持 PNG / JPG / WebP / GIF 图片");
    if (file.size > COVER_MAX_INPUT)
      return setCoverError("图片请控制在 12MB 以内（会自动压缩）");
    setCoverBusy(true);
    try {
      const { data, type } = await prepareCover(file);
      const url = await api.uploadAsset(data, type);
      setCover({ url, name: file.name });
    } catch (e) {
      setCoverError(e instanceof Error ? e.message : "上传失败，请重试");
    } finally {
      setCoverBusy(false);
    }
  }

  async function pickVideo(file: File | undefined) {
    if (!file) return;
    setVideoError("");
    if (!/video\/(mp4|webm)/.test(file.type))
      return setVideoError("仅支持 MP4 / WebM 视频");
    if (file.size > 25 * 1024 * 1024)
      return setVideoError("视频请控制在 25MB 以内");
    setVideoBusy(true);
    try {
      const data = await readAsBase64(file);
      const url = await api.uploadAsset(data, file.type);
      setVideo({ url, name: file.name });
    } catch (e) {
      setVideoError(e instanceof Error ? e.message : "上传失败，请重试");
    } finally {
      setVideoBusy(false);
    }
  }

  const submit = useMutation({
    mutationFn: () =>
      api.createWork({
        title: fields.title.trim(),
        description: fields.pitch.trim(),
        category,
        coverUrl: cover!.url,
        demoUrl: demoLink.trim(),
        videoUrl: video?.url ?? null,
        tokenPay,
        tokendanceTrack: track,
        appUrl: track ? appUrl : null,
        modelSlug: track ? modelSlug : null,
      }),
  });

  if (done)
    return (
      <Dialog sheet title="挂牌成功">
        <h3 className="generated">
          {done.number}　{fields.title}
        </h3>
        <p>作品已挂牌，投资人现在就能在挂牌大厅里找到它并注资。</p>
        <div className="actions">
          <button
            className="btn"
            onClick={() => {
              const id = done.workId;
              setDone(null);
              open(id);
            }}
          >
            查看这件作品
          </button>
          <button className="btn alt" onClick={() => open("")}>
            继续逛
          </button>
        </div>
      </Dialog>
    );

  return (
    <Dialog sheet title="我要挂牌" escToClose={false}>
      <section className={styles.preview} aria-label="卡片实时预览">
        <article className="card" style={{ cursor: "default" }}>
          <div
            className={styles.coverPick}
            role="button"
            tabIndex={0}
            aria-label={cover ? "更换封面图" : "上传封面图（必传）"}
            onClick={() => coverInput.current?.click()}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                coverInput.current?.click();
              }
            }}
          >
            {cover?.url ? (
              <Cover work={previewWork} />
            ) : (
              <div className={styles.coverPlaceholder}>
                点击上传封面图
                <br />
                这里就是投资人看到的第一眼
              </div>
            )}
            <span>{nextNumber}</span>
            <i className={styles.coverPickHint}>
              {coverBusy ? "上传中…" : cover ? "更换封面" : "点击上传 · 必传"}
            </i>
          </div>
          {coverError && (
            <p role="alert" className={styles.coverError}>
              {coverError}
            </p>
          )}
          <input
            ref={coverInput}
            type="file"
            accept="image/png,image/jpeg,image/webp,image/gif"
            className={styles.fileHidden}
            hidden
            onChange={(e) => void pickCover(e.target.files?.[0])}
          />
          <div className="desc">
            <div>
              <b className={fields.title ? "" : styles.ghost}>
                {fields.title.trim() || "你的作品名"}
              </b>
              <small className={fields.category ? "" : styles.ghost}>
                {fields.category || "分类"}
              </small>
            </div>
            <p>{previewWork.author}</p>
            <sub>▲ 投资人将看到这张卡片</sub>
          </div>
        </article>
      </section>

      {!signedIn && (
        <div className={styles.invite}>
          <p>
            <b>尚未进入</b>　
            {demoMode
              ? "进入演示身份后可体验挂牌流程。"
              : "登录主站账号后即可挂牌。"}
          </p>
          <button
            type="button"
            className="btn alt"
            disabled={authBusy}
            onClick={() => void oneClick()}
          >
            {authBusy
              ? "处理中…"
              : demoMode || import.meta.env.DEV
                ? "进入演示身份"
                : "登录主站"}
          </button>
          {authError && <p role="alert">{authError}</p>}
        </div>
      )}

      <form
        className="investment"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid && !submit.isPending)
            submit.mutate(undefined, {
              onSuccess: (data) => {
                draft = null;
                for (const key of [["works"], ["market"], ["rankings", "main"]])
                  void cache.invalidateQueries({ queryKey: key });
                setDone(data);
              },
            });
        }}
      >
        <label className={styles.section}>
          <span className={styles.step}>
            1 · 选个分类
            <i>{fields.category ? `✓ ${fields.category}` : "还没选"}</i>
          </span>
          <div className={styles.chips}>
            {categories.map((c) => (
              <button
                type="button"
                key={c}
                aria-pressed={fields.category === c}
                className={fields.category === c ? styles.chipSel : styles.chip}
                onClick={() => set({ category: c })}
              >
                {c}
              </button>
            ))}
          </div>
        </label>

        <label className={styles.section}>
          <span className={styles.step}>2 · 起个响亮的名字</span>
          <input
            required
            minLength={2}
            maxLength={24}
            value={fields.title}
            onChange={(e) => set({ title: e.target.value })}
            placeholder="给作品起个响亮的名字"
          />
        </label>

        <label className={styles.section}>
          <span className={styles.step}>
            3 · 安利一下它
            <i>
              {pitchLength >= 8
                ? "✓ 已经很吸引人了"
                : `已写 ${pitchLength} 字，至少 8 字`}
            </i>
          </span>
          <textarea
            required
            rows={3}
            value={fields.pitch}
            onChange={(e) => set({ pitch: e.target.value })}
            placeholder="像向朋友安利那样介绍它：能做什么、哪里最让人惊喜？"
          />
        </label>

        <div className={styles.section}>
          <span className={styles.step}>
            4 · 让投资人玩到它
            <i>{demoReady ? "✓ 就绪" : "需要填写在线演示地址"}</i>
          </span>
          <input
            type="url"
            required
            value={demoLink}
            onChange={(e) => setDemoLink(e.target.value)}
            placeholder="https:// 你的作品在线演示地址（必填）"
          />
          {video ? (
            <div className={styles.assetDone}>
              <div>
                <p>🎬 {video.name}</p>
                <button type="button" onClick={() => setVideo(null)}>
                  移除视频
                </button>
              </div>
            </div>
          ) : (
            <button
              type="button"
              className={styles.dropzone}
              disabled={videoBusy}
              onClick={() => videoInput.current?.click()}
            >
              {videoBusy ? "上传中…" : "可选：上传视频（MP4 / WebM，25MB 内）"}
            </button>
          )}
          {videoError && <p role="alert">{videoError}</p>}
          <input
            ref={videoInput}
            type="file"
            accept="video/mp4,video/webm"
            className={styles.fileHidden}
            hidden
            onChange={(e) => void pickVideo(e.target.files?.[0])}
          />
        </div>

        <div className={styles.section}>
          <span className={styles.step}>
            5 · 2026 Token 老吃家（可选）
            <i>
              {track
                ? trackReady
                  ? "✓ 参评信息就绪"
                  : "还差地址或模型"
                : "不参评"}
            </i>
          </span>
          {canTrack ? (
            <label className={styles.checkRow}>
              <input
                type="checkbox"
                checked={track}
                onChange={(e) => set({ tokendanceTrack: e.target.checked })}
              />
              <span>这件作品参加 2026 Token 老吃家</span>
            </label>
          ) : (
            <p>
              视频类作品不参评 2026 Token
              老吃家：评奖看的是真实调用量，需要有能玩的 AI 交互。
            </p>
          )}
          {track && (
            <>
              <label>
                作品 App URL
                <input
                  type="url"
                  required
                  value={fields.appUrl}
                  onChange={(e) => set({ appUrl: e.target.value })}
                  placeholder="https://example.com/game"
                />
              </label>
              {appUrl && !appUrlReady ? (
                <p role="alert">
                  请填写完整的 HTTP 或 HTTPS 地址，限 300 个字符，不含
                  #、账号密码或密钥。
                </p>
              ) : (
                <p>
                  观猹按这个地址统计用量。登记后不可修改，请确认路径和末尾斜杠。
                </p>
              )}
              <label>
                固定模型 ID
                <input
                  required
                  maxLength={64}
                  value={fields.modelSlug}
                  onChange={(e) => set({ modelSlug: e.target.value })}
                  placeholder="例如 deepseek-v3.2"
                />
              </label>
              <PromptCopy
                key={JSON.stringify([appUrl, modelSlug])}
                prompt={
                  trackReady ? buildTokenDancePrompt(appUrl, modelSlug) : ""
                }
              />
            </>
          )}
          {canTrack && (
            <label className={styles.checkRow}>
              <input
                type="checkbox"
                checked={tokenPay}
                onChange={(e) => set({ tokenPay: e.target.checked })}
              />
              <span>我的作品已接入 TokenPay（自检）</span>
            </label>
          )}
        </div>

        {submit.isError && (
          <p role="alert">提交未成功：{submit.error.message}</p>
        )}
        <p>收盘复核通过后即算有效挂牌，届时参与年度评选。</p>
        <div className="actions">
          <button type="button" className="btn alt" onClick={() => open("")}>
            返回大厅
          </button>
          <button
            disabled={!signedIn || !valid || submit.isPending}
            className="btn"
          >
            {submit.isPending ? "挂牌中…" : "提交挂牌"}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
