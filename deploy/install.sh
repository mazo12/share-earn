#!/usr/bin/env bash
# One-shot installer for Ubuntu 22.04/24.04. Run as root:  bash deploy/install.sh example.com
set -euo pipefail
DOMAIN="${1:?usage: install.sh your-domain.com}"
APP=/opt/share_earn
apt-get update
apt-get install -y python3 python3-venv python3-pip nginx certbot python3-certbot-nginx
id shareearn >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin shareearn
mkdir -p "$APP"
cp -r ./* ./.env.example "$APP"/ 2>/dev/null || true
cd "$APP"
python3 -m venv venv
venv/bin/pip install --upgrade pip
venv/bin/pip install -r requirements.txt
if [ ! -f .env ]; then
  cp .env.example .env
  sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$(python3 -c 'import secrets;print(secrets.token_urlsafe(48))')|" .env
  sed -i "s|^PUBLIC_URL=.*|PUBLIC_URL=https://$DOMAIN|" .env
  # VPS: bot runs as its own polling service (share_earn_bot), persistent disk for uploads
  sed -i "s|^BOT_MODE=.*|BOT_MODE=off|" .env
  sed -i "s|^STORAGE_EPHEMERAL=.*|STORAGE_EPHEMERAL=0|" .env
  grep -q '^ADMIN_TELEGRAM_IDS=' .env || echo 'ADMIN_TELEGRAM_IDS=81918540' >> .env
  echo ">>> Edit $APP/.env and set BOT_TOKEN"
fi
mkdir -p data/uploads
chown -R shareearn:shareearn "$APP"
chmod 600 .env
cp deploy/share_earn.service /etc/systemd/system/share_earn.service
sed "s/example.com www.example.com/$DOMAIN www.$DOMAIN/" deploy/nginx.conf > /etc/nginx/sites-available/share_earn
ln -sf /etc/nginx/sites-available/share_earn /etc/nginx/sites-enabled/share_earn
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl reload nginx
systemctl daemon-reload
systemctl enable --now share_earn
cp deploy/share_earn_bot.service /etc/systemd/system/share_earn_bot.service
systemctl daemon-reload
if grep -q '^BOT_TOKEN=123456789' .env; then
  echo ">>> Set BOT_TOKEN in .env, then: systemctl enable --now share_earn_bot"
else
  systemctl enable --now share_earn_bot
fi
sleep 3
echo ">>> Initial admin credentials:"; cat data/initial_admin.txt || journalctl -u share_earn -n 30 --no-pager
echo ">>> Now run: certbot --nginx -d $DOMAIN -d www.$DOMAIN"
