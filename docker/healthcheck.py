"""Docker HEALTHCHECK: GET http://127.0.0.1:$ARRJANITOR_PORT/api/v1/health, exit 0 only on 200 + status ok."""

import json
import os
import sys
import urllib.request

port = int(os.environ.get("ARRJANITOR_PORT", "8484"))
url = f"http://127.0.0.1:{port}/api/v1/health"
try:
    with urllib.request.urlopen(url, timeout=4) as resp:  # noqa: S310 - fixed loopback http URL
        ok = resp.status == 200 and json.load(resp).get("status") == "ok"
except Exception as exc:  # noqa: BLE001
    print(f"unhealthy: {exc.__class__.__name__}", file=sys.stderr)
    sys.exit(1)
sys.exit(0 if ok else 1)
