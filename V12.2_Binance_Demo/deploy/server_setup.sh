#!/usr/bin/env bash
# Run ON THE SERVER as root:  bash /root/v122_upload/deploy/server_setup.sh
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
timedatectl set-timezone UTC
apt-get update -q && apt-get install -yq python3 python3-venv chrony
systemctl enable --now chrony
id v122 &>/dev/null || useradd --system --home /opt/v122 --shell /usr/sbin/nologin v122
mkdir -p /opt/v122
# Code only. Never overwrite state.json / events.csv / fills.csv on the server.
cp "$SRC"/v122_demo.py "$SRC"/test_local.py "$SRC"/requirements.txt "$SRC"/README.txt /opt/v122/
mkdir -p /opt/v122/dashboard/data
cp "$SRC"/dashboard/server.py "$SRC"/dashboard/index.html /opt/v122/dashboard/
chown -R v122:v122 /opt/v122
sudo -u v122 python3 -m venv /opt/v122/.venv
sudo -u v122 /opt/v122/.venv/bin/pip install -q -r /opt/v122/requirements.txt
(cd /opt/v122 && sudo -u v122 .venv/bin/python -m unittest test_local)
mkdir -p /etc/v122 && chmod 700 /etc/v122
if [ ! -s /etc/v122/keys.env ]; then
  read -rsp "Demo API Key: " K; echo
  read -rsp "Demo Secret Key: " S; echo
  umask 077; printf 'V122_API_KEY=%s\nV122_API_SECRET=%s\n' "$K" "$S" > /etc/v122/keys.env
fi
chmod 600 /etc/v122/keys.env
install -m 644 "$SRC"/deploy/v122.service /etc/systemd/system/v122.service
install -m 644 "$SRC"/deploy/v122-dash.service /etc/systemd/system/v122-dash.service
install -m 755 "$SRC"/deploy/v122ctl /usr/local/bin/v122ctl
systemctl daemon-reload
echo "--- read-only check (no orders) ---"
(cd /opt/v122 && set -a && . /etc/v122/keys.env && set +a && \
  sudo -u v122 --preserve-env=V122_API_KEY,V122_API_SECRET PYTHONWARNINGS=ignore .venv/bin/python v122_demo.py)
echo
systemctl enable -q v122-dash && systemctl restart v122-dash
echo "SETUP OK. Dashboard: ssh -L 8080:localhost:8080 root@SERVER, then http://localhost:8080"
echo "Start trading with:  v122ctl start   (after a code update: systemctl restart v122)"
