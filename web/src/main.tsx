import { lazy, Suspense } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createHashRouter, RouterProvider, Navigate } from "react-router-dom";
import { EventPage } from "./EventPage";
import { captureInviteRef } from "./api/invite";
import "./styles/theme.css";
import "./styles/motion.css";

// 后台 2000+ 行、规则页只给少数人看：拆包按需加载，
// 首屏只留活动页要用的代码，手机上少下几十到上百 KB。
const AdminPage = lazy(() =>
  import("./features/admin/Admin").then((m) => ({ default: m.AdminPage })),
);
const RulesPage = lazy(() =>
  import("./features/rules/Rules").then((m) => ({ default: m.RulesPage })),
);

function Pending() {
  return (
    <div
      style={{ padding: "18vh 24px", textAlign: "center", color: "#8a8580" }}
    >
      正在打开…
    </div>
  );
}

// 邀请链接（`/?ref=CODE`）先存下来：注册/一键进入时后端据此给双方发钞
captureInviteRef();

const client = new QueryClient({
  defaultOptions: { queries: { staleTime: 60000, retry: 1 } },
});
const router = createHashRouter([
  { path: "/", element: <EventPage page="home" /> },
  { path: "/hall", element: <EventPage page="hall" /> },
  { path: "/flow", element: <EventPage page="flow" /> },
  // 榜单统一在创投流水的「锁定榜单」tab：旧 /rank 书签直接送过去
  { path: "/rank", element: <Navigate replace to="/flow?board=main" /> },
  { path: "/me", element: <EventPage page="me" /> },
  {
    path: "/rules",
    element: (
      <Suspense fallback={<Pending />}>
        <RulesPage />
      </Suspense>
    ),
  },
  {
    path: "/admin",
    element: (
      <Suspense fallback={<Pending />}>
        <AdminPage />
      </Suspense>
    ),
  },
  { path: "*", element: <Navigate to="/" replace /> },
]);
createRoot(document.getElementById("root")!).render(
  <QueryClientProvider client={client}>
    <RouterProvider router={router} />
  </QueryClientProvider>,
);
