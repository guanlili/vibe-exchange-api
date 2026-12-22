import { useEffect, useRef, useState, type MouseEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  authSession,
  type InvestResult,
  type Work,
} from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Amount } from "../../components/Amount";
import { burst } from "../../components/confetti";
import { playChime } from "../../components/sound";
import { useNavigation } from "../../components/navigation";
import { signIn, useAuth } from "../../components/auth";
import { markInvested } from "./session-invested";
import styles from "./Work.module.css";

export function Invest({ work, back }: { work: Work; back: () => void }) {
  const [amount, setAmount] = useState("100");
  const [comment, setComment] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [result, setResult] = useState<InvestResult | null>(null);
  const cache = useQueryClient();
  const { signedIn } = useAuth();
  const demoMode = import.meta.env.VITE_BROWSER_DEMO === "true";
  const [authBusy, setAuthBusy] = useState(false);
  const [authError, setAuthError] = useState("");
  // 战报只查业务数据；登录态以 auth 会话为唯一事实源
  const report = useQuery({
    queryKey: ["investorReport"],
    queryFn: api.investorReport,
    retry: false,
    enabled: signedIn,
  });
  // 余额：金额校验提示要用（后端也有硬校验，这里只是提前说人话）
  const wallet = useQuery({
    queryKey: ["wallet"],
    queryFn: api.wallet,
    retry: false,
    enabled: signedIn,
  });

  /** 未登录时的原地一键进入：不跳走、不丢已填内容 */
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

  const length = Array.from(comment.replace(/\s/g, "")).length;
  // 注资口径（#108）：1 算力币起、任意整数，不超余额；不再按百元大钞面额取整
  const amountNum = Number(amount);
  const valid = Number.isInteger(amountNum) && amountNum >= 1 && length >= 8;
  const invest = useMutation({
    mutationFn: () => api.invest(work.workId, +amount, comment),
  });

  function submit(e: MouseEvent<HTMLButtonElement>) {
    const box = e.currentTarget.getBoundingClientRect();
    invest.mutate(undefined, {
      onSuccess: (data) => {
        for (const key of [
          ["market"],
          ["feed"],
          ["works"],
          ["rankings", "main"],
          ["investorReport"],
          ["wallet"],
          ["work", work.workId],
        ])
          void cache.invalidateQueries({ queryKey: key });
        markInvested(work.workId);
        setResult(data);
        burst(
          box.x + box.width / 2,
          box.y,
          24,
          e.currentTarget.closest("dialog"),
        );
        void playChime();
      },
    });
  }

  return (
    <Dialog sheet title={result ? "注资成功" : "我要注资"}>
      <p>
        {work.number}　·　{work.title}
      </p>
      {result ? (
        <>
          <h3 className="generated">已投 {amount} 算力币</h3>
          <div className="row">
            <strong>剩余算力币</strong>
            <span>
              <Amount value={result.balance} />
            </span>
          </div>
          <div className="row">
            <strong>已覆盖作品</strong>
            <span>{result.investedWorks} 件</span>
          </div>
          <p>“{comment}”</p>
          <div className="actions">
            <button className="btn alt" onClick={back}>
              返回作品
            </button>
          </div>
        </>
      ) : (
        <form
          className="investment"
          onSubmit={(e) => {
            e.preventDefault();
            if (valid) setConfirm(true);
          }}
        >
          {!signedIn && (
            <div className={styles.invite}>
              <p>
                <b>尚未进入</b>　
                {demoMode
                  ? "进入演示身份即可使用 300 算力币。"
                  : "登录主站后即可参加活动。"}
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
          <label>
            注资金额 · 1 算力币起，不可自投
            <input
              type="number"
              min="1"
              step="1"
              required
              value={amount}
              onChange={(e) => setAmount(e.target.value)}
            />
          </label>
          {signedIn && wallet.data != null && (
            <p className={styles.balanceLine}>
              当前余额 <b>{wallet.data.balance}</b> 算力币
              {Number.isInteger(amountNum) && amountNum > wallet.data.balance
                ? "　·　输入金额已超过余额"
                : ""}
            </p>
          )}
          {amount.trim() !== "" && !Number.isInteger(amountNum) && (
            <p role="alert">注资金额需为整数</p>
          )}
          {amount.trim() !== "" &&
            Number.isInteger(amountNum) &&
            amountNum < 1 && <p role="alert">注资金额至少 1 算力币</p>}
          <label>
            尽调批注 · {length} 字
            <textarea
              placeholder="说说你为什么看好这件作品，至少 8 字"
              rows={3}
              value={comment}
              onChange={(e) => setComment(e.target.value)}
            />
          </label>
          <p>
            余额投完时至少持有 2 件不同作品；12 月 28 日起封榜锁仓，不能改投。
          </p>
          <div className="actions">
            <button type="button" className="btn alt" onClick={back}>
              返回作品
            </button>
            <button disabled={!valid} className="btn">
              核对注资
            </button>
          </div>
        </form>
      )}
      {confirm && !result && (
        <ConfirmLayer
          work={work}
          amount={amount}
          comment={comment}
          pending={invest.isPending}
          error={invest.isError ? invest.error.message : ""}
          showAuth={!signedIn}
          authBusy={authBusy}
          onAuth={() => void oneClick()}
          onClose={() => setConfirm(false)}
          onConfirm={submit}
        />
      )}
    </Dialog>
  );
}

/** 二级确认层：叠在表单面板上方的独立 <dialog>（经典 stacked confirm）。
 * 取消（修改 / × / Esc / 点遮罩）只关这一层，底下表单连同已填内容原样保留；
 * 确认注资成功后才两层一起收（setResult 切到成功视图）。 */
function ConfirmLayer({
  work,
  amount,
  comment,
  pending,
  error,
  showAuth,
  authBusy,
  onAuth,
  onClose,
  onConfirm,
}: {
  work: Work;
  amount: string;
  comment: string;
  pending: boolean;
  error: string;
  showAuth: boolean;
  authBusy: boolean;
  onAuth: () => void;
  onClose: () => void;
  onConfirm: (e: MouseEvent<HTMLButtonElement>) => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    // showModal 把这层放进浏览器顶层堆栈，自动盖在表单面板上方并自带遮罩
    ref.current?.showModal();
  }, []);
  return (
    <dialog
      ref={ref}
      className={"panel " + styles.confirmLayer}
      aria-label="核对注资"
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onClick={(e) => {
        if (e.target === ref.current) onClose();
      }}
    >
      <button className="close" aria-label="关闭" onClick={onClose}>
        ×
      </button>
      <h2>核对注资</h2>
      <p>
        {work.number}　·　{work.title}
      </p>
      <h3 className="generated">{amount} 算力币</h3>
      <p>“{comment}”</p>
      {error && (
        <>
          <p role="alert">提交未成功：{error}</p>
          {showAuth && (
            <div className="actions">
              <button
                type="button"
                className="btn alt"
                disabled={authBusy}
                onClick={onAuth}
              >
                {authBusy ? "进入中…" : "进入演示身份"}
              </button>
            </div>
          )}
        </>
      )}
      <div className="actions">
        <button
          type="button"
          className="btn alt"
          disabled={pending}
          onClick={onClose}
        >
          修改
        </button>
        <button
          type="button"
          className="btn"
          disabled={pending}
          onClick={onConfirm}
        >
          {pending ? "注资中…" : "确认注资"}
        </button>
      </div>
    </dialog>
  );
}
