import { useEffect, useState, useRef } from "react";
import { Link, NavLink } from "react-router-dom";
import { Icon } from "./Icon";
import { useNavigation } from "./navigation";
import { useAuth } from "./auth";
export function Header() {
  const [expanded, set] = useState(false);
  const { open, hallUrl } = useNavigation();
  const { signedIn, nickname } = useAuth();
  const ref = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!expanded) return;
    const dismiss = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) set(false);
    };
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape") set(false);
    };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", escape);
    };
  }, [expanded]);
  const active = ({ isActive }: { isActive: boolean }) =>
    isActive ? "on" : "";
  return (
    <header ref={ref}>
      <div className="wrap nav">
        <Link
          viewTransition
          className="brand"
          to="/"
          onClick={() => set(false)}
        >
          <em>LinkGen</em>
        </Link>
        <nav
          className={"links" + (expanded ? " expanded" : "")}
          id="links"
          aria-label="活动导航"
          onClick={() => set(false)}
        >
          <NavLink viewTransition end to="/" className={active}>
            活动首页
          </NavLink>
          <NavLink viewTransition to={hallUrl} className={active}>
            挂牌大厅
          </NavLink>
          <NavLink viewTransition to="/flow?board=main" className={active}>
            年度榜单
          </NavLink>
          <NavLink viewTransition to="/me" className={active}>
            我的投资
          </NavLink>
          <NavLink viewTransition to="/rules" className={active}>
            活动规则
          </NavLink>
        </nav>
        <div className="right">
          <button
            className={signedIn ? "btn alt" : "btn"}
            onClick={() => {
              set(false);
              open("login");
            }}
          >
            {signedIn ? nickname : "登录领币"}
          </button>
          <button
            className="mob"
            aria-label="导航菜单"
            aria-controls="links"
            aria-expanded={expanded}
            onClick={() => set(!expanded)}
          >
            <Icon name="menu" />
          </button>
        </div>
      </div>
    </header>
  );
}
