import { useLayoutEffect } from "react";
import { Navigate } from "react-router-dom";
import { Header } from "./components/Header";
import { Crest } from "./components/Icon";
import { useNavigation } from "./components/navigation";
import { AuthPanel } from "./components/AuthPanel";
import { Hero, Awards } from "./features/home/Hero";
import { Ceremony } from "./features/home/Ceremony";
import { Hall } from "./features/hall/Hall";
import { FlowPage } from "./features/market/FlowPage";
import { RankPage } from "./features/rank/Rank";
import { MePage } from "./features/me/Me";
import { Market } from "./features/market/Market";
import { WorkDialog } from "./features/works/Work";
import { SubmitPanel } from "./features/works/SubmitPanel";
import { WelcomeGate, WelcomePanel } from "./features/welcome/Welcome";
import { useEntrance } from "./components/motion";

function Panel({ name }: { name: string }) {
  switch (name) {
    // Older bookmarks should still show the event, without querying a work.
    case "rules":
      return null;
    case "ranks":
      return <Navigate replace to="/flow?board=main" />;
    case "flow":
      return <Navigate replace to="/flow" />;
    case "login":
      return <AuthPanel />;
    case "submit":
      return <SubmitPanel />;
    case "welcome":
      return <WelcomePanel />;
    default:
      return <WorkDialog workId={name} />;
  }
}
const titles = {
  home: "2026 Vibe 年度小赏",
  hall: "挂牌大厅",
  flow: "创投流水",
  rank: "年度榜单",
  me: "我的投资",
};
export function EventPage({ page }: { page: keyof typeof titles }) {
  const home = page === "home";
  const { panel } = useNavigation();
  useEntrance();
  useLayoutEffect(() => {
    document.title = titles[page] + " · 百万算力投资人计划";
    window.scrollTo(0, 0);
  }, [page]);
  return (
    <div className={home ? "site landing" : "site"}>
      <Header />
      {home && <Hero />}
      {home && <Ceremony />}
      <main className={home ? "wrap home" : "wrap interior"}>
        {page === "rank" ? (
          <RankPage />
        ) : page === "me" ? (
          <MePage />
        ) : page === "flow" ? (
          <FlowPage />
        ) : (
          <>
            <Market />
            <Hall home={home} />
            {home && <Awards />}
          </>
        )}
      </main>
      <footer>
        <Crest />
        <b>2026 Vibe 年度小赏</b>
        <small>虚拟算力币仅用于本次活动，不可提现或交易</small>
        {import.meta.env.DEV && <small>本地预览</small>}
      </footer>
      {panel && <Panel key={panel} name={panel} />}
      <WelcomeGate />
    </div>
  );
}
