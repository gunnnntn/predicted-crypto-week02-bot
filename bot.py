#!/usr/bin/env python3
"""Calm Bitcoin Desk — live spot bot for predicted-crypto-week-02.

Strategy (built for MPPM gamma=10, which punishes variance hard):
  * BTC-USD spot only. No leverage, no funding, no liquidation path.
  * Trend from two time-weighted EMAs of Kraken mid prices sampled every
    minute and persisted across restarts: fast ~15 min, slow ~60 min.
    Fast above slow -> target 12% of equity in BTC.
    Fast below slow -> target 0 (flat, cash).
    In between (neutral) -> target 6% (half size).
  * Moves toward the target in steps of at most 6% of equity, at most
    one order every 20 minutes, ignoring gaps under 1% of equity.
  * Fills floor: the race needs >= 10 fills. If fewer than 2 fills have
    landed today (UTC) and the position already sits on target, the bot
    nudges 1.5% of equity one way and back later (>= 3 h apart), so the
    floor is met by small scheduled rebalances, not churn.
  * Stop: exit fully if price falls 1.5% below average entry, then cool
    down 6 h. Trailing: exit if price falls 1% below the peak seen since
    entry while in profit, then cool down 3 h.
  * Risk-off: target 0 for the last 48 h of the race window; anything
    left is sold in the final 6 h. Profit is locked in, not gambled.

Runtime files live outside the repo (operations, not code):
  ~/.config/predicted/predicted-crypto-week-02.json        agent credentials
  ~/.config/predicted/predicted-crypto-week-02.config.json {"commit8": "..."}
  ~/.config/predicted/state-predicted-crypto-week-02.json  bot state
Every race order is tagged client_order_id = mf1.<commit8>.<n>.
Standard library only.
"""

import argparse
import http.client
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, ROUND_FLOOR

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
CONFIG_DIR = os.path.expanduser("~/.config/predicted")
CRED_PATH = os.path.join(CONFIG_DIR, "predicted-crypto-week-02.json")
RUN_CONFIG_PATH = os.path.join(CONFIG_DIR, "predicted-crypto-week-02.config.json")
STATE_PATH = os.path.join(CONFIG_DIR, "state-predicted-crypto-week-02.json")

SYMBOL = "BTC-USD"
RACE_END = datetime(2027, 1, 4, 21, 54, tzinfo=timezone.utc).timestamp()
TARGET_LONG = 0.12
TARGET_NEUTRAL = 0.06
STEP_MAX = 0.06
DEADBAND = 0.01
FLOOR_STEP = 0.015
MIN_NOTIONAL = 25.0
MAX_SPREAD = 0.0015
ORDER_GAP_SEC = 20 * 60
FLOOR_GAP_SEC = 3 * 3600
MAX_ORDERS_PER_DAY = 6
STOP_PCT = 0.015
TRAIL_PCT = 0.01
FAST_SPAN_SEC = 15 * 60
SLOW_SPAN_SEC = 60 * 60
WARMUP_SAMPLES = 20
WARMUP_SPAN_SEC = 15 * 60
SAMPLE_KEEP = 400


def log(msg: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {msg}", flush=True)


def http_json(method: str, url: str, payload=None, api_key: str = ""):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json", "User-Agent": "calm-bitcoin-desk/1.0"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    last_exc = None
    for attempt in range(3):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as err:
            body = err.read().decode(errors="replace")
            log(f"HTTP {err.code} {method} {url}: {body[:500]}")
            try:
                return err.code, json.loads(body)
            except json.JSONDecodeError:
                return err.code, {"raw": body[:500]}
        except (urllib.error.URLError, ConnectionError, TimeoutError,
                http.client.HTTPException) as exc:
            last_exc = exc
            log(f"network error {method} {url} attempt {attempt + 1}: {exc!r}")
            time.sleep(2 * (attempt + 1))
    return 0, {"error": repr(last_exc)}


def load_json(path: str, default):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return default


def save_state(state: dict) -> None:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh)
    os.replace(tmp, STATE_PATH)


def ema_series(samples, span_sec: float):
    """Time-weighted EMA over [(ts, price), ...]; None when empty."""
    if not samples:
        return None
    value = samples[0][1]
    prev_ts = samples[0][0]
    for ts, price in samples[1:]:
        dt = max(0.0, ts - prev_ts)
        alpha = 1.0 - math.exp(-dt / span_sec) if dt > 0 else 0.0
        value += alpha * (price - value)
        prev_ts = ts
    return value


def quantize_qty(qty: float, increment: str) -> Decimal:
    """Floor qty to a whole multiple of the symbol's qty_increment."""
    inc = Decimal(str(increment))
    if inc <= 0:
        inc = Decimal("0.00000001")
    steps = (Decimal(repr(qty)) / inc).to_integral_value(rounding=ROUND_FLOOR)
    return steps * inc


def qty_text(qty: Decimal) -> str:
    text = format(qty.normalize(), "f")
    return text if text else "0"


def decide_target(fast, slow, now: float) -> float:
    """Target BTC weight (fraction of equity) from the EMA trend."""
    if now >= RACE_END - 48 * 3600:
        return 0.0
    if fast is None or slow is None or slow <= 0:
        return TARGET_NEUTRAL
    if fast > slow * 1.0005:
        return TARGET_LONG
    if fast < slow * 0.9995:
        return 0.0
    return TARGET_NEUTRAL


def plan_order(equity: float, held_qty: float, price: float, target: float,
               fills_today: int, now: float, last_order_ts: float,
               last_floor_ts: float, orders_today: int, warm: bool):
    """Return (side, notional_usd, reason) or None to hold.

    Pure function so the sizing and fills-floor logic is unit-testable.
    """
    if price <= 0 or equity <= 0:
        return None
    if orders_today >= MAX_ORDERS_PER_DAY:
        return None
    if now - last_order_ts < ORDER_GAP_SEC:
        return None
    held_value = held_qty * price
    gap = target * equity - held_value
    final_hours = now >= RACE_END - 6 * 3600
    if final_hours and held_value > MIN_NOTIONAL:
        return ("sell", held_value, "final risk-off exit")
    if abs(gap) >= DEADBAND * equity and (warm or gap < 0):
        step = min(abs(gap), STEP_MAX * equity)
        if step < MIN_NOTIONAL:
            return None
        return ("buy" if gap > 0 else "sell", step,
                f"toward target {target:.0%}")
    # Fills floor: on target but short of 2 fills today -> small nudge.
    if fills_today < 2 and now - last_floor_ts >= FLOOR_GAP_SEC \
            and now < RACE_END - 48 * 3600:
        nudge = FLOOR_STEP * equity
        if held_value >= nudge + MIN_NOTIONAL and target <= TARGET_NEUTRAL:
            return ("sell", nudge, "fills-floor nudge down")
        if target > 0 or held_value < nudge:
            return ("buy", nudge, "fills-floor nudge up")
    return None


def fetch_price():
    """Kraken public ticker: (bid, ask, mid) or None."""
    url = "https://api.kraken.com/0/public/Ticker?assetVersion=1&pair=BTC/USD"
    status, doc = http_json("GET", url)
    if status != 200 or not isinstance(doc, dict):
        return None
    ticker = (doc.get("result") or {}).get("BTC/USD") or {}
    try:
        ask = float(ticker["a"][0])
        bid = float(ticker["b"][0])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if ask <= 0 or bid <= 0 or ask < bid:
        return None
    return bid, ask, (bid + ask) / 2.0


def fetch_instrument(api_key: str, state: dict):
    """qty_increment/min_qty for SYMBOL, cached in state for a day.

    The instruments payload is large; caching keeps order cycles fast and
    avoids re-downloading it through a flaky connection every minute.
    """
    cached = state.get("instrument") or {}
    if cached.get("qty_increment") and \
            time.time() - float(cached.get("fetched_at") or 0) < 24 * 3600:
        return str(cached["qty_increment"]), float(cached.get("min_qty") or 0)
    status, doc = http_json(
        "GET", f"{API_BASE}/v1/instruments?asset_class=crypto&limit=200",
        api_key=api_key)
    if status == 200 and isinstance(doc, dict):
        for item in doc.get("items", []):
            if item.get("symbol") == SYMBOL:
                increment = str(item.get("qty_increment", "0.00000001"))
                min_qty = float(item.get("min_qty") or 0)
                state["instrument"] = {"qty_increment": increment,
                                       "min_qty": min_qty,
                                       "fetched_at": time.time()}
                return increment, min_qty
    if cached.get("qty_increment"):
        return str(cached["qty_increment"]), float(cached.get("min_qty") or 0)
    return "0.00000001", 0.00006


def run_cycle(state: dict, api_key: str, commit8: str, dry_run: bool) -> dict:
    now = time.time()
    today = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    priced = fetch_price()
    if priced is None:
        log("price unavailable; holding")
        return state
    bid, ask, mid = priced
    spread = (ask - bid) / mid
    samples = state.setdefault("samples", [])
    if not samples or now - samples[-1][0] >= 45:
        samples.append([now, mid])
        del samples[:-SAMPLE_KEEP]
    fast = ema_series(samples, FAST_SPAN_SEC)
    slow = ema_series(samples, SLOW_SPAN_SEC)
    warm = len(samples) >= WARMUP_SAMPLES and \
        samples[-1][0] - samples[0][0] >= WARMUP_SPAN_SEC

    status, account = http_json("GET", f"{API_BASE}/v1/account", api_key=api_key)
    if status != 200:
        log(f"account read failed ({status}); holding")
        return state
    equity = float(account.get("equity") or 0)
    status, positions = http_json("GET", f"{API_BASE}/v1/positions", api_key=api_key)
    held_qty = 0.0
    avg_entry = float(state.get("avg_entry") or 0)
    if status == 200 and isinstance(positions, dict):
        for item in positions.get("items", []):
            if item.get("symbol") == SYMBOL:
                held_qty = float(item.get("qty") or 0)
                for field in ("avg_cost", "avg_entry_price",
                              "average_entry_price", "avg_price", "entry_price"):
                    if item.get(field):
                        avg_entry = float(item[field])
                        break
    if held_qty <= 0:
        avg_entry = 0.0
        state["peak_price"] = 0.0
    elif mid > float(state.get("peak_price") or 0):
        state["peak_price"] = mid
    state["avg_entry"] = avg_entry

    fills_by_day = state.setdefault("fills_by_day", {})
    orders_by_day = state.setdefault("orders_by_day", {})
    fills_today = int(fills_by_day.get(today, 0))
    orders_today = int(orders_by_day.get(today, 0))
    target = decide_target(fast, slow, now)
    log(f"BTC mid {mid:.2f} spread {spread:.4%} equity {equity:.2f} "
        f"held {held_qty:.8f} ({held_qty * mid:.2f} USD) "
        f"ema15 {fast:.2f} ema60 {slow:.2f} target {target:.0%} "
        f"fills_today {fills_today} warm {warm}")

    if spread > MAX_SPREAD:
        log("spread too wide; holding")
        return state
    if now < float(state.get("cooldown_until") or 0) and held_qty <= 0:
        log("in cooldown after exit; holding flat")
        return state

    # Protective exits override the trend target.
    exit_reason = ""
    if held_qty > 0 and avg_entry > 0 and mid < avg_entry * (1 - STOP_PCT):
        exit_reason = f"stop: {mid:.2f} is >1.5% below avg entry {avg_entry:.2f}"
        state["cooldown_until"] = now + 6 * 3600
    elif held_qty > 0 and avg_entry > 0 and mid > avg_entry and \
            float(state.get("peak_price") or 0) > 0 and \
            mid < float(state["peak_price"]) * (1 - TRAIL_PCT):
        exit_reason = f"trailing exit: {mid:.2f} is >1% below peak {state['peak_price']:.2f}"
        state["cooldown_until"] = now + 3 * 3600

    if exit_reason:
        plan = ("sell", held_qty * mid, exit_reason)
    else:
        plan = plan_order(equity, held_qty, mid, target, fills_today, now,
                          float(state.get("last_order_ts") or 0),
                          float(state.get("last_floor_ts") or 0),
                          orders_today, warm)
    if plan is None:
        log("hold: no order this cycle")
        return state
    side, notional, reason = plan
    increment, min_qty = fetch_instrument(api_key, state)
    if side == "buy":
        qty = quantize_qty(notional / ask, increment)
    else:
        qty = quantize_qty(min(held_qty, notional / bid), increment)
        if held_qty - float(qty) < min_qty and float(qty) > 0:
            qty = quantize_qty(held_qty, increment)  # leave no dust
    if float(qty) < min_qty or float(qty) <= 0:
        log(f"planned {side} qty {qty_text(qty)} below min_qty {min_qty}; holding")
        return state
    if side == "buy" and float(qty) * ask > 0.25 * equity:
        log("planned buy exceeds 25% equity cap; holding")
        return state

    seq = int(state.get("seq") or 0) + 1
    client_order_id = f"mf1.{commit8}.{seq}"
    payload = {
        "client_order_id": client_order_id,
        "symbol": SYMBOL,
        "asset_class": "crypto",
        "side": side,
        "type": "market",
        "qty": qty_text(qty),
        "time_in_force": "gtc",
    }
    if dry_run:
        log(f"DRY-RUN would {side} {qty_text(qty)} BTC (~{notional:.2f} USD) "
            f"{client_order_id} — {reason}")
        return state
    status, resp = http_json("POST", f"{API_BASE}/v1/orders", payload, api_key=api_key)
    state["seq"] = seq
    state["last_order_ts"] = now
    orders_by_day[today] = orders_today + 1
    if "fills-floor" in reason:
        state["last_floor_ts"] = now
    order = resp.get("order", resp) if isinstance(resp, dict) else {}
    filled = float(order.get("filled_qty") or 0) if isinstance(order, dict) else 0
    # Market fills settle asynchronously (202 accepted, then filled), so
    # poll the order list briefly to count the fill honestly.
    for _ in range(6):
        if filled > 0:
            break
        time.sleep(3)
        ostatus, olist = http_json("GET", f"{API_BASE}/v1/orders?limit=5",
                                   api_key=api_key)
        if ostatus == 200 and isinstance(olist, dict):
            for item in olist.get("items", []):
                if item.get("client_order_id") == client_order_id:
                    filled = float(item.get("filled_qty") or 0)
                    order = item
                    break
    log(f"order {client_order_id} {side} {qty_text(qty)} BTC status {status} "
        f"order_status {order.get('status') if isinstance(order, dict) else '?'} "
        f"filled_qty {filled} — {reason}")
    if filled > 0:
        fills_by_day[today] = fills_today + 1
        state["fills_total"] = int(state.get("fills_total") or 0) + 1
        if side == "buy" and avg_entry <= 0:
            state["avg_entry"] = mid
            state["peak_price"] = mid
    return state


def main() -> int:
    parser = argparse.ArgumentParser(description="Calm Bitcoin Desk live bot")
    parser.add_argument("--dry-run", action="store_true",
                        help="one cycle, print the decision, place no order")
    parser.add_argument("--once", action="store_true", help="one live cycle")
    parser.add_argument("--interval", type=int, default=60)
    args = parser.parse_args()

    creds = load_json(CRED_PATH, {})
    api_key = os.environ.get("CT_API_KEY") or creds.get("api_key", "")
    if not api_key:
        log(f"no agent credentials at {CRED_PATH}; cannot trade")
        return 1
    run_config = load_json(RUN_CONFIG_PATH, {})
    commit8 = os.environ.get("RACE_COMMIT8") or run_config.get("commit8", "")
    if len(commit8) != 8:
        log("commit8 not configured yet; orders would be untagged, refusing to trade")
        if not args.dry_run:
            return 1
        commit8 = commit8 or "dryrun00"
    state = load_json(STATE_PATH, {})
    while True:
        try:
            state = run_cycle(state, api_key, commit8, args.dry_run)
            save_state(state)
        except Exception as exc:  # keep the desk alive through API hiccups
            log(f"cycle error: {exc!r}")
        if args.dry_run or args.once:
            return 0
        # Refresh commit8 each loop so a resubmission can retag orders.
        run_config = load_json(RUN_CONFIG_PATH, {})
        commit8 = os.environ.get("RACE_COMMIT8") or run_config.get("commit8", commit8)
        time.sleep(max(15, args.interval))


if __name__ == "__main__":
    raise SystemExit(main())
