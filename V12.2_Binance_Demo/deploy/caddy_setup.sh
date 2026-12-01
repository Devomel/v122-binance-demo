#!/usr/bin/env bash
# Run ON THE SERVER as root.
#   bash caddy_setup.sh                 -> install Caddy + create dashboard password (no site yet)
#   bash caddy_setup.sh bot.example.com -> publish dashboard at https://bot.example.com (HTTPS + password)
#   NEW_PASSWORD=1 bash caddy_setup.sh bot.example.com -> also rotate the password
set -euo pipefail
DOMAIN="${1:-}"; USER_NAME="${DASH_USER:-admin}"
HASH_FILE=/etc/v122/dash_password.hash

if ! command -v caddy >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get install -yq debian-keyring debian-archive-keyring apt-transport-https curl gnupg >/dev/null
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -q >/dev/null && apt-get install -yq caddy >/dev/null
fi
caddy version

mkdir -p /etc/v122
if [ ! -s "$HASH_FILE" ] || [ -n "${NEW_PASSWORD:-}" ]; then
  PASS=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
  caddy hash-password --plaintext "$PASS" > "$HASH_FILE"
  chmod 640 "$HASH_FILE"; chgrp caddy "$HASH_FILE"
  echo "=============================================="
  echo " Dashboard login:    $USER_NAME"
  echo " Dashboard password: $PASS"
  echo " (shown once; only the hash is stored on the server)"
  echo "=============================================="
fi

if [ -z "$DOMAIN" ]; then
  printf '# Dashboard site is added by: caddy_setup.sh <domain>\n' > /etc/caddy/Caddyfile
  systemctl reload caddy || systemctl restart caddy
  echo "Caddy installed. Next: add DNS A record, open TCP 80/443, then run: bash caddy_setup.sh <domain>"
  exit 0
fi

HASH=$(cat "$HASH_FILE")
cat > /etc/caddy/Caddyfile <<EOF
$DOMAIN {
	basic_auth {
		$USER_NAME $HASH
	}
	reverse_proxy 127.0.0.1:8080 {
		flush_interval -1
	}
	header {
		Strict-Transport-Security "max-age=31536000"
		X-Frame-Options DENY
		-Server
	}
	log {
		output file /var/log/caddy/v122-access.log {
			roll_size 10mb
			roll_keep 3
		}
	}
}
EOF
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null
chown -R caddy:caddy /var/log/caddy  # validate runs as root and may create the log file
systemctl reload caddy || systemctl restart caddy
echo "Published: https://$DOMAIN  (certificate is issued on first request; ports 80/443 must be open)"
