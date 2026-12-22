# 部署

**生产 = 阿里云香港 `8.210.107.86`（<https://linkgen.cc/vibe/>），合并到 `main` 自动发布。**

火山 BELP 机 `115.190.122.24` 的活动站已于 2026-12-22 退役，只保留归档与数据卷，见文末「历史环境」。

## 生产一览

| 项 | 值 |
| --- | --- |
| 对外入口 | `https://linkgen.cc/vibe/`（`/` → `/vibe/`，`www` 308 到 apex） |
| 机器 | 阿里云香港 ECS，Ubuntu 26.04，2 vCPU / 1.7 GiB / 40G 盘 |
| 运行方式 | 原生 venv + systemd（**不是 docker**：这台内存装不下 db/redis/api/web 四件套） |
| 应用进程 | `linkgen-vibe.service` → uvicorn `127.0.0.1:4317` |
| 入口服务 | 系统 nginx `sites-available/linkgen` + `snippets/linkgen-vibe.conf` |
| 数据库 | 本机 PostgreSQL 18，库 `lgvibe`（`127.0.0.1:5432`） |
| 缓存 | 本机 Redis（`127.0.0.1:6379`） |
| 上传目录 | `/var/lib/linkgen-vibe/media` |
| 环境变量 | `/etc/linkgen-vibe/runtime`（**唯一来源**，仓库里不放 `.env`） |
| 发布 | `linkgen-vibe-publish.timer`，每分钟检查 `main` |
| 备份 | `linkgen-vibe-backup.timer`，每天 04:15 |
| 证书 | certbot `/etc/letsencrypt/live/linkgen.cc`（含 `www`），自动续期 |

## 上线流程

1. 改代码 → PR → 合并进 `main`。
2. 一分钟内 `linkgen-vibe-publish.service` 自动执行 `/usr/local/lib/linkgen-vibe/publish.sh`：

```
git ls-remote main → 取 sha
   │  api/ 与 web/ 两目录的 tree hash 与上次相同 → 直接退出（不动线上）
   ├─ 归档到 releases/<时间>-<sha12>.XXXXXX
   ├─ build.sh：overlay.py 打 SSO 补丁 → prepare.py 生产覆盖（去种子、换依赖源）
   │            → 建 venv → 装 requirements.lock → vite build（VITE_LINKGEN_SSO=true）
   ├─ 切 current 软链 → 重启 linkgen-vibe.service
   └─ 健康检查（/health + /market + 首页与 release 内 index.html 比对）
        失败 → 切回上一版并重启（日志 "Release failed: <sha>"）
```

3. 构建限额：`MemoryMax=890M`、`NODE_OPTIONS=--max-old-space-size=610`、`Nice=10`。实测一次构建约 46 秒、峰值 536M。
4. **不要手工 rsync 或手工改 release 目录**：下一分钟的 timer 会把 `main` 的版本重新拉回来，手工改动会被覆盖。

### 发布前门禁（CI，只检查不部署）

`.github/workflows/ci.yml` 在两个 job 上跑：

| job | 内容 |
| --- | --- |
| `api / pytest` | `pip install -r deploy/requirements.lock`（与生产同一份锁文件）→ `ruff check app tests` → `python -m pytest -q`（Python 3.13） |
| `web / tsc + unit` | `npm ci` → `npm run check`（`tsc --noEmit`）→ `npm test` → `npm run build`（`tsc` 过不代表构建过：CSS 语法、资源路径只在 build 暴露） |

- 触发：`pull_request` 与 `push` 到 `main`。**CI 不部署**，部署仍由香港机的 timer 轮询 `main` 完成。
- `main` 已开分支保护，`api / pytest` 与 `web / tsc + unit` 必须绿才能合并。
- 本地等价跑法：`cd api && .venv/bin/python -m pytest -q`、`cd web && npm run check && npm test`。
- `deploy/requirements.lock` 是既有锁文件的副本，换了生产依赖要同步更新。

### 分享卡片（og meta）

`web/index.html` 里写死了 `og:title` / `og:description` / `og:image` / `twitter:card`，封面图是 `web/public/og-cover.jpg`（1200×630，构建后为 `https://linkgen.cc/vibe/og-cover.jpg`）。

微信 / 飞书抓过卡片后会缓存一段时间，**换图请换文件名**（`og-cover-v2.jpg` 并同步改 meta），不要原地覆盖。改完用 `curl -s https://linkgen.cc/vibe/ | grep og:` 确认线上 HTML 已带新标签。

⚠️ `/vibe/` 是 SPA fallback（`try_files /vibe/index.html`），**根级静态文件必须在 nginx 里单独加精确 location**，否则会被 index.html 吃掉、`og:image` 抓成 `text/html`。现成例子：

```nginx
location = /vibe/og-cover.jpg {
    root /opt/linkgen-vibe/current/public;
    try_files $uri =404;
    add_header Cache-Control "public, max-age=86400" always;
    add_header X-Content-Type-Options nosniff always;
}
```

自检：`curl -sI https://linkgen.cc/vibe/og-cover.jpg | grep -i content-type` 必须是 `image/jpeg`。

## 生产路径

| 路径 | 作用 |
| --- | --- |
| `/opt/linkgen-vibe/releases/<时间>-<sha>` | 每个版本的完整产物（api + web + venv + public） |
| `/opt/linkgen-vibe/current` | 指向当前版本的软链（nginx 与 systemd 都读这里） |
| `/usr/local/lib/linkgen-vibe/` | 发布与构建脚本：`publish.sh`、`build.sh`、`overlay.py`、`prepare.py`、`runtime.patch`、`backup.sh` |
| `/etc/linkgen-vibe/runtime` | 生产环境变量（含 `VIBE_WEB_BASE=https://linkgen.cc/vibe`） |
| `/var/lib/linkgen-vibe/{media,deploy}` | 上传文件；发布状态（`current` / `previous` / `tree`） |
| `/var/backups/linkgen-vibe/` | 每日 `pg_dump -Fc`（含 `media` tar），dump 留 7 天、tar 留 2 天 |
| `/etc/systemd/system/linkgen-vibe*.{service,timer}` | 应用、发布、备份三组单元 |

## SSO 适配补丁 `runtime.patch`

官网把活动站接在 `linkgen.cc` 下，登录态靠一份**本地补丁**改造（`api/app/routers/linkgen.py`、`web/src/components/linkgen.tsx` 等 21 个文件，前端以 `VITE_LINKGEN_SSO=true` 构建）。

`overlay.py` 的判定逻辑决定了它的维护方式：

- 补丁能正向 `git apply` → 正常构建；
- 不能正向、但能反向 apply → 说明上游没动过这些文件，按“已打过”处理；
- 两者都不行 → **`The upstream login flow changed. Review patch before replacing the current release.`**，构建直接失败，线上继续跑旧版本。

也就是说：**只要有人改了被补丁覆盖的文件（`auth.py`、`sql.py`、`Work.tsx`、`AuthPanel.tsx`、`Hero.tsx`、`client.ts`、`SubmitPanel.tsx` 等），发布就会静默停住。** 2026-12-21 19:43 至 12-22 15:23 就是这样停了近 20 小时。

### 重打补丁的流程

> 上游只是**动了 import 顺序 / 格式化**（例如跑了 ruff）时，不必走下面整套：在干净主干上用 `git apply -3 runtime.patch`（三方合并，能容忍上下文位移）→ 确认无冲突 → `git diff HEAD > runtime.new.patch` → 对干净树 `git apply --check`。2026-12-22 跑 ruff 就是这么过的，新旧补丁的 `+/-` 行完全一致，只有上下文行号变了。

```bash
# 1) 在旧补丁的基线提交上重建 SSO 版分支
git worktree add --detach /tmp/sso-base <patch补丁基线sha>
cd /tmp/sso-base && git checkout -b sso-patch && git apply /usr/local/lib/linkgen-vibe/runtime.patch
git add -A && git commit -m "sso integration patch"

# 2) 合并到当前 main，逐处解冲突（保留 SSO 结构，采纳新业务改动）
cd /tmp && git worktree add --detach /tmp/sso-merge <main sha>
cd /tmp/sso-merge && git merge sso-patch

# 3) 生成新补丁并验证四件事
git diff <main sha>..HEAD -- api web > /tmp/runtime.new.patch
grep -c '^diff --git' /tmp/runtime.new.patch          # 文件数应与旧补丁一致（当前 21）
grep -c linkgen_exchange /tmp/runtime.new.patch       # 补丁自检标记 1
grep -c VITE_LINKGEN_SSO /tmp/runtime.new.patch       # 补丁自检标记 1
git apply --check /tmp/runtime.new.patch              # 对干净 main 树能干净应用

# 4) 本地先按生产模式构建一遍
cd web && VITE_LINKGEN_SSO=true npx vite build        # 产物指纹应与上线后一致
```

### 替换到生产

```bash
# 备份旧补丁（保留带日期的副本，回滚要用）
cp -p /usr/local/lib/linkgen-vibe/runtime.patch /usr/local/lib/linkgen-vibe/runtime.patch.bak.$(date +%Y%m%d)

# 用服务器自己的仓库树再验一次，再替换
git -C /var/lib/linkgen-vibe/deploy/repo.git archive <main sha> api web | tar -x -C /tmp/vfy
cd /tmp/vfy && git apply --check /tmp/runtime.new.patch
install -o root -g root -m 644 /tmp/runtime.new.patch /usr/local/lib/linkgen-vibe/runtime.patch

# 手动触发一次发布，盯日志
systemctl start linkgen-vibe-publish.service
journalctl -u linkgen-vibe-publish.service -u 'linkgen-vibe-build*' -f
```

构建成功会打印 `Published <sha>`；失败会自动回滚并打印 `Release failed: <sha>`。

## 日常运维

```bash
# 一屏看健康：接口 + 当前版本 + 服务 + 内存
ssh vibe-prod 'curl -s localhost:4317/health; echo; cat /var/lib/linkgen-vibe/deploy/current; \
  systemctl is-active linkgen-vibe nginx postgresql@18-main redis-server | tr "\n" " "; echo; free -m | sed -n 2p'

# 看发布在干什么（正常应只有一行 Upstream main，然后立刻退出）
ssh vibe-prod 'journalctl -u linkgen-vibe-publish.service -n 20 --no-pager'

# 应用日志
ssh vibe-prod 'journalctl -u linkgen-vibe.service -f'

# 备份是否新鲜
ssh vibe-prod 'ls -lht /var/backups/linkgen-vibe | head -5'

# 最近一次备份的恢复演练（恢复到临时库、比对行数后销毁）
ssh vibe-prod 'pg_restore -l /var/backups/linkgen-vibe/<最新>.dump | head -3'
```

## 生产告警（飞书）

发布、备份失败直接推飞书群，不用人盯 journal。

| 组成 | 位置 |
| --- | --- |
| webhook | `/etc/linkgen-vibe/alert`（root 600，键 `VIBE_ALERT_WEBHOOK`） |
| 发送脚本 | `/usr/local/lib/linkgen-vibe/alert.sh` |
| 触发 | `linkgen-alert@.service` 模板；`linkgen-vibe-publish.service`、`linkgen-vibe-backup.service` 的 drop-in 里 `OnFailure=linkgen-alert@%N.service` |

行为：

- 失败推一条，含单元名、线上版本、失败时间、journal 末三行（已滤掉 `Upstream main` / `Building` 这类常规噪音）
- **同类 30 分钟只推一条**（节流戳在 `/var/lib/linkgen-vibe/deploy/alert-<unit>.last`），避免 timer 每分钟失败就刷屏
- 该单元下一次成功跑完，`ExecStartPost` 发一条「已恢复」并清标记
- 投递以返回体 `code=0` 为准并重试 3 次——HTTP 200 不等于送达；journal 里出现 `alert delivered:` 才算真送到

自检（会往群里发一条，属正常验证）：

```bash
ssh vibe-prod 'systemctl start linkgen-alert@linkgen-vibe-publish.service; \
  journalctl -u linkgen-alert@linkgen-vibe-publish.service -n 5 --no-pager'
```

### 停摆巡检（流水线心率）

失败会告警，但「timer 被停了、一直没跑」本身不产生失败事件，所以另有一条心跳：

| 组成 | 位置 |
| --- | --- |
| 巡检脚本 | `/usr/local/lib/linkgen-vibe/heartbeat.sh`（阈值 `HEARTBEAT_MAX_GAP`，默认 1800 秒） |
| 单元 | `linkgen-vibe-heartbeat.{service,timer}`，每小时一次（`OnBootSec=15min`） |
| 覆盖 | `linkgen-vibe-publish.service`（活动站）+ `linkgen-publish.service`（主站静态） |
| 推送 | `alert.sh --stale <unit> "原因|上次运行"`，与失败告警共用节流戳和标记 `alerted-<unit>` |

- 判据：timer 未 active/enabled，或 `ExecMainExitTimestamp` 距现在超过 30 分钟 → 推「发布流水线停摆」，并说明站点仍在跑、只是新提交不会自动上线。
- 恢复：巡检发现该单元又跑起来了，自动 `alert.sh --recover` 推「已恢复」并清标记。
- 时间戳一律用 `systemctl show --timestamp=unix` 读：`date -d "... CST"` 会把 CST 当美国中部时间，算出负数间隔。

```bash
ssh vibe-prod 'HEARTBEAT_DRY=1 /usr/local/lib/linkgen-vibe/heartbeat.sh'   # 只打印不发
ssh vibe-prod 'HEARTBEAT_MAX_GAP=0 HEARTBEAT_UNITS=linkgen-vibe-publish.service \
  /usr/local/lib/linkgen-vibe/heartbeat.sh'                                # 故意触发一条
```

### 可用性探活

「流水线在跑」不等于「站点活着」：`publish.sh` 判断无变化就直接退出，不做健康检查，站点真挂了也不会触发任何告警。所以另有一条探活：

| 组成 | 位置 |
| --- | --- |
| 脚本 | `/usr/local/lib/linkgen-vibe/probe.sh`（`api/health`、`活动站`、`主站` 三处，失败重试 2 次、间隔 5 秒） |
| 单元 | `linkgen-vibe-probe.{service,timer}`，每 3 分钟一次 |
| 推送 | `alert.sh --down site-availability "<失败明细>"`，与其它告警共用 30 分钟节流戳与 `alerted-site-availability` 标记；恢复后自动补「已恢复」 |

```bash
ssh vibe-prod 'PROBE_DRY=1 PROBE_TRIES=1 PROBE_VIBE_URL=https://linkgen.cc/nope \
  /usr/local/lib/linkgen-vibe/probe.sh'    # 造一次失败但只打印，不发群
```

## 主机加固

2026-12-22 补的一层系统面防护，配置都在机器上，不在仓库里：

| 项 | 现状 |
| --- | --- |
| 防火墙 | `ufw` active，默认拒入；只放 22 / 80 / 443。API 4317、PG 5432、Redis 6379 只监听 `127.0.0.1` |
| 暴力破解 | `fail2ban` 1.1.0，`/etc/fail2ban/jail.local`：`sshd` 10 分钟内 5 次失败封 1 小时，`backend=systemd` |
| SSH | `/etc/ssh/sshd_config.d/85-linkgen-vibe.conf` 里 `PermitRootLogin prohibit-password`（root 只能密钥登录），`PasswordAuthentication no` |
| 日志 | `/etc/systemd/journald.conf` `SystemMaxUse=200M`（此前 70M 且无上限） |
| Redis | `maxmemory 256mb` + `maxmemory-policy volatile-lru`（`CONFIG REWRITE` 已落盘；只淘汰带 TTL 的会话/限流 key，不碰持久数据） |

改动 SSH / ufw 后从另一台机器新开一次连接确认能进，再关旧会话。

## HTTP 层防护（2026-12-22 P0）

安全体检发现的三个 P0 缺口，都落在 nginx 上，配置在机器里、仓库只记口径：

| 项 | 现状 |
| --- | --- |
| HSTS | `add_header Strict-Transport-Security "max-age=31536000" always;` —— 一年，**不带** `includeSubDomains` / `preload`（以后加子域不至于被锁死） |
| 版本隐藏 | `nginx.conf` 改 `server_tokens off`（原为 `build`，响应头会漏 `nginx/1.28.3 (Ubuntu)`） |
| 限流 zone | `http` 区新增：`lgv_api` 10r/s、`lgv_static` 50r/s、`lgv_conn` 连接数；`limit_req_status 429`、`limit_conn_status 429` |

落点与阈值：

| location | 速率闸 | 连接闸 |
| --- | --- | --- |
| `^~ /api/v1/events/` | `lgv_api`，`burst=60 nodelay` | 40 |
| `^~ /vibe/assets/` | `lgv_static`，`burst=200 nodelay` | 60 |
| `^~ /vibe/`（SPA 首页） | `lgv_static`，`burst=40 nodelay` | 30 |
| `^~ /media/` | `lgv_static`，`burst=100 nodelay` | 40 |
| 主站 `location /` | `lgv_static`，`burst=100 nodelay` | 60 |
| `= /vibe/og-cover.jpg` | `lgv_static`，`burst=60 nodelay` | — |
| TokenDance 回调页 | 不限流（外部跳转落点，只加 HSTS） | — |

两点必须记住：

1. **`add_header` 是整块覆盖，不做合并**。任何写了自有 `add_header` 的 `location` 都会丢掉 server 级的 HSTS，所以贴了安全头的 location 必须自己再写一行 HSTS（现有 7 处都已写）。以后新增带 `add_header` 的 location，别忘了这行。
2. **nginx 是粗闸，应用层才是细闸**。`lgv_api` 10r/s ≈ 600/分钟，正好等于应用层 `ip_total` 600/60s；「哪个动作、哪个账号」仍由 `api/app/security/ratelimit.py` 管，后台「限流额度」改的是应用层，不是这一层。

实测（2026-12-22，改完 `nginx -t` + `reload` 后）：

- 单 IP 连打 300 次 `market` → 152 次 200、148 次 429，压制后 1 秒内恢复
- 正常节奏（3 rps）× 10 次全 200；连点 20 次静态、10 并发拉 30 个资源也全 200
- 8 处响应头复核：活动站 / 分享封面 / API / 主站首页都带 HSTS，`server:` 只剩 `nginx`

调整与回滚：改 `rate=` / `burst=` 后 `nginx -t && systemctl reload nginx`；回滚用同目录同名的 `*.bak.<时间戳>-p0` 覆盖回去再 reload。

## 回滚

| 场景 | 做法 |
| --- | --- |
| 代码有 bug | 在 GitHub 上 revert 那个提交并推 `main`，下一分钟自动发回旧版（**不要只改服务器软链，会被 timer 覆盖**） |
| 补丁本身有问题 | `cp runtime.patch.bak.<日期> runtime.patch && systemctl start linkgen-vibe-publish.service` |
| 库有问题 | 用 `/var/backups/linkgen-vibe/*.dump` 恢复；回滚只退程序不退库 |

## 已知短板（待补）

- **备份只有本机一份**：整机故障时数据与备份同归于尽，需要异地副本。
- **单机单点**：没有 CDN 与热备，nginx / PG / API / Redis 全在这一台。

## 历史环境（火山 BELP `115.190.122.24`，2026-12-22 退役）

活动站曾以 docker compose 跑在这台共用机器上（`db` + `redis` + `prestart` + `api` + `web`，只绑 `172.17.0.1:4321` / `8099`，由 esa frontend 容器的 nginx 按域名或裸 IP 反代）。同一台机器现在还跑着 ESA 英语平台、earthworm、charcoal-universe，**不要退这台机器**。

退役时做了：

- `docker compose down`（容器删除，卷 `vibe_pgdata` / `vibe_media` 保留）
- 删除 esa frontend 的 `zz-vibe-domain.conf`、`nginx-extra/vibe-ip.conf` 两条 vhost
- 删除 `vibe-web` / `vibe-api` / `vibe-prestart` 镜像
- 归档到 `/root/vibe-retire-20261222/`：整库 dump、`.env`、代码 tar、两条 vhost 备份

需要临时演练时，`cd /srv/vibe-exchange && docker compose -f compose.yml up -d --build` 即可拉起来（注意漏 `-f compose.yml` 会拉起 `compose.override.yml`，把 80/443 端口改掉，连带这台机器上的其它站点一起挂）。

## 红线

- 生产环境变量只在 `/etc/linkgen-vibe/runtime`，不进仓库；`VIBE_ENV=prod`、`VIBE_ALLOW_DEV_TOKENS=0`、`VIBE_SSO_MOCK=0` 三项必须这样。
- 不要在生产调用 `store.reset()`（会 drop 表）；建表只走 `prestart.py`。
- 前端页面路径是 `/vibe/`，与官网把活动页挂在 `linkgen.cc/vibe/` 的用法一致。
- 改了被 `runtime.patch` 覆盖的文件（`auth.py`、`sql.py`、`Work.tsx` 等），合并前先确认补丁是否需要重打，否则发布会被守门逻辑拦下。
