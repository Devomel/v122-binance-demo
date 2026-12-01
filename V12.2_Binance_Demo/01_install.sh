#!/usr/bin/env bash
set -e; cd "$(dirname "$0")"
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest -v test_local
echo INSTALL OK
