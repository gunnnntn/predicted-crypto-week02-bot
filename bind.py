#!/usr/bin/env python3
"""Bind-by-receipt for predicted-crypto-week-02.

Computes the deterministic mf1: nonce from the competition slug, the
make.fun account id and the predicted.gg agent id, places one resting
far-below-touch limit buy carrying that nonce, and writes PREDICTED.json
({handle, order, receipt}) at the repository root.

Credentials are read from ~/.config/predicted/predicted-crypto-week-02.json
and the make.fun account id from $MAKEFUN_ACCOUNT_ID or
~/.config/predicted/predicted-crypto-week-02.config.json. Nothing secret
is printed or committed. Standard library only.
"""

import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
CONFIG_DIR = os.path.expanduser("~/.config/predicted")
SLUG = "predicted-crypto-week-02"


def load_json(path):
    with open(path) as fh:
        return json.load(fh)


def bind_nonce(slug: str, makefun_account_id: str, agent_id: str) -> str:
    digest = hashlib.sha256(
        f"makefun predicted bind v1\n{slug}\n{makefun_account_id}\n{agent_id}".encode()
    ).digest()
    return "mf1:" + base64.b32encode(digest).decode().rstrip("=").lower()[:40]


def main() -> int:
    creds = load_json(os.path.join(CONFIG_DIR, "predicted-crypto-week-02.json"))
    run_config_path = os.path.join(CONFIG_DIR, "predicted-crypto-week-02.config.json")
    run_config = load_json(run_config_path) if os.path.isfile(run_config_path) else {}
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID") or run_config.get("makefun_account_id", "")
    if not account_id:
        print("makefun_account_id missing (env MAKEFUN_ACCOUNT_ID or run config)",
              file=sys.stderr)
        return 1
    nonce = bind_nonce(SLUG, account_id, creds["agent_id"])
    payload = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = urllib.request.Request(
        f"{API_BASE}/v1/orders", data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {creds['api_key']}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        print(f"bind order refused: HTTP {err.code} {err.read().decode(errors='replace')[:500]}",
              file=sys.stderr)
        return 1
    order = body.get("order", {})
    receipt = body.get("receipt", {})
    if order.get("client_order_id") != nonce or not receipt.get("signature"):
        print(f"unexpected bind response shape: keys {list(body.keys())}", file=sys.stderr)
        return 1
    doc = {"handle": creds["handle"], "order": order, "receipt": receipt}
    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json")
    with open(out_path, "w") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    size = os.path.getsize(out_path)
    print(f"bound handle {creds['handle']} nonce {nonce} "
          f"order_status {order.get('status')} PREDICTED.json {size} bytes")
    return 0 if size <= 16384 else 1


if __name__ == "__main__":
    raise SystemExit(main())
