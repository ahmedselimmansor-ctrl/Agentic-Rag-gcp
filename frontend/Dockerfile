# syntax=docker/dockerfile:1

# ── build ───────────────────────────────────────────────────────────────────
FROM node:22-alpine AS build
WORKDIR /app

# Copy the lockfile and use `npm ci`. The previous `COPY package.json` + `npm
# install` ignored package-lock.json entirely, so two builds of the same commit
# could ship different dependency trees.
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

ARG VITE_API_URL=
ENV VITE_API_URL=$VITE_API_URL
COPY . .
RUN npm run build

# ── runtime ─────────────────────────────────────────────────────────────────
# The unprivileged variant runs as uid 101 and listens on 8080, which is what
# Cloud Run expects and avoids a root master process.
FROM nginxinc/nginx-unprivileged:1.27-alpine

USER root
RUN apk add --no-cache gettext curl

# Kept out of /etc/nginx/templates so the base image's own envsubst pass does
# not touch it — ours uses an explicit allowlist so nginx variables such as
# $host and $scheme survive.
COPY nginx.conf /etc/nginx/luna.conf.template
COPY docker-entrypoint.sh /docker-entrypoint.d/99-luna-config.sh
COPY --from=build /app/dist /usr/share/nginx/html

RUN chmod +x /docker-entrypoint.d/99-luna-config.sh \
    && chown -R 101:101 /etc/nginx/conf.d /usr/share/nginx/html

USER 101

ENV BACKEND_URL=http://backend:8000 \
    PORT=8080

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS "http://localhost:${PORT:-8080}/" >/dev/null || exit 1

CMD ["nginx", "-g", "daemon off;"]
