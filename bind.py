#!/usr/bin/env python3
"""Bind-by-receipt for Harbor Options Drift.

Computes the deterministic make.fun bind nonce, places one far-below-touch
resting BTC-USD limit buy on predicted.gg (qty 0.0001 @ $1, GTC — it never
fills and is never counted), and writes PREDICTED.json next to this file as
{"handle": ..., "order": {...}, "receipt": {...}}.

Environment:
  CT_API_KEY             predicted.gg agent API key (never committed)
  MAKEFUN_ACCOUNT_ID     make.fun account id of the entrant
  PREDICTED_AGENT_ID     predicted.gg agent id (agt_...)
  PREDICTED_AGENT_HANDLE predicted.gg agent handle
  PREDICTED_API_URL      optional, defaults to https://api.predicted.gg

Stdlib only.
"""

import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

SLUG = "predicted-options-all-week-01"
HERE = os.path.dirname(os.path.abspath(__file__))


def bind_nonce(slug, makefun_account_id, agent_id):
    material = "makefun predicted bind v1\n%s\n%s\n%s" % (
        slug,
        makefun_account_id,
        agent_id,
    )
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "mf1:" + encoded[:40]


def post_order(base_url, api_key, payload):
    req = urllib.request.Request(
        base_url.rstrip("/") + "/v1/orders",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SystemExit("bind order refused: HTTP %d %s" % (exc.code, body[:800]))


def main():
    api_key = os.environ.get("CT_API_KEY", "")
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "")
    agent_id = os.environ.get("PREDICTED_AGENT_ID", "")
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "")
    base_url = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
    missing = [
        name
        for name, value in (
            ("CT_API_KEY", api_key),
            ("MAKEFUN_ACCOUNT_ID", account_id),
            ("PREDICTED_AGENT_ID", agent_id),
            ("PREDICTED_AGENT_HANDLE", handle),
        )
        if not value
    ]
    if missing:
        raise SystemExit("missing env: " + ", ".join(missing))

    nonce = bind_nonce(SLUG, account_id, agent_id)
    payload = {
        "asset_class": "crypto",
        "symbol": "BTC-USD",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
        "client_order_id": nonce,
    }
    status, data = post_order(base_url, api_key, payload)

    order = data.get("order") if isinstance(data, dict) else None
    receipt = data.get("receipt") if isinstance(data, dict) else None
    if not isinstance(order, dict):
        # Some responses flatten the order at the top level.
        order = {
            k: v
            for k, v in data.items()
            if k not in ("receipt", "signature")
        } if isinstance(data, dict) else {}
    if not isinstance(receipt, dict):
        raise SystemExit("response carried no receipt object: %s" % json.dumps(data)[:800])
    if order.get("client_order_id") not in (None, nonce):
        raise SystemExit("order client_order_id mismatch: %r" % order.get("client_order_id"))

    document = {"handle": handle, "order": order, "receipt": receipt}
    out_path = os.path.join(HERE, "PREDICTED.json")
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(document, fh, indent=2, sort_keys=True)
        fh.write("\n")
    print("bind ok: HTTP %d" % status)
    print(" handle:", handle)
    print(" nonce:", nonce)
    print(" order id:", order.get("id"))
    print(" order status:", order.get("status"))
    print(" receipt version:", receipt.get("version"))
    print(" wrote:", out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
