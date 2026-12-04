#!/usr/bin/env bash
# lds-capture's server on Ubuntu 22.04+, Debian 12+ or Fedora 41+ in one command (as root):
#
#   curl -fsSL https://raw.githubusercontent.com/pwn-all/lds-capture/main/install.sh | sudo bash -s -- DOMAIN --email ADDR
#   sudo ./install.sh DOMAIN [--email ADDR | --no-email] [options]        (from a checkout)
#   sudo ./install.sh --uninstall
#
# DOMAIN (asked for when missing) is the name visitors open. Its A/AAAA record must point at this machine and TCP 80
# must reach it: the script checks both, then gets a Let's Encrypt certificate (certbot, HTTP-01) that renews itself and
# restarts the server. It installs python3, openssl, certbot, p0f and python3-hpack, takes the built page from the
# repository's gh-pages branch (no Node.js needed), copies everything to /opt/lds-capture-app, opens the ports in ufw or
# firewalld when one is active, starts the systemd units and tests the result through DOMAIN (page, /api/net, p0f,
# echo, STUN). Run it again to update: the token, the captures and the certificate stay.
#
# Options
#   --port 443 --echo-port 8443 --stun-port 3478   the page (TCP), the network echo (TCP), STUN (UDP)
#   --no-p0f            without p0f (the TCP/IP fingerprint of the visitor's SYN)
#   --acme-port PORT    certbot listens on PORT instead of 80; a web server already on 80 forwards
#                       /.well-known/acme-challenge/ to it
#   --cert C --key K    your own certificate instead of Let's Encrypt (renewed in place: the server restarts)
#   --build             build the page from source (Node.js 20+) instead of taking the published one
#   --staging           Let's Encrypt's staging CA: for testing, browsers do not trust its certificates
#   --self-signed       a self-signed certificate: for testing only, not for real use (browsers warn)
# LDS_CAPTURE_REPO (default https://github.com/pwn-all/lds-capture): where the source and the page come from (a fork).
set -euo pipefail
REPO="${LDS_CAPTURE_REPO:-https://github.com/pwn-all/lds-capture}"
APP=/opt/lds-capture-app CONF=/etc/lds-capture-app
UNITS="lds-capture-app.service lds-capture-app-p0f.service lds-capture-app-cert.path lds-capture-app-cert.service"
die() { echo "error: $*" >&2; exit 1; }
say() { echo "==> $*"; }
tty_ok() { { : </dev/tty; } 2>/dev/null; }

DOMAIN="" EMAIL="" NO_EMAIL=0 CERT="" KEY="" PORT=443 ECHO_PORT=8443 STUN_PORT=3478 ACME_PORT=80
P0F=1 BUILD=0 STAGING=0 SELF=0 UNINSTALL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --email) EMAIL="${2:?--email needs an address}"; shift 2 ;;
    --no-email) NO_EMAIL=1; shift ;;
    --port) PORT="${2:?}"; shift 2 ;;
    --echo-port) ECHO_PORT="${2:?}"; shift 2 ;;
    --stun-port) STUN_PORT="${2:?}"; shift 2 ;;
    --acme-port) ACME_PORT="${2:?}"; shift 2 ;;
    --cert) CERT="${2:?}"; shift 2 ;;
    --key) KEY="${2:?}"; shift 2 ;;
    --no-p0f) P0F=0; shift ;;
    --build) BUILD=1; shift ;;
    --staging) STAGING=1; shift ;;
    --self-signed) SELF=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) echo "usage: install.sh DOMAIN [--email ADDR | --no-email] [--port P] [--echo-port P] [--stun-port P]"
               echo "       [--no-p0f] [--acme-port P] [--cert C --key K] [--build] [--staging] [--self-signed] | --uninstall"
               exit 0 ;;
    -*) die "unknown option $1 (--help)" ;;
    *) [ -z "$DOMAIN" ] || die "one DOMAIN only"; DOMAIN="$1"; shift ;;
  esac
done
[ "$(id -u)" = 0 ] || die "run as root (sudo)"
[ -d /run/systemd/system ] || die "systemd is not running here: use the Docker image instead"

fw_close() {
  case "$1" in
    ufw) ufw delete allow "$2" >/dev/null ;;
    firewalld) firewall-cmd -q --remove-port="$2"; firewall-cmd -q --permanent --remove-port="$2" ;;
  esac
}

# ---- uninstall ----------------------------------------------------------------------------------------------------
if [ "$UNINSTALL" = 1 ]; then
  FW="" FW_OPENED="" LE=0
  # shellcheck disable=SC1091  # written by this script: DOMAIN, FW, FW_OPENED, LE
  [ -f "$CONF/install.conf" ] && . "$CONF/install.conf"
  systemctl disable --now $UNITS 2>/dev/null || true
  for u in $UNITS; do rm -f "/etc/systemd/system/$u"; done
  systemctl daemon-reload
  for r in $FW_OPENED; do fw_close "$FW" "$r" || true; done
  if [ "$LE" = 1 ] && command -v certbot >/dev/null; then certbot delete -n --cert-name "$DOMAIN" || true; fi
  rm -rf "$APP" "$CONF"
  echo "lds-capture removed (units, $APP, $CONF${FW_OPENED:+, firewall rules$FW_OPENED}$([ "$LE" = 1 ] && echo ", the certificate"))."
  echo "Kept: the token and the captures in /var/lib/private/lds-capture-app (delete that directory to remove them),"
  echo "and the distribution packages."
  exit 0
fi

for p in "$PORT" "$ECHO_PORT" "$STUN_PORT" "$ACME_PORT"; do
  [[ "$p" =~ ^[0-9]{1,5}$ ]] && [ "$p" -ge 1 ] && [ "$p" -le 65535 ] || die "bad port $p"
done
if [ -n "$CERT$KEY" ] && { [ -z "$CERT" ] || [ -z "$KEY" ]; }; then die "--cert and --key go together"; fi
LE=1
{ [ -n "$CERT" ] || [ "$SELF" = 1 ]; } && LE=0
[ "$EMAIL" = "" ] || [ "$NO_EMAIL" = 0 ] || die "--email or --no-email, not both"

# ---- the domain and the e-mail (asked for on the terminal when not given) ------------------------------------------
if [ -z "$DOMAIN" ]; then
  tty_ok || die "no domain: install.sh DOMAIN --email ADDR"
  read -r -p "Domain visitors will open (its A/AAAA record must point at this server): " DOMAIN </dev/tty
fi
DOMAIN="${DOMAIN,,}"
[[ "$DOMAIN" =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$ ]] \
  || die "'$DOMAIN' is not a domain name (an IP address cannot get a certificate here)"
if [ "$LE" = 1 ] && [ -z "$EMAIL" ] && [ "$NO_EMAIL" = 0 ]; then
  tty_ok || die "give --email ADDR for the Let's Encrypt account, or --no-email to register without one"
  read -r -p "E-mail for the Let's Encrypt account (empty for none): " EMAIL </dev/tty
  if [ -z "$EMAIL" ]; then
    read -r -p "Register without an e-mail? Let's Encrypt then cannot reach you about this account. [y/N] " a </dev/tty
    [[ "$a" =~ ^[Yy] ]] || die "no e-mail given"
    NO_EMAIL=1
  fi
fi
[ -z "$EMAIL" ] || [[ "$EMAIL" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[A-Za-z]{2,}$ ]] || die "'$EMAIL' is not an e-mail address"

# ---- packages -----------------------------------------------------------------------------------------------------
REQ="python3 openssl curl ca-certificates tar gzip"
[ "$LE" = 1 ] && REQ="$REQ certbot"
OPT="python3-hpack"
[ "$P0F" = 1 ] && OPT="$OPT p0f"
say "packages: $REQ $OPT"
if command -v apt-get >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq $REQ >/dev/null
  for p in $OPT; do apt-get install -y -qq "$p" >/dev/null 2>&1 || echo "warning: the package $p is not available"; done
elif command -v dnf >/dev/null; then
  dnf install -y -q $REQ
  for p in $OPT; do dnf install -y -q "$p" >/dev/null 2>&1 || echo "warning: the package $p is not available"; done
elif command -v rpm-ostree >/dev/null; then
  for c in python3 openssl curl certbot; do command -v $c >/dev/null \
    || die "Fedora Silverblue: rpm-ostree install $REQ $OPT, reboot, then run this again"; done
else
  for c in python3 openssl curl; do command -v $c >/dev/null || die "no apt-get or dnf: install $REQ $OPT yourself"; done
fi
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "Python 3.10 or newer is needed"
P0F_BIN="$(command -v p0f || true)"
if [ "$P0F" = 1 ] && [ -z "$P0F_BIN" ]; then echo "warning: no p0f here: the server runs without it"; P0F=0; fi

# ---- the source and the page --------------------------------------------------------------------------------------
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
SRC=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "$(dirname "${BASH_SOURCE[0]}")/server/server.py" ]; then
  SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
else
  say "downloading $REPO (main)"
  mkdir "$TMP/src"
  curl -fsSL "$REPO/archive/refs/heads/main.tar.gz" | tar -xzf - -C "$TMP/src" --strip-components=1 \
    || die "could not download $REPO/archive/refs/heads/main.tar.gz"
  SRC="$TMP/src"
fi
for f in server.py tls_echo.py check.py lds-capture-app.service; do [ -f "$SRC/server/$f" ] || die "$SRC/server/$f is missing"; done
if [ "$BUILD" = 1 ]; then
  command -v npm >/dev/null || die "--build needs Node.js 20+ and npm"
  say "building the page"
  (cd "$SRC" && npm ci --no-audit --no-fund && npm run build)
  PAGE="$SRC/dist"
elif [ -f "$SRC/dist/index.html" ]; then
  PAGE="$SRC/dist"
else
  say "downloading the built page ($REPO, gh-pages)"
  mkdir "$TMP/page"
  curl -fsSL "$REPO/archive/refs/heads/gh-pages.tar.gz" | tar -xzf - -C "$TMP/page" --strip-components=1 \
    || die "could not download the page ($REPO, branch gh-pages): build it with --build"
  PAGE="$TMP/page"
fi
[ -f "$PAGE/index.html" ] || die "the page has no index.html ($PAGE)"

# ---- ports and firewall -------------------------------------------------------------------------------------------
FW="" OPENED=""
# shellcheck disable=SC1091
[ -f "$CONF/install.conf" ] && OPENED="$(. "$CONF/install.conf"; echo "${FW_OPENED:-}")"
if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "^Status: active"; then FW=ufw
elif command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then FW=firewalld; fi
fw_open() {  # remembers the rules this script added, for --uninstall
  case "$FW" in
    ufw) ufw status | grep -qE "^$1[[:space:]]+ALLOW" && return 0; ufw allow "$1" >/dev/null ;;
    firewalld) firewall-cmd -q --query-port="$1" && return 0
               firewall-cmd -q --add-port="$1"; firewall-cmd -q --permanent --add-port="$1" ;;
    *) return 0 ;;
  esac
  [[ " $OPENED " == *" $1 "* ]] || OPENED="$OPENED $1"
}
RULES="$PORT/tcp $ECHO_PORT/tcp $STUN_PORT/udp"
[ "$LE" = 1 ] && RULES="$RULES $ACME_PORT/tcp"
[ -n "$FW" ] && say "$FW: opening $RULES"
for r in $RULES; do fw_open "$r"; done

# ---- certificate --------------------------------------------------------------------------------------------------
if [ -n "$CERT" ]; then
  [ -f "$CERT" ] && [ -f "$KEY" ] || die "certificate or key not found"
elif [ "$SELF" = 1 ]; then
  install -d -m 0700 "$CONF"
  CERT="$CONF/selfsigned-cert.pem" KEY="$CONF/selfsigned-key.pem"
  openssl x509 -in "$CERT" -noout -checkhost "$DOMAIN" 2>/dev/null | grep -q "does match" \
    || openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 825 -keyout "$KEY" -out "$CERT" \
         -subj "/CN=$DOMAIN" -addext "subjectAltName=DNS:$DOMAIN" 2>/dev/null
else
  say "checking that http://$DOMAIN/ reaches this machine (port 80, as Let's Encrypt will)"
  python3 "$SRC/server/check.py" domain "$DOMAIN" --listen-port "$ACME_PORT" \
    || die "fix the above and run the script again (nothing was asked of Let's Encrypt yet)"
  say "Let's Encrypt certificate for $DOMAIN$([ "$STAGING" = 1 ] && echo ' (STAGING)')"
  echo "    By continuing you accept the Let's Encrypt Subscriber Agreement: https://letsencrypt.org/repository/"
  LE_ARGS=(--standalone --http-01-port "$ACME_PORT" -n --agree-tos --cert-name "$DOMAIN" -d "$DOMAIN"
           --keep-until-expiring
           --deploy-hook "[ ! -e /etc/systemd/system/lds-capture-app.service ] || systemctl try-restart lds-capture-app.service")
  if [ -n "$EMAIL" ]; then LE_ARGS+=(--email "$EMAIL"); else LE_ARGS+=(--register-unsafely-without-email); fi
  if [ "$STAGING" = 1 ]; then LE_ARGS+=(--test-cert)
  elif grep -qs acme-staging "/etc/letsencrypt/renewal/$DOMAIN.conf"; then LE_ARGS+=(--force-renewal); fi  # was --staging
  certbot certonly "${LE_ARGS[@]}" || die "Let's Encrypt did not issue a certificate (the reason is above)"
  CERT="/etc/letsencrypt/live/$DOMAIN/fullchain.pem" KEY="/etc/letsencrypt/live/$DOMAIN/privkey.pem"
  systemctl enable -q --now certbot.timer 2>/dev/null || systemctl enable -q --now certbot-renew.timer 2>/dev/null \
    || echo "warning: no certbot renewal timer found: run 'certbot renew' daily (cron)"
fi
[[ "$CERT$KEY" =~ ^[A-Za-z0-9._/@:-]+$ ]] || die "certificate paths may not contain spaces or special characters"
install -d -m 0700 "$CONF"
# what --uninstall undoes, written before anything can fail
printf 'DOMAIN=%s\nFW=%s\nFW_OPENED="%s"\nLE=%s\n' "$DOMAIN" "$FW" "$OPENED" "$LE" > "$CONF/install.conf"

systemctl stop lds-capture-app.service lds-capture-app-p0f.service 2>/dev/null || true
if command -v ss >/dev/null; then
  for p in "$PORT" "$ECHO_PORT"; do
    who="$(ss -Hltnp "sport = :$p" | grep -o 'users:(("[^"]*' | cut -d'"' -f2 | head -1 || true)"
    [ -z "$(ss -Hltn "sport = :$p")" ] || die "TCP port $p is in use${who:+ by $who}: stop it or pick another port (--port, --echo-port)"
  done
  [ -z "$(ss -Hlun "sport = :$STUN_PORT")" ] || die "UDP port $STUN_PORT is in use: stop that program or pick --stun-port"
fi

# ---- files and units ----------------------------------------------------------------------------------------------
say "installing to $APP"
install -d -m 0755 "$APP/server"
rm -rf "$APP/dist"
cp -r "$PAGE" "$APP/dist"
install -m 0644 "$SRC/server/server.py" "$SRC/server/tls_echo.py" "$SRC/server/check.py" "$APP/server/"
ORIGIN="https://$DOMAIN$([ "$PORT" = 443 ] || echo ":$PORT")"
P0F_ARG=""
[ "$P0F" = 1 ] && P0F_ARG="--p0f-socket /run/lds-capture-app-p0f/p0f.sock"
fill() {
  sed -e "s|@CERT@|$CERT|g" -e "s|@KEY@|$KEY|g" -e "s|@PORT@|$PORT|g" -e "s|@ECHO_PORT@|$ECHO_PORT|g" \
      -e "s|@STUN_PORT@|$STUN_PORT|g" -e "s|@ORIGIN@|$ORIGIN|g" -e "s|@P0F@|$P0F_ARG|g" -e "s|@P0F_BIN@|$P0F_BIN|g" \
      "$SRC/server/$1" > "/etc/systemd/system/$1"
}
for u in lds-capture-app.service lds-capture-app-cert.path lds-capture-app-cert.service; do fill "$u"; done
RUN="lds-capture-app.service lds-capture-app-cert.path"
if [ "$P0F" = 1 ]; then
  fill lds-capture-app-p0f.service
  RUN="lds-capture-app-p0f.service $RUN"
else
  systemctl disable -q --now lds-capture-app-p0f.service 2>/dev/null || true
  rm -f /etc/systemd/system/lds-capture-app-p0f.service
fi
systemctl daemon-reload
systemctl enable -q $RUN
systemctl restart $RUN

# ---- self-test ----------------------------------------------------------------------------------------------------
say "self-test through $ORIGIN"
INSECURE=""
if [ "$SELF" = 1 ] || { [ "$LE" = 1 ] && [ "$STAGING" = 1 ]; }; then INSECURE=--insecure; fi
OK=1
python3 "$APP/server/check.py" selftest "$ORIGIN" $INSECURE || OK=0
TOKEN="$(cat /var/lib/lds-capture-app/token 2>/dev/null || true)"
echo
echo "lds-capture runs at $ORIGIN/"
echo "  token for Send to server: ${TOKEN:-(not made yet: see journalctl -u lds-capture-app)}"
[ -z "$TOKEN" ] || echo "  hand it out as $ORIGIN/#token=$TOKEN (a fragment never reaches a server)"
echo "  ports: TCP $PORT (page), TCP $ECHO_PORT (echo), UDP $STUN_PORT (STUN)$([ "$LE" = 1 ] && echo ", TCP $ACME_PORT (renewals)")"
[ -n "$FW" ] || echo "  no active ufw or firewalld: if a provider firewall filters traffic, open these ports there"
[ "$SELF" = 1 ] && echo "  WARNING: self-signed certificate, for testing only: browsers warn and block the echo"
[ "$LE" = 1 ] && [ "$STAGING" = 1 ] && echo "  WARNING: Let's Encrypt STAGING certificate: browsers do not trust it; run again without --staging"
[ "$P0F" = 1 ] || echo "  p0f is off"
[ "$OK" = 1 ] || die "the self-test failed (above): journalctl -u lds-capture-app -u lds-capture-app-p0f"
