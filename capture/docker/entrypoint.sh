#!/bin/bash
# The image's roles (docker-compose.yml):
#   certbot  checks that http://DOMAIN/ reaches this host, gets the Let's Encrypt certificate (HTTP-01 on ACME_PORT)
#            and renews it twice a day (SELF_SIGNED=1: a self-signed one instead, for testing only)
#   server   p0f and lds-capture's server with that certificate; exits when it is renewed, and compose restarts it
#   health   the certificate is there (the certbot service's healthcheck)
set -euo pipefail
: "${DOMAIN:?DOMAIN is required: the name visitors open, its A/AAAA record pointing at this host}"
DOMAIN="${DOMAIN,,}"
[[ "$DOMAIN" =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$ ]] \
  || { echo "DOMAIN=$DOMAIN is not a domain name" >&2; exit 2; }
PORT="${PORT:-443}" ECHO_PORT="${ECHO_PORT:-8443}" STUN_PORT="${STUN_PORT:-3478}" ACME_PORT="${ACME_PORT:-80}"
for p in "$PORT" "$ECHO_PORT" "$STUN_PORT" "$ACME_PORT"; do [[ "$p" =~ ^[0-9]{1,5}$ ]] || { echo "bad port $p" >&2; exit 2; }; done
DIR="/etc/letsencrypt/live/$DOMAIN" INSECURE=""
if [ "${SELF_SIGNED:-0}" = 1 ]; then DIR="/etc/letsencrypt/selfsigned/$DOMAIN" INSECURE=--insecure; fi
[ "${STAGING:-0}" = 1 ] && INSECURE=--insecure
CERT="$DIR/fullchain.pem" KEY="$DIR/privkey.pem"

case "${1:-server}" in
health)
  test -s "$CERT" && test -s "$KEY"
  ;;
certbot)
  if [ "${SELF_SIGNED:-0}" = 1 ]; then
    echo "WARNING: SELF_SIGNED=1: a self-signed certificate, for testing only (browsers warn)" >&2
    mkdir -p "$DIR"
    [ -s "$CERT" ] || openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 825 \
      -keyout "$KEY" -out "$CERT" -subj "/CN=$DOMAIN" -addext "subjectAltName=DNS:$DOMAIN" 2>/dev/null
    exec sleep infinity
  fi
  if [ -n "${EMAIL:-}" ]; then WHO=(--email "$EMAIL")
  elif [ "${NO_EMAIL:-0}" = 1 ]; then WHO=(--register-unsafely-without-email)
  else echo "set EMAIL (the Let's Encrypt account's address), or NO_EMAIL=1 to register without one" >&2; sleep 60; exit 2
  fi
  ARGS=(--standalone --http-01-port "$ACME_PORT" -n --agree-tos --cert-name "$DOMAIN" -d "$DOMAIN" --keep-until-expiring "${WHO[@]}")
  if [ "${STAGING:-0}" = 1 ]; then ARGS+=(--test-cert)
  elif grep -qs acme-staging "/etc/letsencrypt/renewal/$DOMAIN.conf"; then ARGS+=(--force-renewal); fi  # was STAGING=1
  if [ ! -s "$CERT" ] || [[ " ${ARGS[*]} " == *" --force-renewal "* ]]; then
    # the restart policy retries; nothing reaches Let's Encrypt until the check passes, then at most once an hour
    python3 /app/server/check.py domain "$DOMAIN" --listen-port "$ACME_PORT" \
      || { echo "nothing was asked of Let's Encrypt; checking again in 5 minutes" >&2; sleep 300; exit 1; }
    echo "Let's Encrypt certificate for $DOMAIN (you accept the Subscriber Agreement: https://letsencrypt.org/repository/)"
  fi
  certbot certonly "${ARGS[@]}" \
    || { echo "Let's Encrypt did not issue a certificate (above); trying again in an hour" >&2; sleep 3600; exit 1; }
  trap 'exit 0' TERM INT
  while :; do sleep 12h & wait $!; certbot renew -n || true; done
  ;;
server)
  for i in $(seq 600); do
    [ -s "$CERT" ] && break
    [ "$i" = 1 ] && echo "waiting for the certificate in $DIR (the certbot service)"
    sleep 2
  done
  [ -s "$CERT" ] || { echo "no certificate after 20 minutes: docker compose logs certbot" >&2; exit 1; }
  ORIGIN="https://$DOMAIN$([ "$PORT" = 443 ] || echo ":$PORT")"
  ARGS=(--home /data --dist /app/dist --bind 0.0.0.0 --port "$PORT" --cert "$CERT" --key "$KEY" --origin "$ORIGIN"
        --echo-port "$ECHO_PORT" --syn --stun-port "$STUN_PORT")
  PIDS=()
  if [ "${P0F:-1}" = 1 ]; then
    rm -f /run/p0f.sock
    # stdout is every visitor's address and fingerprint: not logged
    p0f -i "${P0F_IFACE:-any}" -s /run/p0f.sock "tcp dst port $PORT or tcp dst port $ECHO_PORT" >/dev/null &
    PIDS+=($!)
    ARGS+=(--p0f-socket /run/p0f.sock)
  fi
  [ "${AUTOSAVE:-0}" = 1 ] && ARGS+=(--autosave)
  python3 /app/server/server.py "${ARGS[@]}" &
  PIDS+=($!)
  trap 'kill "${PIDS[@]}" 2>/dev/null; exit 0' TERM INT
  python3 /app/server/check.py selftest "$ORIGIN" $INSECURE || echo "the self-test failed (above)" >&2
  [ -s /data/token ] && echo "token for Send to server: docker compose exec capture cat /data/token"
  was="$(stat -L -c %Y "$CERT")"
  while :; do
    sleep 60 & wait $!
    for p in "${PIDS[@]}"; do kill -0 "$p" 2>/dev/null || { echo "a process ended: restarting" >&2; kill "${PIDS[@]}" 2>/dev/null; exit 1; }; done
    [ "$(stat -L -c %Y "$CERT")" = "$was" ] || { echo "certificate renewed: restarting"; kill "${PIDS[@]}"; exit 0; }
  done
  ;;
*)
  exec "$@"
  ;;
esac
