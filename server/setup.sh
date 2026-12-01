#!/usr/bin/env bash
# Установка прототипа «Ясень» на чистую Ubuntu 22.04/24.04.
# Запуск:  sudo bash setup.sh ваш-домен.ru ваша@почта.ru
set -euo pipefail

DOMAIN="${1:-}"
EMAIL="${2:-}"
if [ -z "$DOMAIN" ] || [ -z "$EMAIL" ]; then
  echo "Использование: sudo bash setup.sh ваш-домен.ru ваша@почта.ru"; exit 1
fi
if [ "$EUID" -ne 0 ]; then echo "Запустите через sudo"; exit 1; fi
cd "$(dirname "$0")"
# страницы берём рядом со скриптом (архив) или из ../site (репозиторий)
H=.; [ -f index.html ] || H=../site

echo "==> Ставлю пакеты"
apt-get update -y
DEBIAN_FRONTEND=noninteractive apt-get install -y nginx certbot python3-certbot-nginx ufw curl

echo "==> Создаю пользователя и папки"
id yasen >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin yasen
install -d -o yasen -g yasen -m 750 /var/lib/yasen
install -d -m 755 /opt/yasen /var/www/yasen
install -m 644 server.py /opt/yasen/server.py
install -m 644 $H/index.html /var/www/yasen/index.html
[ -f $H/research.html ] && install -m 644 $H/research.html /var/www/yasen/research.html || true
[ -f $H/mvp.html ] && install -m 644 $H/mvp.html /var/www/yasen/mvp.html || true

if [ ! -f /etc/yasen.env ]; then
  KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
  printf 'YASEN_EXPORT_KEY=%s\nYASEN_PORT=8080\n' "$KEY" > /etc/yasen.env
  chmod 600 /etc/yasen.env
fi

echo "==> Запускаю сервис приёма ответов"
install -m 644 yasen.service /etc/systemd/system/yasen.service
systemctl daemon-reload
systemctl enable yasen >/dev/null
systemctl restart yasen

echo "==> Настраиваю nginx"
NAMES="$DOMAIN"
WWW=""
if getent hosts "www.$DOMAIN" >/dev/null; then NAMES="$DOMAIN www.$DOMAIN"; WWW="-d www.$DOMAIN"; fi
sed "s/__SERVER_NAMES__/$NAMES/" nginx-yasen.conf > /etc/nginx/sites-available/yasen
ln -sf /etc/nginx/sites-available/yasen /etc/nginx/sites-enabled/yasen
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx

echo "==> Открываю порты 22, 80, 443"
ufw allow OpenSSH >/dev/null
ufw allow 'Nginx Full' >/dev/null
ufw --force enable >/dev/null

echo "==> Получаю HTTPS-сертификат"
if certbot --nginx -d "$DOMAIN" $WWW --redirect --agree-tos -m "$EMAIL" -n; then
  URL="https://$DOMAIN"
else
  URL="http://$DOMAIN"
  echo "!! Сертификат не получен. Скорее всего, DNS ещё не обновился."
  echo "!! Подождите 15–60 минут и выполните:  sudo certbot --nginx -d $DOMAIN $WWW --redirect --agree-tos -m $EMAIL -n"
fi

sleep 1
source /etc/yasen.env
echo
echo "================ ГОТОВО ================"
echo "Сервис:            $(curl -s http://127.0.0.1:8080/api/health)"
echo "Прототип:          $URL"
echo "Исследовательская версия (с записью ответов): $URL/research.html"
echo "Выгрузка CSV:      $URL/api/export.csv?key=$YASEN_EXPORT_KEY"
echo "Сколько ответов:   $URL/api/stats?key=$YASEN_EXPORT_KEY"
echo "Ключ лежит в /etc/yasen.env — никому его не пересылайте."
