#!/usr/bin/env bash
# vibe.linkgen.cc 证书续期后重载 nginx。
# acme.sh 续期时 --reloadcmd 只写标记文件（acme 容器里没有 docker CLI / nginx），
# 由 cron 消费标记 → 校验配置 → reload → 清标记。与 belp-chali-reload.sh 同一套路。
set -euo pipefail
ROOT=/srv/english-speaking-assessment
MARK="$ROOT/ssl/vibe-linkgen/.reload-pending"
LOG=/var/log/vibe-domain-tls/reload.log
[ -e "$MARK" ] || exit 0
mkdir -p "$(dirname "$LOG")"
if docker exec esa-frontend-1 nginx -t >>"$LOG" 2>&1; then
  docker exec esa-frontend-1 nginx -s reload >>"$LOG" 2>&1
  rm -f "$MARK"
  echo "$(date -Is) reloaded after cert install" >>"$LOG"
else
  echo "$(date -Is) ERROR nginx -t failed, keep marker" >>"$LOG"
  exit 1
fi
