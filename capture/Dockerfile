# syntax=docker/dockerfile:1
# lds-capture's server with p0f and certbot; docker-compose.yml runs it (README: Docker). Arch-neutral: the page is
# built once on the build machine, the runtime is Debian's python3/p0f/certbot for each platform, e.g.
#   docker buildx build --platform linux/amd64,linux/arm64 -t lds-capture .
FROM --platform=$BUILDPLATFORM node:22-bookworm-slim AS page
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM debian:trixie-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-hpack p0f certbot openssl ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY server/server.py server/tls_echo.py server/check.py /app/server/
COPY docker/entrypoint.sh /app/entrypoint.sh
COPY --from=page /src/dist /app/dist
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["server"]
