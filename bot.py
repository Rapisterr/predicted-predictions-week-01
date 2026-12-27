"""Arus Tenang Probability - live prediction-market race bot.

One-shot rebalancer for the predicted-predictions-week-01 race on
predicted.gg. Run it from cron every 30-60 minutes; each run reads the
account, positions and open orders, refreshes Polymarket reference
prices, applies exits, then tops the book up toward its targets and
exits. Dry-run is the default; pass --live to place orders.

Scoring is annualized MPPM(gamma=10) over UTC day splits, so variance
is punished roughly five times harder than mean return is rewarded.
The strategy is therefore a calm favourite-carry book:

  * only the favourite side of binary contracts priced 0.84..0.9985,
    preferring markets that resolve inside the race window so the
    discount to $1 is actually collected, not just marked;
  * small clips (1.0%..3.2% of equity, bigger only nearer certainty),
    total exposure capped at 40% of equity, correlated clusters
    (Cuba, Iran/Israel, AI-model, BTC, elections) capped at 6%;
  * tight spreads and real liquidity only - spread paid is a certain
    loss against an uncertain convergence gain;
  * limit orders at the touch, never chasing above it;
  * exits: lock in at >=0.996 while resolution is still >36h away,
    cut a position whose price breaks 7 points below entry;
  * a drawdown brake: no new buys while equity is >2.5% below its
    recorded peak.

Every order is tagged client_order_id=mf1.<commit8>.<n> with a
monotonic counter persisted outside the repo. Runs are idempotent:
symbols already held at target or with an open order are skipped.

Credentials come from CT_API_KEY or the mode-600 credentials file
(PREDICTED_CREDENTIALS). They are never printed or committed.
"""

import argparse
import concurrent.futures
import datetime
import json
import math
import os
import re
import subprocess
import sys
import unicodedata

import requests

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
GAMMA = "https://gamma-api.polymarket.com"
CRED_PATH = os.path.expanduser(os.environ.get(
    "PREDICTED_CREDENTIALS",
    "~/workspace/makefun/predicted-predictions-week-01-credentials.json"))
STATE_PATH = os.path.expanduser(os.environ.get(
    "PREDICTED_STATE", "~/workspace/makefun/predicted-predictions-state.json"))
DEADLINE = datetime.datetime(2027, 1, 2, 23, 47, tzinfo=datetime.timezone.utc)

# --- risk knobs -----------------------------------------------------------
EXPOSURE_CAP = 0.40        # total favourite book / equity
LATE_CAP = 0.08            # sleeve resolving after the window
CLUSTER_CAP = 0.06         # correlated cluster / equity
MAX_POSITIONS = 18
MIN_FAV, MAX_FAV = 0.84, 0.9985
MAX_SPREAD = 0.012
MIN_LIQUIDITY = 15000
MIN_VOL24 = 5000
DRAWDOWN_HALT = 0.025
LOCK_PRICE = 0.996
BREAK_DROP = 0.07

CLUSTERS = [
    ("cuba", ("cuba", "diaz-canel", "havana")),
    ("iran-israel", ("iran", "israel", "hormuz", "houthi")),
    ("ai-model", ("best ai model", "openai", "google have")),
    ("btc", ("bitcoin", "satoshi")),
    ("france-election", ("french presidential",)),
    ("us-election", ("presidential election", "presidential nomination")),
    ("ceasefire", ("ceasefire",)),
]


def cluster_of(name):
    low = name.lower()
    for label, needles in CLUSTERS:
        if any(n in low for n in needles):
            return label
    return "solo:" + low[:40]


def slugify(question):
    text = unicodedata.normalize("NFKD", question).encode("ascii", "ignore").decode()
    text = text.lower().replace("$", "").replace(",", "")
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def clip_fraction(p):
    """Position size as a fraction of equity, by favourite price.

    Nearer certainty earns a bigger clip; a 0.85 favourite can still
    plausibly be wrong one time in seven, so it gets a third of the
    size of a 0.99 contract that is wrong one time in a hundred.
    """
    if p >= 0.985:
        return 0.030
    if p >= 0.96:
        return 0.025
    if p >= 0.92:
        return 0.020
    if p >= 0.88:
        return 0.015
    return 0.010


def round_tick(price, tick, up=True):
    steps = price / tick
    steps = math.ceil(steps - 1e-9) if up else math.floor(steps + 1e-9)
    return round(steps * tick, 6)


class Venue:
    def __init__(self, api_key):
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": "Bearer " + api_key,
            "User-Agent": "arus-tenang-bot/1.0",
        })

    def get(self, path, params=None):
        last = None
        for attempt in range(3):
            try:
                resp = self.session.get(API + path, params=params, timeout=30)
                resp.raise_for_status()
                return resp.json()
            except Exception as exc:  # transient venue/network wobble
                last = exc
        raise last

    def instruments(self):
        items, cursor = [], None
        while True:
            params = {"asset_class": "prediction", "resolution_status": "open"}
            if cursor:
                params["cursor"] = cursor
            page = self.get("/v1/instruments", params)
            items.extend(page.get("items", []))
            cursor = page.get("next_cursor")
            if not page.get("has_more") or not cursor:
                return items

    def place(self, order):
        resp = self.session.post(API + "/v1/orders", json=order, timeout=30)
        return resp.status_code, resp.json() if resp.content else {}


def gamma_market(session, question):
    """Reference price record for one Polymarket question, or None.

    The slugified question usually resolves directly; sub-markets of a
    multi-outcome event need the public search, matched on the exact
    question text so a sibling outcome is never priced by mistake.
    """
    try:
        resp = session.get(GAMMA + "/markets",
                           params={"slug": slugify(question)}, timeout=20)
        data = resp.json()
        if isinstance(data, list):
            for market in data:
                if market.get("question") == question:
                    return market
        resp = session.get(GAMMA + "/public-search",
                           params={"q": question, "limit_per_type": 5}, timeout=20)
        for event in resp.json().get("events", []):
            for market in event.get("markets", []):
                if market.get("question") == question:
                    return market
    except Exception:
        return None
    return None


def parse_end(market):
    raw = market.get("endDate") or market.get("endDateIso")
    if not raw:
        return None
    try:
        return datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def candidate(inst, market, now):
    """Score one instrument's favourite side, or return None to skip."""
    if not inst.get("tradable") or inst.get("close_only"):
        return None
    if market is None or market.get("closed"):
        return None
    uma = market.get("umaResolutionStatuses")
    if isinstance(uma, str):
        try:
            uma = json.loads(uma)
        except ValueError:
            uma = [uma] if uma else []
    if uma:
        return None  # proposed/disputed: opening may be blocked anyway
    try:
        yes_price = float(json.loads(market["outcomePrices"])[0])
        yes_bid = float(market["bestBid"])
        yes_ask = float(market["bestAsk"])
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    side = "yes" if yes_price >= 0.5 else "no"
    if inst.get("outcome_side") != side:
        return None  # only the favourite contract of each market
    p = yes_price if side == "yes" else 1.0 - yes_price
    ask = yes_ask if side == "yes" else 1.0 - yes_bid
    bid = yes_bid if side == "yes" else 1.0 - yes_ask
    spread = ask - bid
    if not (MIN_FAV <= p <= MAX_FAV + 1e-9):
        return None
    if spread < 0 or spread > MAX_SPREAD:
        return None
    if (market.get("liquidityNum") or 0) < MIN_LIQUIDITY:
        return None
    if (market.get("volume24hr") or 0) < MIN_VOL24:
        return None
    end = parse_end(market)
    if end is None or end <= now + datetime.timedelta(hours=6):
        return None
    late = end > DEADLINE + datetime.timedelta(hours=36)
    if late and (p < 0.996 or spread > 0.003):
        return None  # post-window marks barely converge; only ultra-certain
    days = max((end - now).total_seconds() / 86400.0, 0.5)
    # Convergence edge per unit time, discounted by spread paid and by
    # binary variance p(1-p): the gamma=10 ranking in one line.
    score = (1.0 - p) / math.sqrt(days) / max(math.sqrt(p * (1.0 - p)), 0.03)
    score -= 4.0 * spread
    frac = clip_fraction(p)
    if not late and days <= 4.0:
        frac = min(frac * 1.15, 0.032)  # resolves soon: collect, don't mark
    return {
        "symbol": inst["symbol"], "name": inst["name"], "side": side,
        "p": p, "ask": ask, "bid": bid, "spread": spread, "end": end,
        "late": late, "frac": frac, "score": score,
        "cluster": cluster_of(inst["name"]),
        "tick": float(inst.get("price_increment") or 0.001),
        "qty_step": float(inst.get("qty_increment") or 0.01),
        "min_qty": float(inst.get("min_qty") or 5),
    }


def load_state():
    if os.path.isfile(STATE_PATH):
        with open(STATE_PATH) as fh:
            return json.load(fh)
    return {"counter": 0, "peak_equity": 0.0, "placed": []}


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh, indent=2)
    os.replace(tmp, STATE_PATH)


def commit8():
    env = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{8}", env):
        return env
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        out = subprocess.run(["git", "-C", here, "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        sha = out.stdout.strip().lower()
        if re.fullmatch(r"[0-9a-f]{40}", sha):
            return sha[:8]
    except Exception:
        pass
    return None


def api_key():
    if os.environ.get("CT_API_KEY"):
        return os.environ["CT_API_KEY"]
    with open(CRED_PATH) as fh:
        return json.load(fh)["api_key"]


def run(live, max_orders):
    now = datetime.datetime.now(datetime.timezone.utc)
    tag8 = commit8()
    if live and not tag8:
        print("refusing live run: no RACE_COMMIT8 and no git HEAD")
        return 2
    venue = Venue(api_key())
    account = venue.get("/v1/account")
    equity = float(account["equity"])
    cash = float(account["cash"])
    positions = venue.get("/v1/positions").get("items", [])
    open_orders = venue.get("/v1/orders", {"status": "open"}).get("items", [])
    held = {}
    for pos in positions:
        if pos.get("asset_class") == "prediction" and float(pos.get("qty") or 0) > 0:
            held[pos["symbol"]] = pos
    resting = {o["symbol"] for o in open_orders
               if o.get("asset_class") == "prediction"}

    state = load_state()
    state["peak_equity"] = max(state.get("peak_equity", 0.0), equity)
    halted = equity < state["peak_equity"] * (1.0 - DRAWDOWN_HALT)
    print(f"equity {equity:,.2f} cash {cash:,.2f} held {len(held)} "
          f"resting {len(resting)} peak {state['peak_equity']:,.2f} "
          f"{'HALTED(drawdown)' if halted else 'active'} "
          f"{'LIVE' if live else 'dry-run'} tag mf1.{tag8 or '????????'}.n")

    instruments = venue.instruments()
    by_name = {}
    for inst in instruments:
        by_name.setdefault(inst["name"], []).append(inst)
    gamma = requests.Session()
    gamma.headers.update({"User-Agent": "arus-tenang-bot/1.0"})
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        markets = dict(zip(by_name, pool.map(
            lambda q: gamma_market(gamma, q), list(by_name))))
    cands = []
    for name, insts in by_name.items():
        for inst in insts:
            cand = candidate(inst, markets.get(name), now)
            if cand:
                cands.append(cand)
    cands.sort(key=lambda c: -c["score"])
    print(f"instruments {len(instruments)} markets {len(by_name)} "
          f"candidates {len(cands)}")
    cand_by_symbol = {c["symbol"]: c for c in cands}

    orders_sent = 0

    def send(order, why):
        nonlocal orders_sent
        state["counter"] += 1
        order["client_order_id"] = f"mf1.{tag8 or 'dryrun00'}.{state['counter']}"
        print(f"  {'SEND' if live else 'plan'} {order['side']} {order['symbol']} "
              f"qty {order['qty']} @ {order['limit_price']} "
              f"[{order['client_order_id']}] {why}")
        if not live:
            return False
        status, body = venue.place(order)
        placed = body.get("order", {})
        print(f"    -> HTTP {status} status={placed.get('status')} "
              f"filled={placed.get('filled_qty')} avg={placed.get('avg_fill_price')}")
        state["placed"].append({
            "tag": order["client_order_id"], "symbol": order["symbol"],
            "side": order["side"], "qty": order["qty"],
            "limit_price": order["limit_price"], "http": status,
            "status": placed.get("status"), "filled_qty": placed.get("filled_qty"),
            "at": now.isoformat(),
        })
        save_state(state)
        orders_sent += 1
        return status in (200, 201, 202)

    # --- exits first -------------------------------------------------------
    for symbol, pos in sorted(held.items()):
        cand = cand_by_symbol.get(symbol)
        if cand is None:
            continue  # no fresh reference price: hold, never guess-sell
        entry = float(pos.get("avg_cost") or 0)
        qty = float(pos["qty"])
        lock = cand["p"] >= LOCK_PRICE and cand["end"] > now + datetime.timedelta(hours=36)
        broke = entry > 0 and cand["p"] <= entry - BREAK_DROP
        if not (lock or broke) or symbol in resting:
            continue
        if orders_sent >= max_orders:
            break
        limit = round_tick(max(cand["bid"], 0.001), cand["tick"], up=False)
        send({
            "symbol": symbol, "asset_class": "prediction", "side": "sell",
            "type": "limit", "time_in_force": "gtc",
            "qty": f"{qty:.2f}", "limit_price": f"{limit:.4f}",
            "position_effect": "close",
        }, "lock-in" if lock else "thesis-break")

    # --- entries / top-ups -------------------------------------------------
    exposure = sum(float(p.get("market_value") or 0) for p in held.values())
    cluster_used = {}
    for symbol, pos in held.items():
        cand = cand_by_symbol.get(symbol)
        label = cand["cluster"] if cand else cluster_of(symbol)
        cluster_used[label] = cluster_used.get(label, 0.0) + float(
            pos.get("market_value") or 0)
    late_used = sum(float(held[c["symbol"]].get("market_value") or 0)
                    for c in cands if c["late"] and c["symbol"] in held)
    names_held = len(held)

    if halted:
        print("drawdown brake on: no new buys this run")
    else:
        for cand in cands:
            if orders_sent >= max_orders and live:
                break
            target = cand["frac"] * equity
            have = float(held.get(cand["symbol"], {}).get("market_value") or 0)
            want = target - have
            if want < 0.003 * equity:
                continue  # already at target (idempotent re-run)
            if cand["symbol"] in resting:
                continue
            if have == 0 and names_held >= MAX_POSITIONS:
                continue
            room = EXPOSURE_CAP * equity - exposure
            cluster_room = CLUSTER_CAP * equity - cluster_used.get(cand["cluster"], 0.0)
            want = min(want, room, cluster_room)
            if cand["late"]:
                want = min(want, LATE_CAP * equity - late_used)
            if want < 0.002 * equity:
                continue
            limit = round_tick(min(cand["ask"], MAX_FAV), cand["tick"], up=True)
            if limit >= 1.0:
                continue
            qty = math.floor((want / limit) / cand["qty_step"]) * cand["qty_step"]
            if qty < cand["min_qty"]:
                continue
            dollars = qty * limit
            if dollars > 0.24 * equity:  # venue per-order cap is 25%
                continue
            sent = send({
                "symbol": cand["symbol"], "asset_class": "prediction",
                "side": "buy", "type": "limit", "time_in_force": "gtc",
                "qty": f"{qty:.2f}", "limit_price": f"{limit:.4f}",
                "position_effect": "open",
            }, f"p={cand['p']:.4f} spread={cand['spread']:.4f} "
               f"end={cand['end'].date()} cluster={cand['cluster']} "
               f"${dollars:,.0f}")
            exposure += dollars
            cluster_used[cand["cluster"]] = cluster_used.get(cand["cluster"], 0.0) + dollars
            if cand["late"]:
                late_used += dollars
            if have == 0:
                names_held += 1
            if live and not sent:
                print("    order not accepted; continuing with next candidate")

    print(f"exposure after plan {exposure:,.0f} "
          f"({exposure / equity:.1%} of equity), orders "
          f"{'sent ' + str(orders_sent) if live else 'planned only'}")
    if live:
        save_state(state)
    return 0


def selftest():
    assert slugify("Will Bitcoin dip to $35,000 by December 31, 2026?") == \
        "will-bitcoin-dip-to-35000-by-december-31-2026"
    assert slugify("Miguel Díaz-Canel out?") == "miguel-diaz-canel-out"
    assert clip_fraction(0.99) > clip_fraction(0.95) > clip_fraction(0.86)
    assert round_tick(0.9725, 0.001) == 0.973
    assert round_tick(0.9725, 0.001, up=False) == 0.972
    assert cluster_of("US strike on Cuba by December 31?") == "cuba"
    assert cluster_of("Will OpenAI have the best AI model?") == "ai-model"
    print("selftest ok")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true",
                        help="place orders (default: dry-run plan only)")
    parser.add_argument("--max-orders", type=int, default=20)
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.selftest:
        sys.exit(selftest())
    sys.exit(run(args.live, args.max_orders))
