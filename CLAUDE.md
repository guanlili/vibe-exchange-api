## 项目管理（gh-pm，记账硬性规范）

本仓库由人类 + 多个 AI 协作开发，项目管理主账本是 GitHub Project `#30`（gh-pm skill，工具与方法论在本机 ~/gh-pm）。

**硬性纪律：任何 AI 会话完成了一个可交付单元（需求/缺陷/修复/交付线/文档），结束会话前必须完成记账三步。不可跳过、不可"下次一起补"——没记账的工作等于没做。**

记账三步：

1. 当轮 commits 聚类成可交付单元（甲方可感知的主题，一次 commit 不等于一条）；commit 末尾尽量带 issue 号 `(#N)` 自动关联
2. 按模板建 issue（`.github/ISSUE_TEMPLATE/需求.md`：来源/描述/交付物/工时四段，label=类型），关闭之，`gh project item-add 30 --owner "@me" --url <issue url>`
3. 设 5 字段：类型（需求/缺陷/优化/交付线/文档，与 label 同名）、来源（甲方/内部）、工时(h)（AI 评估：人类等价工作量，从宽、宁多勿漏，依据写进 issue）、开始、结束；Status=已完成

**issue 是唯一工作真相源**：字段与任何汇总均为派生视图。已知坑与扩展工具见 ~/gh-pm/SKILL.md。

## 分支与 PR（2026-12-20 起）

主线 `main` 一律走 PR，不直接 push。这条是自己给自己的纪律，不依赖 GitHub 保护规则。

- 分支名 `feat/<短名>` / `fix/<短名>`，一条分支只做一件事，做完就删
- PR 标题带 issue 号：`fix: 观猹 ¥58 放开到全体注册用户 (#13)`，正文写"改了什么/为什么/怎么验"
- 合并前必须全绿：`cd api && pytest`、`cd web && npm run check && npm run build`
- 动了 API schema 必须重生成契约（`api/scripts/export_openapi.py` → `cd web && npm run contract`），契约随 PR 一起进
- 合并用 squash，合并后删源分支；`main` 任何时候都保持"可以直接部署"的状态
- 部署已自动化：合并进 `main` 后，香港生产机 `8.210.107.86` 的 timer 会在一分钟内构建、切版本并做健康检查，失败自动回滚（详见 `deploy/README.md`）。**不要再 rsync + `compose build` 手工推**，那套只用于本地或临时演练
- 改到被 `runtime.patch` 覆盖的文件（`api/app/routers/auth.py`、`api/app/store/sql.py`、`web/src/features/works/Work.tsx`、`AuthPanel.tsx`、`Hero.tsx`、`api/client.ts`、`SubmitPanel.tsx` 等）时，先在本地确认补丁仍能应用；对不上会导致发布被守门逻辑拦下、线上静默停在旧版本

