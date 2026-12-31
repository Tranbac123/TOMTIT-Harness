#!/bin/sh
# Runs tests/browser_smoke.py inside the official task image: no network, only the installed browser.
# Usage: tests/browser_smoke.sh <task image>
set -e
cd "$(dirname "$0")/.."
COPYFILE_DISABLE=1 tar --no-xattrs -c kit/tomtit tests/browser_smoke.py | docker run --rm -i --platform linux/amd64 --network none --add-host shop.local:127.0.0.1 "$1" \
  sh -c 'mkdir -p /harness && tar -x -C /harness && cd / && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/harness/kit python3 /harness/tests/browser_smoke.py'
