#!/usr/bin/env bash
# 每日备份活动库（vibe）+ 上传的封面/演示视频到 /srv/backups，保留 7 天。
#
# 为什么不用 pg_dump 直连：库只在 compose 网络里，宿主机没有 5432 端口，
# 所以走 `docker compose exec -T db pg_dump`。管道出错必须能被 set -o pipefail 抓到，
# 否则会生成一个 0 字节的 .gz 还显示成功——这种备份在真出事时等于没有。
set -euo pipefail

cd "$(dirname "$0")/.."
BACKUP_DIR="${BACKUP_DIR:-/srv/backups}"
KEEP_DAYS="${KEEP_DAYS:-7}"
MIN_TABLES="${MIN_TABLES:-10}"

mkdir -p "$BACKUP_DIR"
stamp="$(date +%F-%H%M%S)"
target="$BACKUP_DIR/vibe-$stamp.sql.gz"

set -o pipefail
docker compose exec -T db pg_dump -U vibe -d vibe --no-owner --no-privileges | gzip >"$target"

# 体积不能当健康指标（活动没开始时库里只有 12 件种子，压缩后才 5KB），
# 所以数「建表语句」：正常应该有 17 张表（门槛取 10，留出加表/迁移期的余量）。少一张就说明这次 dump 是残的。
size=$(wc -c <"$target" | tr -d ' ')
tables=$(zcat "$target" | grep -c "^CREATE TABLE" || true)
if [ "$size" -lt 1024 ] || [ "$tables" -lt "$MIN_TABLES" ]; then
  echo "$(date '+%F %T') 备份异常：$target ${size}B / ${tables} 张表，可能 dump 失败" >&2
  rm -f "$target"
  exit 1
fi

echo "$(date '+%F %T') 备份完成 $target ${size}B / ${tables} 张表"

# .env 必须一起备：`VIBE_KEY_ENC_SECRET` 丢了，所有已绑定观猹 Key 的密文永远解不开，
# 库恢复回来也只剩一堆无法使用的绑定。文件小、日增量可忽略，权限按 600 收着。
env_src="$(pwd)/.env"
if [ -f "$env_src" ]; then
  env_target="$BACKUP_DIR/vibe-env-$stamp.env"
  install -m 600 "$env_src" "$env_target"
  echo "$(date '+%F %T') 配置备份完成 $env_target"
else
  echo "$(date '+%F %T') 未找到 $env_src，跳过配置备份" >&2
fi

# 媒体（投稿封面 / 演示视频）在 Docker 命名卷里，不在库里：只备库的话，恢复回来是一堆
# 指向 /media/<uuid> 的地址，图却已经没了。卷内文件数（容器内 find）与包内文件数
# （tar tzf 去掉目录项）对不上，就说明这包是残的，宁可报错也别留个看着像成功的空包。
media_target="$BACKUP_DIR/vibe-media-$stamp.tar.gz"
docker compose exec -T api tar czf - -C /app/var/media . >"$media_target"
media_size=$(wc -c <"$media_target" | tr -d ' ')
in_volume=$(docker compose exec -T api sh -c 'find /app/var/media -type f | wc -l' | tr -d ' \r')
in_tar=$(tar tzf "$media_target" | grep -vc '/$' || true)
if [ "$in_volume" != "$in_tar" ]; then
  echo "$(date '+%F %T') 媒体备份异常：卷里 ${in_volume} 个文件，包里 ${in_tar} 个（${media_size}B）" >&2
  rm -f "$media_target"
  exit 1
fi
echo "$(date '+%F %T') 媒体备份完成 $media_target ${media_size}B / ${in_tar} 个文件"

find "$BACKUP_DIR" -name 'vibe-2*.sql.gz' -mtime +"$KEEP_DAYS" -print -delete
find "$BACKUP_DIR" -name 'vibe-media-*.tar.gz' -mtime +"$KEEP_DAYS" -print -delete
find "$BACKUP_DIR" -name 'vibe-env-*.env' -mtime +"$KEEP_DAYS" -print -delete
