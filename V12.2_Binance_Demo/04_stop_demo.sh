#!/usr/bin/env bash
cd "$(dirname "$0")"
echo "This requests cancellation and closing of managed DEMO trades at market."
read -rp "Type STOP to confirm: " c
[ "${c^^}" = "STOP" ] || exit 0
touch STOP
echo "Stop requested. Keep the bot open until STOP_COMPLETE appears."
