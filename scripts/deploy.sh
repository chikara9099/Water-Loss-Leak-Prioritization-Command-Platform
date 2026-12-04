#!/bin/sh
# Deploy to the VPS: copy the project, then build and start docker-compose.prod.yml there.
#   sh scripts/deploy.sh
# Settings (env vars): VPS_HOST, VPS_KEY, SITE_DOMAIN, APP_DIR
set -e
VPS_HOST=${VPS_HOST:-root@31.97.224.20}
VPS_KEY=${VPS_KEY:-$HOME/.ssh/nrw_vps_deploy}
SITE_DOMAIN=${SITE_DOMAIN:-sylvan.daftar-e.com}
APP_DIR=${APP_DIR:-/opt/nrw}
SSH="ssh -i $VPS_KEY -o IdentitiesOnly=yes"

echo "== copy project to $VPS_HOST:$APP_DIR"
$SSH "$VPS_HOST" "mkdir -p $APP_DIR"
rsync -az --delete -e "$SSH" \
  --exclude .git --exclude .env --exclude '**/node_modules' --exclude ui/dist --exclude '**/__pycache__' \
  --exclude '**/.pytest_cache' --exclude ops/k6/results --exclude backend/local.db --exclude Data_Pack.zip \
  --exclude prototype --exclude experiments/reports_nlp/cache \
  ./ "$VPS_HOST:$APP_DIR/"

echo "== .env (made once on the server, with new random passwords)"
$SSH "$VPS_HOST" "cd $APP_DIR && if [ ! -f .env ]; then
  PG=\$(openssl rand -hex 16); GF=\$(openssl rand -hex 12)
  cat > .env <<ENV
POSTGRES_DB=nrw
POSTGRES_USER=nrw
POSTGRES_PASSWORD=\$PG
DATABASE_URL=postgresql+psycopg://nrw:\$PG@db:5432/nrw
INTEL_URL=http://intel:8001
SIM_NOW=2025-12-01T18:00:00Z
DATA_PACK_DIR=/data_pack
AUTO_SEED=1
CORS_ORIGINS=https://$SITE_DOMAIN
SITE_DOMAIN=$SITE_DOMAIN
GRAFANA_ADMIN_PASSWORD=\$GF
ENV
  chmod 600 .env; echo created .env; else echo .env kept; fi"

echo "== build and start"
$SSH "$VPS_HOST" "cd $APP_DIR && docker compose -f docker-compose.prod.yml up -d --build && docker compose -f docker-compose.prod.yml ps"

echo "== check"
sleep 15
$SSH "$VPS_HOST" "curl -s -o /dev/null -w \"local web -> %{http_code}\\n\" http://127.0.0.1:8090/ready" || true
curl -s -o /dev/null -w "https://$SITE_DOMAIN/ready -> %{http_code}\n" --max-time 30 "https://$SITE_DOMAIN/ready" || true
