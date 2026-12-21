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
  const { open, drawn } = useNavigation();
  useEffect(() => {
    ref.current!.showModal();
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
      onClick={(e) => {
        if (e.target !== ref.current) return;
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
