#!/usr/bin/env bash
# Обновить прототип или бэкенд после правок: sudo bash update.sh
set -euo pipefail
cd "$(dirname "$0")"
# страницы берём рядом со скриптом (архив) или из ../site (репозиторий)
H=.; [ -f index.html ] || H=../site
install -m 644 $H/index.html /var/www/yasen/index.html
[ -f $H/research.html ] && install -m 644 $H/research.html /var/www/yasen/research.html || true
[ -f $H/mvp.html ] && install -m 644 $H/mvp.html /var/www/yasen/mvp.html || true
install -m 644 server.py /opt/yasen/server.py
systemctl restart yasen
echo "Обновлено. Ответы в /var/lib/yasen/results.jsonl не тронуты."
