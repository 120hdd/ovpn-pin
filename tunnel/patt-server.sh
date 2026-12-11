#!/usr/bin/env bash
# Dedicated, reversible server endpoint. Run as root on the existing Relay host.
set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
ACTION=${1:-}
DOMAIN=${2:-}
STATE=/etc/ovpn-patt
BEGIN='# OVPN-PATT-DIAGNOSTIC-BEGIN'
END='# OVPN-PATT-DIAGNOSTIC-END'

usage() { echo "usage: $0 setup <cloudflare-proxied-domain> | cleanup <domain> | status <domain>" >&2; exit 2; }
[ "$EUID" -eq 0 ] || { echo 'run as root' >&2; exit 2; }
case "$ACTION" in setup|cleanup|status) [ -n "$DOMAIN" ] || usage ;; *) usage ;; esac
[[ "$DOMAIN" =~ ^[A-Za-z0-9.-]+$ ]] || usage
SITE="/etc/nginx/sites-available/relay-${DOMAIN}.conf"
[ -f "$SITE" ] || { echo "existing Relay nginx site missing: $SITE" >&2; exit 2; }

if [ "$ACTION" = status ]; then
  systemctl is-active ovpn-patt-xray ovpn-patt-upload || true
  grep -F "$BEGIN" "$SITE" >/dev/null && echo 'nginx diagnostic location installed' || echo 'nginx diagnostic location absent'
  exit 0
fi

if [ "$ACTION" = cleanup ]; then
  [ -f "$STATE/managed" ] || { echo 'no managed diagnostic installation found' >&2; exit 2; }
  # Only this command's marker block is removed. Leave later production edits intact.
  systemctl disable --now ovpn-patt-xray ovpn-patt-upload 2>/dev/null || true
  if grep -Fq "$BEGIN" "$SITE"; then
    cp -a "$SITE" "$STATE/site.pre-cleanup.conf"
    python3 - "$SITE" "$BEGIN" "$END" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1]); text = p.read_text()
start = text.rfind('\n', 0, text.index(sys.argv[2])) + 1
end = text.find('\n', text.index(sys.argv[3], start)) + 1
p.write_text(text[:start] + text[end:])
PY
    nginx -t && systemctl reload nginx
  fi
  rm -f /etc/systemd/system/ovpn-patt-xray.service /etc/systemd/system/ovpn-patt-upload.service
  systemctl daemon-reload
  [ ! -f "$STATE/installed-binary" ] || rm -f /usr/local/bin/ovpn-patt-xray
  rm -rf -- "$STATE"
  echo 'Diagnostic services and location removed; GOST and production Relay left running.'
  exit 0
fi

[ ! -e "$STATE" ] || { echo "$STATE already exists; run status or cleanup first" >&2; exit 2; }
! grep -Fq "$BEGIN" "$SITE" || { echo 'diagnostic nginx location already exists' >&2; exit 2; }
grep -Fq 'location /api/' "$SITE" || { echo 'existing GOST API location not found; refusing to guess topology' >&2; exit 2; }
command -v nginx >/dev/null && command -v python3 >/dev/null && command -v systemctl >/dev/null && command -v ss >/dev/null || { echo 'nginx, python3, systemd, and ss required' >&2; exit 2; }
systemctl is-active --quiet gost || { echo 'existing GOST service is not active' >&2; exit 2; }
for port in 10004 10005; do
  if ss -lnt | grep -Eq "127\\.0\\.0\\.1:${port}[[:space:]]"; then
    echo "diagnostic port $port occupied" >&2; exit 2
  fi
done

NEW_BINARY=0
[ -e /usr/local/bin/ovpn-patt-xray ] || NEW_BINARY=1
python3 "$ROOT/tunnel/install-xray.py" --dest /usr/local/bin/ovpn-patt-xray
/usr/local/bin/ovpn-patt-xray version | head -1 | grep -F 'Xray 26.7.28 ' >/dev/null || {
  [ "$NEW_BINARY" -eq 0 ] || rm -f /usr/local/bin/ovpn-patt-xray
  echo 'incompatible Xray version' >&2; exit 2;
}
install -d -m700 "$STATE"
touch "$STATE/managed"
cp -a "$SITE" "$STATE/site.before.conf"
[ "$NEW_BINARY" -eq 0 ] || touch "$STATE/installed-binary"
rollback() {
  systemctl disable --now ovpn-patt-xray ovpn-patt-upload 2>/dev/null || true
  rm -f /etc/systemd/system/ovpn-patt-xray.service /etc/systemd/system/ovpn-patt-upload.service
  systemctl daemon-reload
  cp -a "$STATE/site.before.conf" "$SITE"
  nginx -t >/dev/null && systemctl reload nginx || true
  [ ! -f "$STATE/installed-binary" ] || rm -f /usr/local/bin/ovpn-patt-xray
  rm -rf -- "$STATE"
}
fail_setup() {
  echo "$1; rolling back diagnostic setup" >&2
  rollback
  trap - ERR INT TERM
  exit 2
}
trap rollback ERR
trap 'rollback; exit 130' INT TERM
UUID=$(python3 -c 'import uuid;print(uuid.uuid4())')
printf '%s\n' "$UUID" > "$STATE/uuid"
chmod 600 "$STATE/uuid"
python3 "$ROOT/core/patt_server.py" render --uuid "$UUID" --domain "$DOMAIN" > "$STATE/xray.json"
chmod 600 "$STATE/xray.json"
/usr/local/bin/ovpn-patt-xray run -test -c "$STATE/xray.json"
install -m755 "$ROOT/core/patt_server.py" "$STATE/upload.py"

cat > /etc/systemd/system/ovpn-patt-xray.service <<UNIT
[Unit]
Description=Relay Patt diagnostic Xray endpoint
After=network.target gost.service
[Service]
ExecStart=/usr/local/bin/ovpn-patt-xray run -c $STATE/xray.json
Restart=on-failure
RestartSec=2
NoNewPrivileges=true
[Install]
WantedBy=multi-user.target
UNIT
cat > /etc/systemd/system/ovpn-patt-upload.service <<UNIT
[Unit]
Description=Relay Patt diagnostic upload receipt
After=network.target
[Service]
ExecStart=/usr/bin/python3 $STATE/upload.py upload
Restart=on-failure
RestartSec=2
NoNewPrivileges=true
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now ovpn-patt-xray ovpn-patt-upload
sleep 1
systemctl is-active --quiet ovpn-patt-xray && systemctl is-active --quiet ovpn-patt-upload || {
  fail_setup 'diagnostic service failed; inspect journalctl -u ovpn-patt-xray'
}

python3 - "$SITE" "$BEGIN" "$END" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1]); text = p.read_text()
needle = '    location / { return 404; }'
if text.count(needle) < 1 or 'listen 443 ssl;' not in text:
    raise SystemExit('unexpected nginx site shape; refusing to patch')
block = f'''    {sys.argv[2]}
    location = /ovpn-patt-test {{
        proxy_pass http://127.0.0.1:10004;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_buffering off;
        proxy_read_timeout 30s;
    }}
    {sys.argv[3]}
'''
head, sep, tail = text.rpartition(needle)
p.write_text(head + block + sep + tail)
PY
if ! nginx -t; then
  fail_setup 'nginx config failed'
fi
systemctl reload nginx
trap - ERR INT TERM
echo "Diagnostic endpoint ready: https://${DOMAIN}/ovpn-patt-test"
echo 'On the client create .state/patt.json with:'
printf '{"domain":"%s","uuid":"%s"}\n' "$DOMAIN" "$UUID"
echo "Cleanup: sudo $ROOT/tunnel/patt-server.sh cleanup $DOMAIN"
