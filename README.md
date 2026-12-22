# LinkGen · 2026 Vibe 年度小赏（活动工程）

官网 `linkgen.cc` 负责账号与社区，**本仓库是活动站的前后端工程**：投票大厅、百元大钞、榜单与结算，前后端同仓维护。

原型仓库 `samlaying/linkgen-vibe-demo` 的前端已一次性导入 `web/`，之后归本仓维护，不再自动跟随上游（见 `web/PROVENANCE.md`）。

## 目录

| 路径 | 说明 |
| --- | --- |
| `web/` | 前端：React 19 + Vite 8 + TS，HashRouter，页面在 `/vibe/`（`/`、`/hall`、`/flow`、`/rank`、`/me`、`/rules`、`/admin`） |
| `api/` | 后端：Python 3.11+ / FastAPI / Pydantic v2 |
| `contracts/openapi.json` | **契约唯一生成物**：api 产出、web 消费，不要手改 |
| `compose.yml` | 生产/测试环境一键起全栈：postgres + redis + api + web |
| `deploy/` | 部署文档与 vhost 模板（BELP 测试机接入方式） |
| `reference/fastify-spec/` | 早期 TS/Fastify 骨架，只读归档，不参与运行 |
| `scripts/dev.sh` | 一条命令同时起前后端 |

## 跑起来

```bash
# 后端（首次）
cd api && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
# 本地默认内存存储；想用真库就装 postgres 后配 DATABASE_URL（见下）
.venv/bin/python -m uvicorn app.main:app --port 4317 --reload

# 前端（另一终端，首次）
cd web && npm ci && npm run dev      # http://127.0.0.1:4318
```

或者：

```bash
bash scripts/dev.sh
```

前端默认走真实后端（`VITE_BROWSER_DEMO` 不设即为 false），vite 把 `/api/v1/events/` 代理到 `127.0.0.1:4317`。

## 存储：Postgres 为主，SQLite 跑单测，内存只做演示

存储由 `VIBE_STORE` 决定，路由层只认一套访问器方法（`store.get_work / add_balance / set_holding ...`），
底下是哪种实现不影响业务代码：

| `VIBE_STORE` | 实现 | 用途 |
| --- | --- | --- |
| `sql` + `DATABASE_URL=postgresql+psycopg://...` | `SqlStore` | **生产**：Postgres 18，多 worker 共享 |
| `sql` + `DATABASE_URL=sqlite+pysqlite:///:memory:` | `SqlStore` | **单测**：故意走 SQL 路径，把「改了对象忘了落库」挡在测试里 |
| `memory`（不配 `DATABASE_URL` 时的默认） | `MemoryStore` | 本地演示、纯规则实验 |

两条纪律：

1. **不要靠改对象落库**。`account.balance -= 100` 在内存实现里能生效，换数据库就是静默丢失；
   余额/状态/标记一律走 `add_balance / set_work_status / add_flags / bump_reallocations` 这类显式方法。
2. **建表只走 `prestart`**（`api/scripts/prestart.py`：`create_all` + 空库灌种子，幂等）。
   `store.reset()` 会 drop 表，只给单测用，线上永远不调。

限流同理：`RATE_LIMIT_BACKEND=redis` + `REDIS_URL` 才能让多 worker 共享额度，Redis 挂了自动降级为进程内限流。

```bash
# 本地跑一遍真库（可选）
docker run -d --name vibe-pg -p 5432:5432 -e POSTGRES_PASSWORD=vibe -e POSTGRES_USER=vibe -e POSTGRES_DB=vibe postgres:18
export DATABASE_URL=postgresql+psycopg://vibe:vibe@127.0.0.1:5432/vibe VIBE_STORE=sql
cd api && .venv/bin/python scripts/prestart.py && .venv/bin/python -m uvicorn app.main:app --port 4317
```

## 改接口的固定流程

```bash
# 1. 改后端模型 / 路由
vim api/app/schemas.py
# 2. 重新生成契约
cd api && python scripts/export_openapi.py
# 3. 前端重新生成类型
cd ../web && npm run contract
# 4. 前端编译，报错的地方就是契约变更点
npm run check
```

契约只有一个来源。任何一步跳过，前端类型就会和实现漂移。

## 契约兼容的四条硬约束

前后端同仓后最容易踩的坑，都写在这里，改接口前先看一遍：

1. **operationId 必须锁死**。前端代码里写的是 `operations["getWork"]`、`Data<"getMarket">`，FastAPI 默认会生成 `get_work_api_v1_events__eventId__works__workId__get`，对不上就整片类型退化成 `{}`/`unknown`。映射表在 `api/app/main.py` 的 `OPERATION_IDS`，新增路由必须登记，否则 `npm run check` 会炸。
2. **每条成功响应都带 `requestId`**（`Envelope` 自动填，响应头同时回 `X-Request-Id`），日志里同一个 id 可直接搜。
3. **作品状态对内四态、对外三态**：内部 `pending/listed/rejected/halted`，公开视图统一映射成 `pending/listed/paused`（`rejected`、`halted` 都说成 `paused`＝停牌复核中），前端 `Work.tsx` 就是按 `paused` 写的。
4. **前端那份 `schema.d.ts` 才是真实契约**：原型仓库里的 `contract.ts` 与它已经不一致（榜单、奖项结构差得较多），以 `schema.d.ts` 和页面实际取用的字段为准。榜单 `items` 只要 `rank/workId/number/title`，奖项是 `{prize, nickname, work?, detail?}` 的展示行，不是结算内部结构。


## 用户体系：用户是我们的，登录可以是别人的

`event_users.uid` 由我们自己生成，是余额、持仓、投票、评语的唯一主键；主站统一登录只在
`event_user_identities` 里留一条 `linkgen:<主站id> → 我们的 uid` 的绑定。这样做的好处：

- 每次请求认自己的 uid，不必回调主站，主站抖动/换域名不影响活动
- 以后接第二个来源（微信、手机号）只是多一条 identity，不用改业务表
- 用户行为（`event_user_events`）沉淀在我们库里，漏斗/留存/归因自己做

| 接口 | 用途 |
| --- | --- |
| `POST /auth/session` | 前端「一键进入活动」：带旧 token 就续签；`sso` 模式没票就 401，`local`/`both` 模式按设备开本地号（同设备复用，不刷号） |
| `POST /auth/sso` | 主站票据换活动 token；首次自动开号，复访自动认人 |
| `POST /auth/bind` | 已登录用户绑定主站身份；若该身份已有旧号，自动合并（保留当前 uid、余额去重） |
| `POST /auth/register` | 活动内注册（私有化/联调），受 `VIBE_IDENTITY_MODE` 控制 |
| `GET /me` | 资料 + 行为统计，前端「我的」直接用 |
| `GET /admin/users`、`GET /admin/events` | 后台用户列表与行为事件流（做分析用） |

合并规则：持仓/投票/评语/发钞记录全部迁移，`reallocationsUsed` 取较大值，`riskFlags` 取并集，
余额按「两份相加再减一份初始 3 张」——否则「先本地注册、再绑主站」就能白拿两份额度。

## 安全与风控

身份、限流、防小号、审计都已落在仓库里，设计说明见 `../安全与防作弊.md`（同目录资料夹）。

| 环境变量 | 默认 | 作用 |
| --- | --- | --- |
| `VIBE_ENV` | `dev` | 置 `prod` 后强制要求密钥、关闭 dev token |
| `VIBE_SESSION_SECRET` | 无 | token 签名密钥；`prod` 不配直接启动失败 |
| `VIBE_ALLOW_DEV_TOKENS` | 非 prod 为 true | `Bearer dev:<id>` 是否可用；上线必须关 |
| `VIBE_TRUST_PROXY` | `1` | 是否信 `X-Forwarded-For`（nginx 反代时开） |
| `VIBE_REQUIRE_INVITE` | 关 | 开启后注册必须带白名单邀请码 |
| `VIBE_INVITE_CODES` | 空 | 邀请码白名单，逗号分隔 |
| `VIBE_IDENTITY_MODE` | `both` | `sso`=只认主站登录（正式上线用这个）；`local`=只认活动内注册；`both`=都行（联调期） |
| `VIBE_SSO_SECRET` | 空 | 与主站共享的票据验签密钥（生产必配）；验 `v1.<payload>.<sig>` 票 |
| `VIBE_SSO_MOCK` | 非 prod 为 true | 是否接受 `mock:<主站id>:<昵称>` 联调票；生产必须关 |

关键行为：

- 身份是 HMAC 签名 token（12h 过期），不是可以用字符串冒充的 `dev:<id>`
- 投票只标记可疑、不当场拦；命中 `DEVICE_CLUSTER` / `COPY_COMMENT` 等信号进 `GET /admin/risk`，可 `POST /admin/investments/{id}/exclude` 一键剔除（钱退回、票移出榜单）
- 邀请好友发钞：`POST /share/intents` 生成**一次性**邀请链接（每账号只生成一次，第二次回同一链接）→ 好友点 `?ref=<code>` 来注册，`inviteCode`（或 `X-Invite-Code` 头）自动归因，**邀请人与好友各得 3 张**；同号只归因一次、自己邀自己无效、邀请人每天上限 `VIBE_INVITE_DAILY_LIMIT`（默认 20），**只在投票期发奖**。老的 `POST /share/claims` 自领入口已下线（409 `SHARE_CLAIM_RETIRED`）
- 内容安全（`api/app/domain/moderation.py`）：评语、作品名、作品介绍挡三类文本——联系方式导流、刷票/代投黑话、粗俗辱骂，命中即 400 `CONTENT_BLOCKED`；作品名限 40 字、介绍限 800 字
- 限流按动作分类，超限 `429` + `Retry-After`；多 worker 用 `RATE_LIMIT_BACKEND=redis`（compose 已配）
- 后台每个改状态的写操作都进 `GET /admin/audit`；停牌作品从 `current_settlement()` 里被过滤，结算与导出只算 `listed`

## 运营工具：榜单快照、大盘缓存、发奖名单

活动结束后要能「复盘 + 发奖 + 兜底」，这三件都在仓库里：

| 能力 | 实现 | 说明 |
| --- | --- | --- |
| 每日 12:00 榜单快照 | `api/app/domain/snapshot.py` + `event_rank_snapshots` | 服务内 30 秒轮询，投票期/锁仓期一旦过 12:00 就打当天一份；`day` 是主键，多 worker 并发也只落一份 |
| 大厅/榜单 60 秒缓存 | `api/app/cache.py` | 只缓存 `/market`、`/rankings` 这类公开数据；任何成功写请求自动失效，缓存里的 `asOf`/`phase` 每次重打，不会给出旧时间 |
| 发奖名单导出 | `GET /admin/settlement/export` | CSV 带 BOM 可用 Excel 直开；不给 `?totalPool=` 就只出占比（金额列空），给了才按池子折算金额并带合计 |

**改时间窗不用重启**：四个时间点在 env 里给默认值，后台改的值写 `event_settings` 表（键 `window`），
`phase_at()` 每次读进程内 10 秒缓存，所以大盘、榜单、锁仓判断最多 10 秒一起切过去。
四个点必须严格递增（开盘 < 锁仓 < 截止 < 放榜），`reset=true` 一键回落到 env 默认。

后台配套三个接口：`GET /admin/snapshots`（历史索引）、`POST /admin/snapshots?day=YYYY-MM-DD`（漏打手动补）、`GET /admin/settlement/export?totalPool=100000`（发奖清单）。三者都记审计（`snapshot.take`、`settlement.export`）。

| 环境变量 | 默认 | 作用 |
| --- | --- | --- |
| `VIBE_SNAPSHOT_ENABLED` | `1` | 关掉后不启后台快照任务（单测里关） |
| `VIBE_AUTOFUSE` | 开 | `0` 关掉「异动自动停牌」，只保留人工复核（误伤热门作品时运营可立刻止血，不用发版） |
| `VIBE_ADMIN_TTL_HOURS` | `12` | 后台令牌有效期，最短 5 分钟；令牌里签了运营密钥指纹，轮换 `VIBE_ADMIN_SECRET` 立即作废所有旧令牌 |
| `VIBE_SNAPSHOT_HOUR` / `VIBE_SNAPSHOT_MINUTE` | `12` / `0` | 快照时刻（北京时间） |
| `VIBE_CACHE_SECONDS` | `60` | 公开数据缓存秒数，置 `0` 关闭 |

上线前的全链路演练：

```bash
scripts/drill.sh                                        # 投票期：开号→投票→重复投被拦→邀请注册发钞→榜单
VIBE_CLOCK=2026-12-29T13:00:00+08:00 scripts/drill.sh   # 锁仓期：榜单隐藏但仍可投新票
```

它自己起一个临时 SQLite 实例（`var/drill.db`，跑完不清理服务器数据），打的是真实 HTTP，所以验的是路由、鉴权、限流、账面一致性，不是函数返回值。

## 运营后台（`/vibe/#/admin`）

后台**不复用活动账号**：后台账号是独立一张表（`admin_users`），不进榜单、不占投资人额度。
登录有两条路：

1. **邮箱 + 密码**（日常）：超管在「后台账号」页开号，运营各用各的。
2. **运营密钥兜底**（`VIBE_ADMIN_SECRET`）：按超管进入，用来开第一个账号；没配就这条入口彻底关闭（不留默认口令）。

登录本身记审计（`admin.login`），之后每条写操作的操作人是 `admin/李梨` 这种真实身份，多人协作也分得清谁动的手。

### 角色（两档 + 普通用户）

| 角色 | 是谁 | 能干什么 |
| --- | --- | --- |
| 普通用户 | 参赛者 / 投资人 | 投票、投稿、改稿、看自己钱包；进不了后台 |
| 运营 `ops` | 运营同事 | 审核、可疑投票复核、封停/恢复、活动开关与时间窗、播报文案、发奖台账、规则文案、限流额度、审计可看可导 |
| 超级管理员 `owner` | 李梨 | 运营全部 + 改奖池与分配口径 + 导出结算 + 后台账号管理（新增/停用/改角色/重置密码） |

划界理由：奖池与结算口径是对外的钱，只给超管；审计只能看不能删（超管也不行）；
停牌、封号、剔票这类日常动作留给运营，但每一步留痕。

**停用当场生效**：每次请求都会回查账号行，不用等 12 小时令牌过期。最后一个在用的超管不能被降级或停用
（`LAST_OWNER`），防止把自己锁在门外。密码存 scrypt（`scrypt$n$r$p$salt$hash`），只能重置不能找回。

| 页签 | 能做什么 | 背后接口 |
| --- | --- | --- |
| 作品审核 | 待审作品通过/驳回、一键测演示地址可达、评语隐藏/恢复、在架作品停牌 | `POST /admin/works/{id}/review`、`GET /admin/works/{id}/link-check`、`POST /admin/reviews/{id}` |
| 可疑投票 | 看命中风控信号的投票，一键剔除（票退榜、钱退回） | `GET /admin/risk`、`POST /admin/investments/{id}/exclude` |
| 用户与封停 | 全部活动账号（来源/余额/已投票数/挂牌数/风控标记），可按**身份**筛（创作者/投资人/双身份/旁观，按行为派生、不锁能力），一键冻结或解冻；只停继续投票、写评语、投稿，已投的票不动 | `GET /admin/users`（`identity=`）、`POST /admin/users/{accountId}/status` |
| 作品停牌 | 在架作品一键停牌，立刻停止注资、退出榜单与结算（票不退）；复核完恢复回榜 | `GET /admin/works?status=`、`POST /admin/works/{workId}/status` |
| 活动开关 | 读/改交易开关、放榜、今日快讯；**改四个时间点（开盘/锁仓/截止/放榜）+ 发钞参数（初始张数、每日上限、挂牌截止），改完 10 秒内生效、不用重启** | `GET /admin/event`、`PATCH /admin/event`、`GET /admin/window`、`PATCH /admin/window`、`GET /admin/params`、`PATCH /admin/params` |
| 结算与快照 | 结算比例预览、按奖金池下载 CSV、补打/查看每日快照 | `GET /admin/settlement`、`GET /admin/settlement/export`、`GET/POST /admin/snapshots` |
| 发奖台账 | 登记奖项/获奖人/奖品形式/凭证号，标记已发或失败，全部落审计 | `GET /admin/awards`、`POST /admin/awards`、`PATCH /admin/awards/{id}` |
| 播报与评语 | 一键生成午间播报文案（只报作品数与人数，不报票数金额），导出 ≥8 字体验评语做研报 | `GET /admin/broadcast`、`GET /admin/comments/export` |
| 审计流水 | 最近 100 条写操作，可一键导出 CSV（含操作人署名） | `GET /admin/audit`、`GET /admin/audit/export` |
| 后台账号 | **仅超管**：开号、改角色、停用/恢复、重置密码、改邮箱 | `GET\|POST /admin/accounts`、`PATCH /admin/accounts/{id}` |

演示地址探测做了 SSRF 防护：先解析域名，命中回环/内网/链路本地/保留段直接拒绝，再发 HEAD（被 403/405 才退 GET）。
它只是审核**辅助**，不会因为打不开就自动驳回——有些站点会拦机房 IP，最终要人看一眼。

## 上线前加固（已落地）

| 项 | 做法 |
| --- | --- |
| 生产不挂 Swagger | `VIBE_ENV=prod` 时 `/docs` 与 `/openapi.json` 直接 404；临时调试设 `VIBE_DOCS=1` |
| 每日备份 | 服务器 `/etc/cron.d/vibe-backup` 03:40 跑 `scripts/backup-db.sh`，落 `/srv/backups`，保留 7 天 |
| 备份真能恢复 | `scripts/restore-drill.sh`：把最新备份恢复到临时库、逐表比对行数后销毁；2026-12-17 演练通过（17 张表、各表行数一致） |
| 挂了有人知道 | `scripts/watchdog.sh` 每 5 分钟（`/etc/cron.d/vibe-watchdog`）探首页 + API + 备份新鲜度 + 磁盘，异常写 `/var/log/vibe-watchdog.log`；配 `VIBE_ALERT_WEBHOOK` 可推群机器人 |
| 安全响应头 | nginx 两处片段都发 `X-Content-Type-Options` / `X-Frame-Options` / `Referrer-Policy` / `Permissions-Policy` / CSP（放行 `linkgen.cc` 给主站登录脚本），https 另加 HSTS |
| 备份可信 | 脚本数 `CREATE TABLE`（现 17 张，门槛 10）而不是看体积——空库压缩后才 5KB，按体积判会把好备份删掉 |
| 运营账号隔离 | `admin` 不进参与人数、不进未投余额、不进用户列表，否则一份快照的数字就整体偏一格 |
| 前端在 http 裸 IP 可用 | `crypto.randomUUID()` 只在 https/localhost 存在，早先投票直接报 `is not a function`；已改走 `web/src/api/ids.ts` 的 `getRandomValues` 兜底 |
| 真实客户端 IP 能到后端 | 线上是两层 nginx：入口写 `X-Real-IP $remote_addr`，活动站那层如果再用自己的 `$remote_addr` 覆盖，所有请求会变成同一个 IP，按 IP 的开号 20/小时、登录 30/小时会退化成全站共用一个桶（第 21 个真人注册就被挡）。活动站 nginx 已改为透传上游值，只有直连 8099 才回落 |
| 同邮箱登录限流 | 只按 IP 限流挡不住代理池慢慢试密码；登录再加一层「同一邮箱 15 分钟 10 次」，额度进后台 `loginEmail`（换 IP 也绕不过） |
| 开盘前攻击演练 | `scripts/attack.sh`（`PORT=4555 PY=/tmp/vibe-venv/bin/python scripts/attack.sh`）：起一个投票期的临时实例（SQLite + 拨钟 + 放宽挂牌截止），跑 `scripts/attack.py` 的 12 类打法 33 个断言——疯狂开号、换 IP 爆破、自投、清零前只押一件、评语灌水、改投超 3 次、停牌注资、越权访问后台、幂等重放、分享刷单、恶意/超长输入、上传炸弹。2026-12-18 全绿 |
| 上传体积与 base64 对齐 | 口径按活动原型：图片 3MB、视频 25MB。视频走 base64 膨胀 4/3（≈33.4MB），故两处 nginx `client_max_body_size 36m`、应用层中间件 36MB；低于此值会让 10MB 视频直接 413 |
| 边缘限速 | 入口 nginx 对 `/api/` 加 `limit_req`（30 r/s、burst 60，429 兜底），应用层限流之外再挡一层脚本 |
| 媒体不接受 SVG/HTML | 上传按文件头嗅探，只放 PNG/JPG/WebP/GIF/MP4/WebM，落盘按嗅探结果定后缀；`/media` 带 `nosniff`，避免同源存储型 XSS |
| 驳回原因内联输入 | 后台不再用浏览器 `prompt()`（会丢上下文、移动端体验差），改成内联输入 + 常用理由胶囊，原样展示给创作者 |
| 请求头不被中间层吃掉 | `openapi-fetch` 把 `content-type` 写在 Request 自身 headers 上，自定义 fetch 若只合并 `init.headers` 会丢 header（后端收到裸 bytes 就 400）；已按 Request 克隆合并 |

## 原型仓（linkgen-site）只读同步

`Debra2559/linkgen-site` 是原型仓，只用来对「他们的接口口径与数据形态」，不合并代码（两套运行时）。
`bash scripts/prototype-sync.sh` 看有没有新东西，`--ack` 记基线；口径差异写进 `docs/原型仓同步-<日期>.md`。

## 端口与路径

| 项 | 值 |
| --- | --- |
| api | `127.0.0.1:4317` |
| web dev | `127.0.0.1:4318`，base `/vibe/` |
| 生产页面 | `https://linkgen.cc/vibe/` |
| 生产接口 | 同域 `/api/v1/events/{eventId}`，nginx 反代到 4317 |

## 部署

**生产跑在阿里云香港 `8.210.107.86`，原生 venv + systemd，合并到 `main` 后由 timer 自动发布**（构建 → 切 `current` 软链 → 健康检查 → 失败自动回滚）。完整流程、`runtime.patch` 的维护方式、回滚口径见 `deploy/README.md`。

下面的 docker compose 只在本地开发或临时演练时用，**不再是线上方式**：`docker compose up -d --build` 起五个容器：

| 服务 | 说明 |
| --- | --- |
| `db` | `postgres:18`，命名卷 `vibe-pgdata`，healthcheck 后才许 api 起来 |
| `redis` | `redis:7-alpine`，只做限流计数，不持久化 |
| `prestart` | 一次性：建表 + 幂等补列/补索引 + 空库灌种子，成功退出后 api 才启动 |
| `api` | uvicorn `--workers 2`，非 root，512M 上限，发布到 `172.17.0.1:4321` |
| `web` | nginx 托管 `/vibe/` 静态页，同源反代 `/api/` `/media/` 到 api，发布到 `172.17.0.1:8099` |

同源部署的好处：前端不需要 CORS、没有 Cookie 作用域问题，`/media` 上传文件也能直接访问。

历史上曾在火山 BELP 机 `115.190.122.24` 以 compose 跑测试环境（`/srv/vibe-exchange`，域名 `vibe.chali-ai.com`），2026-12-22 退役，容器与镜像已清理、数据卷保留。首次部署、证书、更新与备份的完整步骤见 `deploy/README.md`。

> **加表的更新必须重建 `prestart` 镜像再跑一次**：`prestart` 是独立服务、独立镜像，
> 只 `build api` 不会带过去，`create_all` 也就不会建新表（会表现为运行时报 `relation ... does not exist`）。
> 正确顺序：`docker compose build api prestart web` → `docker compose run --rm prestart` → `up -d api web`。

## 红线

- 生产用 Postgres（`VIBE_STORE=sql`），别在线上跑内存存储：多 worker 各记一份账，重启即清零。
- `store.reset()` 会 drop 表，只在单测里调；线上初始化只走 `prestart`。
- 系统时间必须准，锁仓/截止/放榜全靠它；本地演练用 `VIBE_CLOCK`，生产禁止。
- 公开接口不返回票数、金额、`rejectReason`、`haltedReason`。
- 演示地址只收 http/https；`/media` 是本地盘，上线换 COS/OSS。
- 前端视觉与交互代码来自原型，改动前先确认是否只在本地覆盖，避免无谓重写。
- 生产必须 `VIBE_ENV=prod` + `VIBE_SESSION_SECRET`，且 `VIBE_ALLOW_DEV_TOKENS` 不能是开的——否则任何人都能冒充账号投票。
- `VIBE_ADMIN_SECRET` 只放服务器 `.env`，泄露等于把审核、开关盘、发奖名单一起交出去；轮换后旧后台令牌最多再活 12 小时。

## 待确认（外部拍板，不阻塞主流程）

1. 主站身份校验方式（CloudBase JWT 验签 vs 校验接口；`web_accounts.id` 还是 `users.openid`）——适配层已就位，只差真票源
2. 同一作品能否重复投票（`VIBE_ONCE_PER_WORK`，默认禁止）
3. 奖金总额与发放方式（直充 / 兑换码）、开票口径
4. 是否允许 HTML/ZIP 形态投稿
5. 体验金 ¥128 还是 ¥58
6. 同分排序与并列名次处理
7. 正式域名（暂定 `vibe.chali-ai.com`）与证书追加窗口

## 登录与账号（自建，不依赖主站）

活动账号完全由我们自己管理：邮箱 + 密码，密码 scrypt 加盐哈希，库表 `event_users.email / password_hash`。

| 接口 | 用途 |
|---|---|
| `POST /auth/register` | 邮箱 + 密码注册（`nickname` 选填），首开即发 3 张百元票 |
| `POST /auth/login` | 邮箱 + 密码登录，失败统一回「邮箱或密码不对」，不给枚举空间 |
| `GET /auth/credentials` | 当前账号有没有设密码 |
| `POST /auth/credentials` | 已登录账号补/改邮箱密码（游客号升格成正式账号，uid 与余额不变） |
| `POST /auth/session` | 「先用游客身份逛逛」：按设备开号，之后可随时补邮箱密码 |

- `VIBE_IDENTITY_MODE=local` 时关闭主站票据入口（`POST /auth/sso` 直接 403），正式活动按这个配。
- 密码规则：8–128 位，必须同时有字母和数字；邮箱不区分大小写，唯一索引兜底。
### 开号限流（防批量薅初始票）

每开一个号白送 300 票，光靠「登录 30 次/5 分钟」挡不住脚本，所以单列一层，按 IP / 网段 / 设备三维计数。
额度由后台「规则与限流」统一管（`domain/limits.py`，后台改完 10 秒生效，不用重启），环境变量只作兜底默认：

| 维度 | 邮箱注册 | 游客一键进入 |
|---|---|---|
| 单 IP | `VIBE_SIGNUP_EMAIL_IP`（默认 10/时） | `VIBE_SIGNUP_GUEST_IP`（默认 20/时） |
| 同网段 IPv4 /24 | `VIBE_SIGNUP_EMAIL_NET`（默认 40/时） | `VIBE_SIGNUP_GUEST_NET`（默认 60/时） |
| 单设备 | `VIBE_SIGNUP_EMAIL_DEVICE`（默认 3/时） | `VIBE_SIGNUP_GUEST_DEVICE`（默认 3/时） |

- 窗口 `VIBE_SIGNUP_WINDOW`（默认 3600 秒）；被拦回 429 + `Retry-After`，不会留半开的影子账号。
- 每小时新开号超过 `VIBE_SIGNUP_ALERT_PER_HOUR`（默认 500）只打告警日志，不拦正常用户。
- **IP 只认 `X-Real-IP` / `X-Forwarded-For` 最后一跳**：nginx 用 `$remote_addr` 覆盖写，客户端自己塞的假 IP 无效
  （早期配置是 `$proxy_add_x_forwarded_for`，取第一跳就能被一个请求头绕过全部 IP 额度，已修）。

## 后台可配的额度与文案

活动期间最容易变的两个东西不放代码里，改成后台可配、10 秒生效（`domain/limits.py`、`domain/rulecopy.py`）：

| 配什么 | 在哪改 | 口径 |
|---|---|---|
| 接口限流次数（17 个键：浏览/登录/投票/改投/评语/投稿/上传/分享/后台、同 IP 总闸、开号三维、告警线） | 后台「规则与限流」 | 只调次数，**窗口固定在代码里**（改窗口等于改口径，事后拿审计复盘就对不上） |
| 规则页文案（总纲、防刷说明、时间线、投票规则、判罚标准、结算、隐私） | 后台「规则与限流」 | 只收结构化纯文本，不认 HTML——规则页是公开页，放开富文本等于开注入点 |

- 读接口 `GET /rules/content` 是对外唯一入口，前端拿不到就渲染内置默认文案，规则页不会白屏。
- 写接口 `PATCH /admin/limits`、`GET|PATCH /admin/rules-copy` 都进审计（`limits.config` / `limits.reset` / `rules.config` / `rules.reset`），支持一键回滚默认。
- 踩过的坑：`RedisLimiter.hit` 里 429 用的是 `ApiError` 而只 `except HTTPException`，导致超限被当成「Redis 挂了」降级成每 worker 一份额度——额度等于没生效。已改成 `except (ApiError, HTTPException)`，并加用例守住。

- 主站 `activityTicket` 相关代码保留但默认不走，将来要接只要把 `VIBE_SSO_SECRET` 填上、模式改回 `both`。

## 运营口径备注（原型对齐 / 2026-12-18）

- 投稿分类跟活动原型（`samlaying/linkgen-vibe-demo`）一致：游戏 / 工具 / 视频 / 音频 / 其他；选「其他」时前端另填自定义分类名。
- 要临时加一类（比如「网页」）不用改代码：`.env` 里 `VIBE_CATEGORIES="游戏,工具,视频,音频,网页,其他"`，重启 api 生效。
- 上传：图片 ≤ 3MB、视频 ≤ 25MB（MP4 / WebM）。

## 服务器踩坑：入口 nginx 配置文件是单文件 bind mount

`/srv/english-speaking-assessment/nginx-extra/vibe-ip.conf` 以**单文件**方式挂到 `esa-frontend-1:/etc/nginx/conf.d/zz-vibe-ip.conf`。对这种文件：

- 不能用 `sed -i`（会换 inode，容器里仍读旧文件，表现为改了配置但 `client_max_body_size` 还是老值）。要写就用 `cat 新文件 > 目标文件` 原地覆盖。
- 重建容器**必须带 `-f compose.yml`**：默认会加载 `compose.override.yml`（本地开发配置），把 frontend 的 `ports` 覆盖成只有 5173、并且 build 成 vite dev 目标，结果是 80/443 全部下线。
  正确命令：`docker compose -f compose.yml up -d --no-deps --build --force-recreate frontend`。
- 重启前先确认 `compose.yml` 的 frontend `volumes` 里还有
  `./nginx-extra/vibe-ip.conf:/etc/nginx/conf.d/zz-vibe-ip.conf:ro`。这行被删过一次：
  容器照常起、esa 站点照常 200，但 `/vibe/` 与 `/api/` 会静默落到 `default.conf`
  反代到 esa 后端，表现是 404 `{"detail":"Not Found"}`。`docker exec esa-frontend-1 ls /etc/nginx/conf.d/`
  里看不到 `zz-vibe-ip.conf` 就是这个问题。

## 邮件（Resend）：找回密码验证码

只发事务邮件，不群发——`mail.lilipear.com` 的信誉是所有应用共用的。

- 配置：服务器 `.env` 里 `VIBE_RESEND_API_KEY=re_...`（Resend 后台给本项目单独建的 Key，
  Sending access，域名限定 `mail.lilipear.com`），`VIBE_MAIL_FROM` 不填就用
  `LinkGen 2026 Vibe 年度小赏 <vibe@mail.lilipear.com>`。改完重启 api 容器。
- 没配 Key 也能启动：`/auth/password/forgot` 照常回「已发送」，只是不会真发信；
  后台「邮件通道」页会显示未配置，可以用那里的「发送测试」自查。
- 接口：`POST /auth/password/forgot {email}` → `POST /auth/password/reset {email, code, password}`，
  成功直接回登录态。找回入口在「我的 → 登录」表单的「忘记密码？」。
- 验证码：6 位、15 分钟、一次性、错 5 次作废、只存 sha256(uid+code) 摘要。
- 限流：同一邮箱 1 小时 5 封、同一 IP 1 小时 20 次（后台「规则与限流」可调 `resetEmail`/`resetIp`）。
- 防枚举：邮箱没注册过也回同一句话、不发信。

### Resend 两个坑（2026-12-18 实际踩到）

1. **必须显式带 User-Agent**。urllib 默认的 `Python-urllib/3.x` 会被 Resend 前面的
   Cloudflare 判成爬虫，返回 `403` + `error code: 1010`，看起来像 Key 无效，其实跟 Key 无关；
   `curl` 能通是因为它自带 UA。代码里已固定 `User-Agent: vibe-exchange/1.0`。
2. `.env` 里 `VIBE_MAIL_FROM` 含 `<...>` 时必须加引号：不加的话 Docker 读得进去，
   但 `set -a; . .env` 这种 shell 载入会直接语法报错，排查时会误以为配置没生效。

## 导出与后台性能：2026-12-18 第二轮

- **注册昵称**：注册表单「昵称」选填，不填就随机给一个主题词名字（`竹林观察员` `霓虹投资人`
  `云上小队长`，重名加 2 位编号；词表在 `api/app/domain/nicknames.py`）——**不要改回用邮箱前缀**，
  邮箱前半个地址会印在大厅作者名、作品页、榜单和钱包流水上。游客「一键进入」用同一个生成器。
- **历史昵称回填**：`api/scripts/backfill_nicknames.py` 把老账号的 `投资人3f9a`、邮箱前缀这类
  自动名统一换成主题词名；默认 dry-run，`--apply` 才写库，`--only-auto` 保留用户自己填的名字。
  `admin` 永远不动，主题词名原地不动，跑多少遍都幂等。
- **CSV 公式注入**：昵称、作品名、评语都是用户自己能填的，导出后 Excel/WPS 打开时
  以 `=` `+` `-` `@` 开头的单元格会被当公式执行（DDE 还能拉外部命令）。所有导出统一走
  `_row()`/`_csv_safe()`，命中前缀的字符串前置单引号，保持纯文本。
- **后台用户页 N+1**：原来一人六条 count，300 人就是 1800 次查询。改成
  `store.user_stats_many()` 按 `account_id` 分组一次算完（本地 SQLite 300 人 85ms → 2ms）。
  列表与导出共用 `_collect_users()`，口径不会分叉。
- **删运营密钥会锁死后台**：`adm_kid` 校验原写法是「密钥为空 → 令牌一律失效」，
  于是按「有账号了就不用密钥」删掉 `VIBE_ADMIN_SECRET` 重启后，超管账号也全 403。
  现在密钥为空只关闭 `/admin/session` 兜底登录。

## 并发与令牌：2026-12-18 修掉的四类问题

上线前做了一轮代码审计，下面几条是「平时测不出来、开盘人多才会咬人」的问题，已修并有单测覆盖
（`api/tests/test_atomic_money.py`）。

1. **余额可能被投成负数造票**。原写法是「读余额 → 判断 → 写回」，两次并发注资（双击、
   网络重试）读到同一个余额都能通过校验，后一笔把余额压到 0，持仓却记了两笔。
   现在改成条件扣款 `store.try_spend()`：`UPDATE ... WHERE balance >= amount`，
   判断和扣减在一条语句里，扣不动就返回 400 `INSUFFICIENT_BALANCE`。
2. **改投可能重复退款**。撤出持仓也是先读后写，两次并发改投会把同一份持仓撤两遍，
   余额凭空变多。现在走 `store.try_take_holding()`，持仓不够直接拒。
   转入侧用 `store.add_holding()` 让数据库做加法，避免读改写丢一笔。
3. **分享凭证可能核销两次**。`redeem_share_intent` 改成条件更新
   （`WHERE used_at IS NULL AND expires_at > now`），只有抢占成功的那次发钞。
4. **改密码不吊销旧会话**。令牌是无状态的，之前改了密码，别人手里的旧令牌还能用到过期。
   现在签发时把「当前密码哈希的摘要」写进 payload 的 `pwd` 声明，每次请求比对；
   改密码后旧令牌立刻 401 `NEED_LOGIN`。没有密码的纯 SSO 账号不签也不校验。
   副作用：这次升级后**所有已发出的用户令牌都需要重新登录**（后台令牌不受影响）。

另外把后台页与规则页改成按需加载（`React.lazy`），首屏 JS 从 475KB 降到 427KB。

### 2026-12-18 第四轮：账目口径审计（开盘前的「钱和票不能算错」）

按「所有和钱有关的地方都不许出错」逐模块对了一遍 `domain/`、`routers/` 与两套 store，
修掉 5 个真问题，并补了 API 级与线上两层体检：

1. **剔除投票会重复退款（凭空造钱）**。投 A 200 → 改投 100 到 B → 剔除 A 那张票，原来按
   投资原额 200 全退，而 A 上只剩 100，用户总资产从 300 变 400。现在只退 `min(投资额, 当前持仓)`，
   流水 delta 记实退金额，memo 注明「其中 N 元已改投他处，不重复退」。
2. **分享核销并发可刷额度**。原「查今天领了几张 → 插记录 → 加余额 → 写流水」是四个事务，
   连点能同时通过上限判断把每日 +3 张刷成 +4；中途失败还会留下「claim 记了、钱没到」。
   新增 `store.claim_share_atomic()`：锁账号行，计数/记录/加钱/流水一个事务做完。
3. **结算导出的分位尾差**。逐行 `round(share*pool, 2)` 时三行 1/3 分 1 万元只得 9999.99。
   新增 `domain/settlement.py::split_amounts()`（最大余数法），导出的「合计」取实际写出金额之和，
   并在发不满时补一行「未分配」，让「应发 + 未发 = 总池」在表里直接对得上。
4. **合并账号的重复额度静默残留**。两账号各领 300 后都投成持仓时，`max(0, …)` 截断会让
   重复的 300 元留在持仓里没人发现。现在算 `shortfall`，>0 时给合并后账号打
   `MERGE_DUP_SHORTFALL` 风控标记交人工复核，不擅自改写用户的持仓。
5. **文案与计算口径对不上**。公示页「占创作者奖金池 25%」实为占总池；规则页「按有效票占比分」
   实为按当前持仓分，且改投不写评语。三处全部按代码实际口径改写。

体检两层：`api/tests/test_money_invariants.py`（8 例，含接口级「注资→改投→剔除后总资产仍 300」），
以及 `scripts/audit-books.sql` / `scripts/audit-books-alert.sh`——后者把五条守恒（余额=流水、
持仓=该作品进出流水、无来源持仓、负数或非整百、重复登录即领）压成一个 UNION，服务器
`/etc/cron.d/vibe-audit` 每天 09:10 跑，0 行才算健康，有问题写 `/var/log/vibe-audit.log` 并按
`VIBE_ALERT_WEBHOOK` 推群。

### 2026-12-18 第三轮：把上面两条「值得排期」的直接做掉

1. **注资改成单事务**。原先是 `try_spend`（条件扣款）→ `add_ledger` → `add_investment` 三次
   独立提交，扣款成功但写票失败就会「扣了钱、没持仓」，这类账人工对不回来。现在统一走
   `store.invest_atomic()`：扣余额、写投票、加持仓、记流水（+ 动态）在一个 `db_session` 里，
   中途任何一步失败整笔回滚；余额不足直接返回 `None`，接口照旧报 `INSUFFICIENT_BALANCE`。
   幂等键撞唯一约束时抛 409 并回滚，不会出现「扣了一半」。
   注：风控信号 `assess_invest()` 挪到落账之前算——它只看这笔之前的历史，不能把自己算进去。
   单测 `api/tests/test_identity_and_invest_tx.py` 用重复幂等键验证了回滚。
2. **首页大图压缩**。`hero.webp` 600KB → 178KB、`hall.webp` 555KB → 191KB（2062/2172 宽统一缩到
   1400 宽、WebP q72）。视觉稿不动，只换编码；手机上 1400 宽已经超过 2x 显示所需。
3. **登录身份模式后台可配**。`VIBE_IDENTITY_MODE` 原来只能改 `.env` 重启，开盘当天主站票据抖了
   运营自己救不了。现在 `app/domain/identity.py` 存设置表 + 10 秒缓存，后台「活动开关」页有
   三个按钮（两条路都开 / 只认活动内注册 / 只认主站登录），只有超管能切，每次切换写审计
   `identity.update`。切到「只认主站」时若 `VIBE_SSO_SECRET` 没配会直接拒绝，避免把所有人挡在门外。
   已签发的令牌不受影响，不会因为切模式让在线用户掉线。
4. **媒体文件进备份**。投稿封面/演示视频在 Docker 命名卷 `media` 里，原先只备份了库：恢复回来
   是一堆指向 `/media/<uuid>` 的地址，文件却没了。现在 `scripts/backup-db.sh` 同时打
   `vibe-media-<时间>.tar.gz`（卷内文件数与包内文件数必须一致，否则报错退出），保留 7 天；
   `scripts/watchdog.sh` 在媒体卷非空时检查媒体包新鲜度（26 小时），空卷不误报。

## 观猹（TokenPay）专项奖：作品字段与登记口径（2026-12-19）

合作方观猹按 **App URL 完整字符串**归集调用消耗，所以「地址」在本系统里是一等公民，不是备注。

| 字段 | 位置 | 说明 |
| --- | --- | --- |
| `tokendanceTrack` | `event_works.tokendance_track` | 是否参评观猹专项奖；默认 false，非参评作品对外不出现任何观猹字样 |
| `appUrl` | `event_works.app_url` | 作品归因地址，**仅后台可见**，部分唯一索引保证一址一作 |
| `modelSlug` | `event_works.model_slug` | 作品写死的模型名，详情页展示给玩家做预期管理 |
| `tokenPay` | 已有字段 | 「已接入 TokenPay」自检勾选，仅作运营参考，不参与校验 |

校验口径（`api/app/domain/rules.py` + `api/app/routers/works.py`）：

- 参评必填 `appUrl` 与模型；地址必须 http(s)、不带账号密码、不带 `#` 片段（带 `#` 用户复制时极易丢一段，统计会对不上）
- 同一 `appUrl` 不能登记第二件作品 → `APP_URL_TAKEN`；登记后改地址 → `APP_URL_LOCKED`，模型名可改
- 视频类作品不得参评（没有可调用的 AI 交互）→ `TOKENDANCE_VIDEO`
- 退出赛道自动清空地址与模型，避免留下「未参评却有归因地址」的脏数据

创作者接入提示词见 `docs/tokendance-接入提示词.md`，规则页「观猹专项奖」小节可在后台逐条改。

**¥58 领取条件（2026-12-20 口径，别再加门槛）**：注册账号 + 绑定一把有效的观猹 Key 就能领，**不要求提交观猹赛道作品**，观众也领；钱兑进用户自己的观猹账户，所以「有 Key」是物理前提而不是资格限制。绑定时 `_auto_claim` 自动兑一枚，失败只记审计、不影响绑定，手动 `/tokendance/claim` 兜底。`api/tests/test_tokendance_simple.py::test_bind_auto_claim_does_not_require_a_work` 是这条口径的哨兵（早期 `_auto_claim` 真要求过赛道作品，老测试又没导码，门槛复辟没有任何测试会红）。
