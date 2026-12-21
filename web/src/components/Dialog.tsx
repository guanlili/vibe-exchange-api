import { useEffect, useRef, type ReactNode } from "react";
import { useNavigation } from "./navigation";

export function Dialog({
  title,
  children,
  sheet = false,
  escToClose = true,
}: {
  title: ReactNode;
  children: ReactNode;
  sheet?: boolean;
  /** 表单面板传 false：里面一填就是几百字，Esc 误触丢草稿的成本太高，只能点 × 关 */
  escToClose?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const lock = useRef<number | null>(null);
  // 按下是否在弹窗内部：字段里按下、拖到弹窗外松开的反向选区，
  // click 会派发到共同祖先（= dialog 元素本身），不加这个标记整块面板会被误关
  const downInside = useRef(false);
  const { open, drawn } = useNavigation();
  useEffect(() => {
    ref.current!.showModal();
  }, []);
  // 反向拖选时指针一旦拖出弹窗边界，浏览器会对滚动容器做激烈的「选中自动滚动」，
  // 实测挂牌面板一次卷走 500+px，字段直接消失在视野里（甲方报的「复制时文字消失」）。
  // 按住左键的拖选期间，指针在弹窗外就把 scrollTop 锁死并逐帧补偿；
  // 松开或拖回弹窗内即恢复自然滚动。弹窗内的正常拖选不受影响。
  useEffect(() => {
    const el = ref.current!;
    const move = (e: MouseEvent) => {
      if (!(e.buttons & 1)) return;
      const r = el.getBoundingClientRect();
      const out =
        e.clientX < r.left ||
        e.clientX > r.right ||
        e.clientY < r.top ||
        e.clientY > r.bottom;
      if (out && lock.current === null) lock.current = el.scrollTop;
      else if (!out && lock.current !== null) lock.current = null;
    };
    const keep = () => {
      if (lock.current !== null && el.scrollTop !== lock.current)
        el.scrollTop = lock.current;
    };
    const up = () => {
      lock.current = null;
    };
    el.addEventListener("mousemove", move);
    el.addEventListener("scroll", keep, { passive: true });
    window.addEventListener("mouseup", up);
    return () => {
      el.removeEventListener("mousemove", move);
      el.removeEventListener("scroll", keep);
      window.removeEventListener("mouseup", up);
    };
  }, []);
  return (
    <dialog
      ref={ref}
      className={"panel" + (sheet ? " sheet" : "") + (drawn ? " shuffled" : "")}
      aria-labelledby="dialogTitle"
      onCancel={(e) => {
        // 一律拦下 <dialog> 的原生关闭：关不关由我们决定
        e.preventDefault();
        // 选文件时系统对话框关掉的 Escape 也会走到这里，表单面板干脆不认 Esc
        if (!escToClose) return;
        open("");
      }}
      onMouseDown={(e) => {
        // 遮罩点击的 target 就是 dialog 元素自身，「内部」只算后代元素
        downInside.current =
          e.target !== ref.current && ref.current!.contains(e.target as Node);
      }}
      onClick={(e) => {
        if (e.target !== ref.current) return;
        if (downInside.current) return; // 拖选越过边界松开的，不算点遮罩
        const r = ref.current!.getBoundingClientRect();
        if (
          e.clientX < r.left ||
          e.clientX > r.right ||
          e.clientY < r.top ||
          e.clientY > r.bottom
        )
          open("");
      }}
    >
      <button className="close" aria-label="关闭" onClick={() => open("")}>
        ×
      </button>
      <h2 id="dialogTitle">{title}</h2>
      {children}
    </dialog>
  );
}
