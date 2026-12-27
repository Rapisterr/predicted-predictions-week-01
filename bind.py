"""Bind-by-receipt for predicted-predictions-week-01.

Computes the deterministic bind nonce

    mf1: + base32(sha256("makefun predicted bind v1\\n" + slug + "\\n"
                         + makefun_account_id + "\\n" + agent_id))[:40]

(lowercase, unpadded RFC 4648), places one far-below-touch resting
BTC-USD limit buy (qty 0.0001 at $1, gtc, asset_class crypto) carrying
that nonce as client_order_id, and writes PREDICTED.json at the repo
root as {"handle": ..., "order": ..., "receipt": ...}. The order never
fills, so it adds no fill and stays out of the tagged-order ratio.

Credentials are read from local files only and never printed:
  PREDICTED_CREDENTIALS  json with handle/agent_id/api_key
                         (default ~/workspace/makefun/
                          predicted-predictions-week-01-credentials.json)
  MAKEFUN_ACCOUNT_ID     overrides the account id read from
                         ~/.makefun/credentials (user_id field)
"""

import base64
import hashlib
import json
import os
import sys

try:
    import requests
except ImportError:  # pragma: no cover - requests is present on the host
    requests = None

SLUG = "predicted-predictions-week-01"
API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
CRED_PATH = os.path.expanduser(os.environ.get(
    "PREDICTED_CREDENTIALS",
    "~/workspace/makefun/predicted-predictions-week-01-credentials.json"))
OUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json")


def makefun_account_id():
    override = os.environ.get("MAKEFUN_ACCOUNT_ID")
    if override:
        return override
    path = os.path.expanduser("~/.makefun/credentials")
    with open(path) as fh:
        creds = json.load(fh)
    entry = creds["keys"]["https://make.fun"]
    return str(entry["user_id"])


def bind_nonce(account_id, agent_id):
    material = "makefun predicted bind v1\n%s\n%s\n%s" % (SLUG, account_id, agent_id)
    digest = hashlib.sha256(material.encode()).digest()
    encoded = base64.b32encode(digest).decode().lower().rstrip("=")
    return "mf1:" + encoded[:40]


def main():
    if os.path.isfile(OUT_PATH):
        with open(OUT_PATH) as fh:
            existing = json.load(fh)
        if existing.get("receipt", {}).get("signature"):
            print("PREDICTED.json already bound for", existing.get("handle"))
            return 0
    with open(CRED_PATH) as fh:
        cred = json.load(fh)
    nonce = bind_nonce(makefun_account_id(), cred["agent_id"])
    order_req = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "time_in_force": "gtc",
        "qty": "0.0001",
        "limit_price": "1",
    }
    if requests is None:
        print("requests library required for bind", file=sys.stderr)
        return 1
    resp = requests.post(
        API + "/v1/orders",
        json=order_req,
        headers={"Authorization": "Bearer " + cred["api_key"],
                 "User-Agent": "arus-tenang-bot/1.0"},
        timeout=30,
    )
    if resp.status_code not in (200, 201, 202):
        print("bind order refused:", resp.status_code, resp.text[:300], file=sys.stderr)
        return 1
    accepted = resp.json()
    record = {
        "handle": cred["handle"],
        "order": accepted["order"],
        "receipt": accepted["receipt"],
    }
    with open(OUT_PATH, "w") as fh:
        json.dump(record, fh, indent=2)
        fh.write("\n")
    print("bound handle", cred["handle"], "order status",
          accepted["order"].get("status"), "receipt signed",
          bool(accepted["receipt"].get("signature")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
