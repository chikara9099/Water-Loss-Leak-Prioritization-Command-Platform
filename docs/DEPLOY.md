# Deploy to a VPS

Live at **https://sylvan.daftar-e.com** (server 31.97.224.20).

| URL | What |
|---|---|
| `/` | operator UI |
| `/api/v1/...` | backend API (`docs/BACKEND_API.md`) |
| `/ready`, `/health` | health checks |
| `/grafana/` | monitoring: dashboards "NRW Command Platform" and "NRW queue, cases and feeds" (read-only for visitors) |

## What runs on the server

The server is shared with other sites. Its own **nginx** owns ports 80/443 and does TLS (certbot
certificate for `sylvan.daftar-e.com`); our site config is `ops/nginx/sylvan.daftar-e.com.conf`, installed as
`/etc/nginx/sites-available/sylvan.daftar-e.com`. It forwards everything to our stack on `127.0.0.1:8090`.

`docker-compose.prod.yml` in `/opt/nrw` (compose project `nrw`):

| Container | Role | Ports |
|---|---|---|
| `web` | Caddy (plain HTTP): serves the built UI, passes `/api`, `/health`, `/ready`, `/grafana` through | `127.0.0.1:8090` only |
| `api` | backend API, seeds the database on first start | internal 8000 |
| `intel` | roles, fusion, ranker (same image as api) | internal 8001 |
| `db` | Postgres 16 (volume `db_data`) | internal |
| `prometheus` | scrapes api + intel every 5 s, alert rules from `ops/prometheus/alerts.yml`, keeps 7 days | internal |
| `grafana` | dashboard under `/grafana/`, anonymous viewers, admin password in `.env` | internal |

All containers restart by themselves (`restart: unless-stopped`). On a server of its own, set `LISTEN` of
the web service to the domain and publish 80/443 instead: Caddy then gets the certificate itself.

## First deploy

1. DNS: `sylvan.daftar-e.com` points at 31.97.224.20 (CNAME to `daftar-e.com`).
2. SSH key: `ssh-copy-id -i ~/.ssh/nrw_vps_deploy.pub root@31.97.224.20` (once; done).
3. From the repo root: `sh scripts/deploy.sh`. It copies the project with rsync (no `.git`, no
   `node_modules`), creates `/opt/nrw/.env` with new random Postgres and Grafana passwords the first time,
   builds and starts the stack, and checks `127.0.0.1:8090/ready` and the public URL.
4. Once only: install the nginx site (`ops/nginx/sylvan.daftar-e.com.conf`), `nginx -t`, `systemctl reload nginx`.
   The previous config is kept as `/root/sylvan.daftar-e.com.nginx.bak.<time>`.

Run `sh scripts/deploy.sh` again to ship a new version; `.env` and the database are kept.

## The old site

The previous app on this domain (Project Sylvan, `/opt/sylvan`) was stopped with `docker compose down`:
its containers are gone, its files and data volume are still there. To bring it back: restore the nginx
backup, reload nginx, and run `docker compose up -d` in `/opt/sylvan`.

## Day to day (on the server, in /opt/nrw)

```
docker compose -f docker-compose.prod.yml ps            # status
docker compose -f docker-compose.prod.yml logs -f api   # JSON logs
docker compose -f docker-compose.prod.yml stop intel    # resilience demo: fallback ranker
docker compose -f docker-compose.prod.yml start intel
grep GRAFANA_ADMIN_PASSWORD .env                        # Grafana admin login (user admin)
```

Demo resets go through the API: `curl -X POST https://sylvan.daftar-e.com/api/v1/replay -H 'Content-Type: application/json' -d '{"scenarios":["b","c"]}'`.

## Notes

* The site is public on purpose: anyone with the link can replay scenarios and switch roles, so it may be
  in any scenario when you open it. Use `/api/v1/replay` with `[]` to go back to the baseline.
* Data_Pack and the generated data are copied to the server and mounted read-only into the backend. They
  are not served over the web.
* The database is a Docker volume. `docker compose -f docker-compose.prod.yml down -v` deletes it; the next
  start seeds it again from the files.
