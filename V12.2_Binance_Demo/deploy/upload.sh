#!/usr/bin/env bash
# Run LOCALLY:  ./deploy/upload.sh root@SERVER_IP
set -euo pipefail
[ $# -eq 1 ] || { echo "usage: $0 root@SERVER_IP"; exit 1; }
cd "$(dirname "$0")/.."
ssh "$1" 'mkdir -p /root/v122_upload/deploy /root/v122_upload/dashboard'
scp v122_demo.py test_local.py requirements.txt README.txt "$1":/root/v122_upload/
scp deploy/v122.service deploy/v122-dash.service deploy/server_setup.sh deploy/caddy_setup.sh deploy/v122ctl "$1":/root/v122_upload/deploy/
scp dashboard/server.py dashboard/index.html "$1":/root/v122_upload/dashboard/
echo "Uploaded. Now: ssh $1 'bash /root/v122_upload/deploy/server_setup.sh'"
