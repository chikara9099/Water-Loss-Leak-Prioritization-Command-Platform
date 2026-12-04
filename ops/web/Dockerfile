# Web front door for the VPS: builds the operator UI and serves it with Caddy (automatic HTTPS).
# Build from the repo root: docker build -f ops/web/Dockerfile .
FROM node:20-alpine AS build
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ui/ ./
RUN npm run build

FROM caddy:2.8-alpine
COPY ops/web/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /ui/dist /srv
