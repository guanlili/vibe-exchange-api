# 部署（火山 BELP 测试机 115.190.122.24）

单 compose 起全栈：`db(postgres:18)` + `redis` + `prestart`（建表灌种子）+ `api`（uvicorn 2 worker）+ `web`（nginx 静态站 + 同源反代）。只发布到 docker0（`172.17.0.1:4321` / `172.17.0.1:8099`），对外由 esa frontend 容器的 nginx 按域名反代——与这台机器上 belp / earthworm / kitchen 保持同一套接入方式。当前对外入口是裸 IP **http://115.190.122.24/vibe/**（见「IP 直连」一节），域名版 vhost 已备好、等 DNS 与证书。

## 目录与端口

| 位置 | 内容 |
| --- | --- |
| `/srv/vibe-exchange` | 本仓库部署副本（`.env` 只存在服务器上，不进仓库） |
| `172.17.0.1:8099` | web：`/vibe/` 静态页 + `/api/` `/media/` 反代到 api |
| `172.17.0.1:4321` | api：`/health`、`/docs`，仅排障用 |
| `vibe-pgdata` / `vibe-media` | 命名卷：数据库、上传文件 |

## 首次部署

```bash
# 1) 同步代码（在本地仓库根）
rsync -az --delete \
  --exclude .git --exclude node_modules --exclude web/dist --exclude var --exclude .env \
  ./ volc-belp:/srv/vibe-exchange/

# 2) 服务器上准备环境变量
ssh volc-belp
cd /srv/vibe-exchange
cp .env.example .env
sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$(openssl rand -hex 16)/" .env
sed -i "s/^VIBE_SESSION_SECRET=.*/VIBE_SESSION_SECRET=$(openssl rand -hex 32)/" .env

# 3) 构建并起服务
docker compose up -d --build
docker compose ps

# 4) 自检（不经过外层 nginx）
curl -s http://172.17.0.1:4321/health
curl -sI http://172.17.0.1:8099/vibe/ | head -3
curl -s http://172.17.0.1:8099/api/v1/events/vibe-2026/market | head -c 200
```

## IP 直连（当前采用，DNS 未就绪前的验收入口）

域名/证书暂时不推，先用裸 IP 验收：**http://115.190.122.24/vibe/**

做法是给共用 nginx 加一块只认裸 IP Host 的 vhost，其余域名站点不受影响：

```bash
cd /srv/english-speaking-assessment
cp /srv/vibe-exchange/deploy/nginx-extra/vibe-ip.conf nginx-extra/
# 挂载写进 compose.yml（2026-12-17 起已加固）：改完只需重建 frontend，配置跟着容器走
grep -n "vibe-ip.conf" compose.yml   # 应看到 ../zz-vibe-ip.conf:ro 的 bind mount
docker compose -f compose.yml up -d frontend
docker compose -f compose.yml exec -T frontend nginx -t
curl -sI http://115.190.122.24/vibe/ | head -3
```

要点：

- web 容器仍只绑 `172.17.0.1:8099`，**不要**为了 IP 直连把端口开到 `0.0.0.0`——这台机器的 ufw 只放 22/80/443，云安全组也只放这几个，开 8099 是对外不通的。
- **必须带 `-f compose.yml`**：同目录有 `compose.override.yml`（本地开发用，frontend 端口改成 5173、backend 加 `--reload`），漏了 `-f compose.yml` 会把 80/443 卸掉，整台机器的站点一起挂。
- 2026-12-17 踩过一次：原来只 `docker cp` 配置文件，esa frontend 被重建后 IP 入口消失，`/vibe/` 掉到 esa 的 301→https。已改成 compose bind mount（`./nginx-extra/vibe-ip.conf:/etc/nginx/conf.d/zz-vibe-ip.conf:ro`），重建不再丢。
- 以后 DNS 就绪，直接把 `vibe.conf` 换成域名版，IP 那块可以留着当兜底排障入口。

## 正式域名 vibe.linkgen.cc（2026-12-22 已上线）

线上入口：**https://vibe.linkgen.cc/vibe/**（`/` 302 到 `/vibe/`，http 全量 301 到 https）。
和裸 IP 入口并存：`zz-vibe-ip.conf` 认裸 IP Host，`zz-vibe-domain.conf` 认域名，互不影响；
两者都反代 `host.docker.internal:8099`（web 容器，内部再转 `/api/` → api:8000）。

1. **DNS**：`vibe.linkgen.cc` A → `115.190.122.24`（linkgen.cc 侧解析，不经 chali-ai.com）。

2. **证书**：不复用 `ssl/chali-sub/`（那是 chali-ai.com 的共用多域名证书，跨注册域塞进去风险大），
   单独用 esa-acme 容器的 acme.sh 签一张：

```bash
ssh volc-belp
mkdir -p /srv/english-speaking-assessment/ssl/vibe-linkgen
# 先有只监听 80 的 vhost（含 /.well-known/acme-challenge → /var/www/acme），否则 HTTP-01 验不过
docker exec esa-acme-1 /acmebin/acme.sh --issue -d vibe.linkgen.cc -w /acme-webroot --server letsencrypt
# 注意：--keylength ec-256 会被 acme.sh 拒（要求 ec-384），用默认参数即可
docker exec esa-acme-1 /acmebin/acme.sh --install-cert -d vibe.linkgen.cc --ecc \
  --key-file /ssl/vibe-linkgen/privkey.pem \
  --fullchain-file /ssl/vibe-linkgen/fullchain.pem \
  --reloadcmd "touch /ssl/vibe-linkgen/.reload-pending"
```

3. **挂 vhost + 续期重载**：

```bash
cp /srv/vibe-exchange/deploy/nginx-extra/vibe-domain.conf /srv/english-speaking-assessment/nginx-extra/
docker cp /srv/english-speaking-assessment/nginx-extra/vibe-domain.conf esa-frontend-1:/etc/nginx/conf.d/zz-vibe-domain.conf
docker exec esa-frontend-1 nginx -t && docker exec esa-frontend-1 nginx -s reload

# acme 容器里没有 docker CLI，续期只写标记文件，由宿主机 cron 消费
cp /srv/vibe-exchange/deploy/nginx-extra/vibe-domain-reload.sh /opt/vibe-domain-tls/reload.sh && chmod +x /opt/vibe-domain-tls/reload.sh
cp /srv/vibe-exchange/deploy/cron/vibe-domain-reload /etc/cron.d/vibe-domain-reload
```

4. **应用侧域名**：`.env` 里 `VIBE_WEB_BASE=https://vibe.linkgen.cc/vibe`（邀请链接、海报二维码、分享文案都取这个值），
   改完 `docker compose -f compose.yml up -d --no-deps api`。

5. 验证：`curl -sI https://vibe.linkgen.cc/vibe/`（应 200，证书 CN=vibe.linkgen.cc），
   `curl -s https://vibe.linkgen.cc/api/v1/events/vibe-2026/market`（应 200 JSON），
   再看一眼 `https://belp.chali-ai.com/` 仍 200（共用 nginx 别改坏）。

## 域名接入（需要改共用 nginx，选窗口操作）

前置两件事，缺一不可：

1. **DNS**：在 `chali-ai.com` 加 A 记录 `vibe` → `115.190.122.24`。
2. **证书**：现有 `ssl/chali-sub/` 是 belp/english/kitchen/charcoal 共用的多域名证书，新增域名要追加进同一条（`--expand`），否则浏览器名称不匹配：

```bash
cd /srv/english-speaking-assessment
docker compose run --rm --entrypoint sh acme   # 或宿主机 certbot，看当时签发方式
certbot certonly --webroot -w /var/www/acme \
  -d belp.chali-ai.com -d english.chali-ai.com -d kitchen.chali-ai.com \
  -d charcoal.chali-ai.com -d vibe.chali-ai.com --expand
# 证书产物按既有 deploy hook 交接进 ./ssl/chali-sub/
```

3. **挂 vhost**（会短暂重启 frontend，belp/english/kitchen 有几秒 502）：

```bash
cd /srv/english-speaking-assessment
# 确认 compose.yml 的 frontend.volumes 里已有 ./nginx-extra:/etc/nginx/conf.d/nginx-extra:ro
cp /srv/vibe-exchange/deploy/nginx-extra/vibe.conf nginx-extra/
# 若挂载是按文件逐个挂的，需要在 compose.yml 里补一行 zz-vibe.conf 映射
docker compose exec frontend nginx -t
docker compose up -d frontend
```

4. 验证：`curl -sI https://vibe.chali-ai.com/vibe/`、`curl -s https://vibe.chali-ai.com/api/v1/events/vibe-2026/market | head -c 200`。

## 日常更新

```bash
rsync -az --delete --exclude .git --exclude node_modules --exclude web/dist --exclude var --exclude .env ./ volc-belp:/srv/vibe-exchange/
ssh volc-belp 'cd /srv/vibe-exchange && docker compose up -d --build && docker compose ps'
```

只改后端时 `docker compose up -d --build api`；只改前端 `docker compose up -d --build web`。

新增表（如 `event_rank_snapshots`）不用手工建：`prestart` 每次起来都跑 `create_all`，幂等补建。
但 `prestart` 是独立服务，`up -d --build api` 之外记得带上它：

```bash
ssh volc-belp 'cd /srv/vibe-exchange && docker compose up -d --build prestart api'
```

快照任务随 api 启动，看它有没有干活：

```bash
ssh volc-belp 'cd /srv/vibe-exchange && docker compose logs api | grep -i snapshot'
ssh volc-belp 'cd /srv/vibe-exchange && docker compose exec -T db psql -U vibe -d vibe -c "select day, phase, taken_at from event_rank_snapshots order by day desc limit 5"'
```

两个 worker 各跑一个循环，但 `day` 是主键、写入口幂等，最终只会有一份；查库看到两个不同 `taken_at` 才算异常。

发奖名单在后台直接下，给不给池子决定出不出金额：

```bash
curl -s -OJ 'http://172.17.0.1:4321/api/v1/events/vibe-2026/admin/settlement/export?totalPool=1000000' \
  -H "Authorization: Bearer <admin token>"
```

## 备份与恢复

```bash
# 备份（库 + 上传），放 /srv/backups
ssh volc-belp 'cd /srv/vibe-exchange && docker compose exec -T db pg_dump -U vibe vibe | gzip > /srv/backups/vibe-$(date +%F-%H%M).sql.gz'

# 恢复
ssh volc-belp 'cd /srv/vibe-exchange && gunzip -c /srv/backups/vibe-XXXX.sql.gz | docker compose exec -T db psql -U vibe vibe'

# 恢复演练（推荐发布前跑一次）：恢复到临时库、逐表比对行数后自动销毁，不动线上库
ssh volc-belp 'cd /srv/vibe-exchange && bash scripts/restore-drill.sh'
```

## 看门狗与压测

```bash
# 探活（首页 / API / 备份新鲜度 / 磁盘），异常写 /var/log/vibe-watchdog.log
ssh volc-belp 'cd /srv/vibe-exchange && bash scripts/watchdog.sh'
# 每 5 分钟跑一次（已装）
#   /etc/cron.d/vibe-watchdog: */5 * * * * root cd /srv/vibe-exchange && bash scripts/watchdog.sh
# 想在群里收到告警，就在 .env 里加 VIBE_ALERT_WEBHOOK=<飞书/钉钉机器人地址>

# 写压测：别打线上，起一个指向临时库的实例再打
#   1) 建库 vibe_loadtest + prestart 灌种子
#   2) docker run -d --name vibe-lt --network vibe_default --env-file .env \
#        -e VIBE_STORE=sql -e VIBE_CLOCK=2026-12-22T10:00:00+08:00 -e VIBE_ENV=dev \
#        -e VIBE_ALLOW_DEV_TOKENS=1 -e VIBE_SNAPSHOT_ENABLED=0 -e VIBE_AUTOFUSE=0 \
#        -e RATE_LIMIT_BACKEND=memory vibe-api:latest
#   3) python scripts/loadtest.py --base http://<容器IP>:8000/api/v1/events/vibe-2026
#   压测会核对余额、流水条数，账不平就是非零退出
```

2026-12-17 实测（同一台 BELP，2 worker，临时库）：120 用户 ×3 票、并发 40 → 480 写请求全 200，p95 0.87s；240 用户 ×3 票、并发 60 → 960 写请求全 200，p95 3.2s。
结论：功能与账务在并发下正确，但**写吞吐随并发明显掉档**，瓶颈在投票事务里的多次往返，峰值前要继续优化（见 README「待确认」）。

## 红线

- `.env` 只在服务器上，别进仓库；`VIBE_ALLOW_DEV_TOKENS=0`、`VIBE_SSO_MOCK=0`、`VIBE_ENV=prod` 三项生产必须这样。
- 不要在生产调用 `store.reset()`（会 drop 表）；初始化只走 `prestart`。
- `RATE_LIMIT_BACKEND=redis` 才能让 2 个 worker 共享限流额度；改回内存等于额度翻倍。
- 前端页面路径是 `/vibe/`，与官网把活动页挂在 `linkgen.cc/vibe/` 的用法一致；正式接入官网时域名与 Cookie 作用域要复核。
