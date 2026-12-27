#!/usr/bin/env python3
"""Harbor Options Drift — low-variance long-premium options bot for predicted.gg.

Race: predicted-options-all-week-01 (options only, MPPM gamma=10, 252/yr).
The variance penalty at gamma=10 is steep, so this bot trades like a harbor,
not a speedboat: a small, diversified book of long option premium whose worst
case is known up front (the premium paid), delta-balanced across calls and
puts, and never leveraged.

Book construction
  * Deribit BTC/ETH options (24/7), expiry 29 Jan 2027 (after the deadline):
    one call ~12% above spot and one put ~12% below spot per underlying,
    quoted from Deribit's public ticker API. Equal premium per leg keeps the
    book roughly delta-balanced; far-OTM strikes keep premium (and therefore
    maximum loss) small while retaining convexity to a large move.
  * At least one US listed option (OCC symbol, expiry >= 15 Jan 2027, one
    contract) bought during the NYSE regular session so the window is signed
    on the NYSE trading-day grid. US quotes come from REFERENCE_PRICES
    (JSON {symbol: price}) or PRICE_FEED_URL (JSON mapping); predicted.gg
    serves no quotes of its own. Without a quote the US leg is planned but
    not sent.
  * Sizing: total premium at risk <= 1.5% of equity, <= 0.4% per contract.

Risk controls
  * Per-position stop: sell if the bid falls to 50% of entry premium.
  * Daily halt: no new buys after equity drops 0.5% from the day's start.
  * Rotation every >= 20 hours: trim half of each Deribit leg and re-enter
    at fresh strikes, which also keeps the tagged-fill count healthy.
  * Flatten everything after 2027-01-04T19:00:00Z, ahead of the deadline.

Order tagging: every race order carries client_order_id "mf1.<commit8>.<n>"
with a persistent counter in the state file (BOT_STATE, outside the repo).

Safety: dry-run by default. Orders are sent only when LIVE=1. ONCE=1 runs a
single pass; otherwise the bot loops every BOT_INTERVAL_SEC (default 900).

Environment:
  CT_API_KEY        predicted.gg agent API key (required, never committed)
  RACE_COMMIT8      first 8 hex chars of the submitted commit (required live)
  PREDICTED_API_URL defaults to https://api.predicted.gg
  BOT_STATE         state file path (default ~/.harbor-options-drift.json)
  LIVE=1            actually send orders (default: dry-run plan only)
  ONCE=1            single pass, then exit
  REFERENCE_PRICES  JSON map of OCC symbol -> reference price (US leg quotes)
  PRICE_FEED_URL    URL returning a JSON map of symbol -> price
  US_OPTION_SYMBOL  preferred OCC symbol for the US leg

Stdlib only.
"""

import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, time as dtime, timezone
from zoneinfo import ZoneInfo

API_URL = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
API_KEY = os.environ.get("CT_API_KEY", "")
COMMIT8 = os.environ.get("RACE_COMMIT8", "")
LIVE = os.environ.get("LIVE") == "1"
ONCE = os.environ.get("ONCE") == "1"
STATE_PATH = os.environ.get(
    "BOT_STATE", os.path.expanduser("~/.harbor-options-drift.json")
)
INTERVAL = int(os.environ.get("BOT_INTERVAL_SEC", "900"))

TOTAL_PREMIUM_FRAC = 0.015   # <= 1.5% of equity in premium at risk
PER_CONTRACT_FRAC = 0.004    # <= 0.4% of equity per contract
STOP_FRAC = 0.50             # exit a leg at -50% of entry premium
DAILY_HALT_FRAC = 0.005      # no new buys after -0.5% equity on the day
ROTATE_AFTER_SEC = 20 * 3600
FLATTEN_AFTER = datetime(2027, 1, 4, 19, 0, tzinfo=timezone.utc)
DERIBIT_EXPIRY = "29JAN27"
NYSE_HOLIDAYS = {"2027-01-01"}
# (underlying label, Deribit index, strike grid step, qty step)
DERIBIT_LEGS = (
    ("BTC", "btc_usdc", 1000.0, 0.01),
    ("ETH", "eth_usdc", 50.0, 0.1),
)


def log(message):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print("[%s] %s" % (stamp, message), flush=True)


# ---------------------------------------------------------------- HTTP layer

class PolicyDenied(Exception):
    pass


def http_json(method, url, payload=None, auth=False, retries=3):
    """JSON HTTP with retry on network errors and 5xx; 4xx is terminal."""
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if auth:
        headers["Authorization"] = "Bearer " + API_KEY
    last_error = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", errors="replace")
            if exc.code == 403 and "policy_denied" in text:
                raise PolicyDenied(text[:500])
            if exc.code < 500:
                return exc.code, {"error": text[:500]}
            last_error = "HTTP %d %s" % (exc.code, text[:200])
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = str(exc)
        if attempt < retries - 1:
            time.sleep(2 ** attempt)
    raise RuntimeError("request failed after %d tries: %s %s (%s)"
                       % (retries, method, url, last_error))


def api(method, path, payload=None):
    return http_json(method, API_URL + path, payload, auth=True)


# ------------------------------------------------------------------- state

def load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as fh:
            state = json.load(fh)
        if isinstance(state, dict):
            return state
    except (OSError, json.JSONDecodeError):
        pass
    return {"counter": 0, "entries": {}, "last_rotation": 0,
            "day": "", "day_start_equity": None, "us_leg_done": False}


def save_state(state):
    directory = os.path.dirname(os.path.abspath(STATE_PATH))
    os.makedirs(directory, exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, STATE_PATH)


# ------------------------------------------------------------------ market

def deribit_index(index_name):
    _, data = http_json(
        "GET",
        "https://www.deribit.com/api/v2/public/get_index_price?index_name=" + index_name,
    )
    return float(data["result"]["index_price"])


def deribit_ticker(instrument):
    _, data = http_json(
        "GET",
        "https://www.deribit.com/api/v2/public/ticker?instrument_name=" + instrument,
    )
    result = data.get("result") or {}
    greeks = result.get("greeks") or {}
    return {
        "bid": result.get("best_bid_price"),
        "ask": result.get("best_ask_price"),
        "delta": greeks.get("delta"),
        "index": result.get("index_price"),
    }


def round_strike(value, step):
    return int(round(value / step) * step)


def us_quotes():
    """Reference quotes for OCC symbols from env / feed URL (may be empty)."""
    quotes = {}
    raw = os.environ.get("REFERENCE_PRICES", "")
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                quotes.update({str(k): float(v) for k, v in parsed.items()})
        except (json.JSONDecodeError, TypeError, ValueError):
            log("REFERENCE_PRICES is not a JSON price map; ignoring")
    feed = os.environ.get("PRICE_FEED_URL", "")
    if feed:
        try:
            _, data = http_json("GET", feed)
            if isinstance(data, dict):
                quotes.update({str(k): float(v) for k, v in data.items()
                               if isinstance(v, (int, float))})
        except Exception as exc:  # feed is advisory; never crash the pass
            log("PRICE_FEED_URL fetch failed: %s" % exc)
    return quotes


def nyse_open(now_utc):
    eastern = now_utc.astimezone(ZoneInfo("America/New_York"))
    if eastern.weekday() >= 5:
        return False
    if eastern.strftime("%Y-%m-%d") in NYSE_HOLIDAYS:
        return False
    return dtime(9, 30) <= eastern.time() < dtime(16, 0)


# ------------------------------------------------------------------ account

def account_equity():
    status, data = api("GET", "/v1/account")
    if status != 200:
        raise RuntimeError("GET /v1/account -> %d %s" % (status, data))
    for domain in data.get("domains", []):
        if domain.get("domain") == "equities_options":
            return float(domain["domain_equity"])
    return float(data.get("cash", 0))


def open_positions():
    status, data = api("GET", "/v1/positions")
    if status != 200:
        raise RuntimeError("GET /v1/positions -> %d %s" % (status, data))
    positions = {}
    for item in data.get("items", []):
        symbol = item.get("symbol")
        qty = item.get("qty", item.get("quantity", item.get("net_qty", 0)))
        try:
            qty = float(qty)
        except (TypeError, ValueError):
            continue
        if symbol and qty:
            positions[symbol] = qty
    return positions


# ------------------------------------------------------------------- orders

def place_order(state, symbol, side, qty, limit_price):
    """Send (or, in dry-run, merely describe) one tagged option order."""
    state["counter"] = int(state.get("counter", 0)) + 1
    client_order_id = "mf1.%s.%d" % (COMMIT8 or "dryrun00", state["counter"])
    save_state(state)  # persist the counter before sending: never reuse a tag
    payload = {
        "asset_class": "option",
        "symbol": symbol,
        "side": side,
        "type": "limit",
        "qty": ("%f" % qty).rstrip("0").rstrip("."),
        "limit_price": "%.2f" % limit_price,
        "time_in_force": "gtc" if "_USDC-" in symbol else "day",
        "client_order_id": client_order_id,
    }
    if not LIVE:
        log("DRY-RUN would %s %s %s @ %.2f [%s]"
            % (side, payload["qty"], symbol, limit_price, client_order_id))
        return None
    if not COMMIT8:
        raise SystemExit("RACE_COMMIT8 is required when LIVE=1")
    status, data = api("POST", "/v1/orders", payload)
    if status >= 400:
        log("order refused HTTP %d: %s" % (status, json.dumps(data)[:400]))
        return None
    order = data.get("order", data) if isinstance(data, dict) else {}
    log("order %s %s %s @ %.2f [%s] -> id=%s status=%s"
        % (side, payload["qty"], symbol, limit_price, client_order_id,
           order.get("id"), order.get("status")))
    return order


# ------------------------------------------------------------------ strategy

def plan_deribit_legs(equity):
    """Equal-premium far-OTM call+put per underlying, sized to the caps."""
    per_leg_budget = min(equity * TOTAL_PREMIUM_FRAC / 4.0,
                         equity * PER_CONTRACT_FRAC)
    legs = []
    for label, index_name, strike_step, qty_step in DERIBIT_LEGS:
        spot = deribit_index(index_name)
        for kind, moneyness in (("C", 1.12), ("P", 0.88)):
            strike = round_strike(spot * moneyness, strike_step)
            symbol = "%s_USDC-%s-%d-%s" % (label, DERIBIT_EXPIRY, strike, kind)
            quote = deribit_ticker(symbol)
            bid, ask = quote["bid"], quote["ask"]
            if not ask or ask <= 0:
                log("%s: no ask quote, skipping" % symbol)
                continue
            mid = (bid + ask) / 2.0 if bid else ask
            if bid and mid > 0 and (ask - bid) / mid > 0.08:
                log("%s: spread %.1f%% of mid too wide, skipping"
                    % (symbol, 100.0 * (ask - bid) / mid))
                continue
            qty = math.floor(per_leg_budget / ask / qty_step) * qty_step
            qty = round(qty, 4)
            if qty < qty_step:
                log("%s: premium %.2f too rich for %.2f budget at min qty"
                    % (symbol, ask, per_leg_budget))
                continue
            legs.append({
                "symbol": symbol, "qty": qty, "ask": float(ask),
                "bid": float(bid) if bid else None,
                "delta": quote["delta"], "spot": spot,
                "premium": qty * float(ask),
            })
    return legs


def plan_us_leg(equity, quotes):
    """One US listed contract within the per-contract cap, if quoted."""
    cap = equity * PER_CONTRACT_FRAC
    preferred = os.environ.get("US_OPTION_SYMBOL", "")
    candidates = []
    for symbol, price in quotes.items():
        # OCC symbols only, expiry on/after 15 Jan 2027 (YYMMDD >= 270115).
        if len(symbol) >= 15 and symbol[-9:-6] >= "270" and price > 0:
            candidates.append((symbol, price))
    candidates.sort(key=lambda item: item[1])
    for symbol, price in candidates:
        if preferred and symbol != preferred:
            continue
        if price * 100.0 <= cap:
            return {"symbol": symbol, "qty": 1, "ask": price,
                    "premium": price * 100.0}
        log("%s: premium %.2f over per-contract cap %.2f"
            % (symbol, price * 100.0, cap))
    if preferred and preferred not in quotes:
        log("US leg %s has no reference quote; set REFERENCE_PRICES or "
            "PRICE_FEED_URL during the NYSE session" % preferred)
    elif not quotes:
        log("US leg: no reference quotes configured (REFERENCE_PRICES / "
            "PRICE_FEED_URL); will buy one OCC contract once quoted in-session")
    return None


def sell_leg(state, symbol, qty, reference_bid):
    price = max(0.01, (reference_bid or 0.01) * 0.98)
    place_order(state, symbol, "sell", qty, price)
    if LIVE:
        state["entries"].pop(symbol, None)


def run_pass(state):
    now = datetime.now(timezone.utc)
    equity = account_equity()
    positions = open_positions()
    log("equity %.2f, open positions %s, mode %s"
        % (equity, positions or "none", "LIVE" if LIVE else "dry-run"))

    today = now.strftime("%Y-%m-%d")
    if state.get("day") != today:
        state["day"] = today
        state["day_start_equity"] = equity
    day_start = state.get("day_start_equity") or equity
    halted = equity <= day_start * (1.0 - DAILY_HALT_FRAC)
    if halted:
        log("daily halt: equity %.2f is >=0.5%% below day start %.2f; "
            "no new buys" % (equity, day_start))

    # Flatten ahead of the deadline.
    if now >= FLATTEN_AFTER:
        for symbol, qty in sorted(positions.items()):
            bid = None
            if "_USDC-" in symbol:
                bid = deribit_ticker(symbol)["bid"]
            else:
                bid = us_quotes().get(symbol)
            log("flatten %s x %s" % (symbol, qty))
            sell_leg(state, symbol, abs(qty), bid)
        save_state(state)
        return

    # Per-position -50% premium stops (Deribit legs have live bids).
    for symbol, qty in sorted(positions.items()):
        entry = state["entries"].get(symbol)
        if entry and "_USDC-" in symbol:
            bid = deribit_ticker(symbol)["bid"]
            if bid is not None and bid <= entry * STOP_FRAC:
                log("stop %s: bid %.2f <= 50%% of entry %.2f"
                    % (symbol, bid, entry))
                sell_leg(state, symbol, abs(qty), bid)
                positions.pop(symbol, None)

    # Rotation: trim half of each Deribit leg every >= 20 hours; the entry
    # step below then re-fills at fresh strikes.
    rotate = (time.time() - float(state.get("last_rotation", 0))
              >= ROTATE_AFTER_SEC)
    if rotate and positions:
        for symbol, qty in sorted(list(positions.items())):
            if "_USDC-" not in symbol:
                continue
            step = 0.01 if symbol.startswith("BTC") else 0.1
            trim = round(math.floor(abs(qty) / 2.0 / step) * step, 4)
            if trim >= step:
                bid = deribit_ticker(symbol)["bid"]
                log("rotate: trim %s x %s" % (symbol, trim))
                place_order(state, symbol, "sell", trim,
                            max(0.01, (bid or 0.01) * 0.98))
                positions[symbol] = qty - trim
        state["last_rotation"] = time.time()
    elif rotate:
        state["last_rotation"] = time.time()

    if halted:
        save_state(state)
        return

    # Entries: top the book up to the premium budget, skipping held legs.
    legs = plan_deribit_legs(equity)
    net_delta = sum((leg["delta"] or 0) * leg["qty"] for leg in legs)
    log("planned Deribit legs: %s (net delta %.4f coin-equivalents)"
        % (", ".join("%s x%s @%.2f" % (l["symbol"], l["qty"], l["ask"])
                     for l in legs) or "none", net_delta))
    spent = sum(leg["premium"] for leg in legs
                if leg["symbol"] in positions)
    for leg in legs:
        if leg["symbol"] in positions:
            log("hold %s (already open)" % leg["symbol"])
            continue
        if spent + leg["premium"] > equity * TOTAL_PREMIUM_FRAC:
            log("premium budget full; skipping %s" % leg["symbol"])
            continue
        place_order(state, leg["symbol"], "buy", leg["qty"], leg["ask"] * 1.02)
        spent += leg["premium"]
        if LIVE:
            state["entries"][leg["symbol"]] = leg["ask"]

    # US listed leg: one contract, NYSE session only, for the NYSE grid.
    if not state.get("us_leg_done"):
        if nyse_open(now):
            us_leg = plan_us_leg(equity, us_quotes())
            if us_leg:
                place_order(state, us_leg["symbol"], "buy", 1,
                            us_leg["ask"] * 1.02)
                if LIVE:
                    state["entries"][us_leg["symbol"]] = us_leg["ask"]
                    state["us_leg_done"] = True
        else:
            log("US leg: NYSE closed now; will buy one OCC contract "
                "in-session (9:30-16:00 ET, Mon-Fri)")
    save_state(state)


def main():
    if not API_KEY:
        raise SystemExit("CT_API_KEY is required")
    state = load_state()
    while True:
        try:
            run_pass(state)
        except PolicyDenied as exc:
            log("POLICY DENIED (403 policy_denied): %s" % exc)
            log("stopping: the venue refused this order class/policy; "
                "no further orders will be attempted this run")
            return 2
        if ONCE:
            return 0
        time.sleep(INTERVAL)


if __name__ == "__main__":
    sys.exit(main())
