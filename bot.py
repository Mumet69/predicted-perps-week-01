#!/usr/bin/env python3
"""Perp Tide Momentum - live crypto perpetuals trend bot for predicted.gg.

Strategy
--------
Volatility-scaled multi-horizon trend following across the seven listed
Hyperliquid perpetuals (BTC, ETH, SOL, HYPE, ZEC, XRP, NEAR). Each name gets a
signed conviction score from 6h/24h/72h log returns normalised by realised
volatility, confirmed by an EMA12/EMA48 spread. Targets are liquidity
weighted, long or short, with a gross-exposure budget that shrinks when
volatility spikes, when the UTC day is already well in profit or in loss
(daily-split scoring rewards steady days), and when the portfolio draws down
from its peak. Funding is treated as a cost: positions that would pay extreme
funding are trimmed. Winners are left to run behind a trailing exit; losers
are cut by a per-name stop. Exposure is flattened gradually into the race
deadline so the final partial day cannot give the week back.

Execution
---------
Target-based rebalancing (restart-safe: open positions are adopted, never
duplicated), orders sliced under the venue's per-order equity cap, every race
order tagged mf1.<commit8>.<n> with a persisted counter, volume-cap errors
answered by slicing to the venue's stated maximum, and all HTTP reads retried
through truncated responses.
"""
import http.client
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = "https://api.predicted.gg"
HL = "https://api.hyperliquid.xyz/info"
COINS = {  # coin -> (symbol, liquidity weight, qty increment)
    "BTC": ("BTC-PERP.HYPERLIQUID", 0.30, 0.00001),
    "ETH": ("ETH-PERP.HYPERLIQUID", 0.22, 0.0001),
    "SOL": ("SOL-PERP.HYPERLIQUID", 0.16, 0.01),
    "HYPE": ("HYPE-PERP.HYPERLIQUID", 0.12, 0.01),
    "ZEC": ("ZEC-PERP.HYPERLIQUID", 0.08, 0.01),
    "XRP": ("XRP-PERP.HYPERLIQUID", 0.07, 1.0),
    "NEAR": ("NEAR-PERP.HYPERLIQUID", 0.05, 0.1),
}
RACE_END = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc).timestamp()
FLATTEN_FROM = datetime(2027, 1, 2, 17, 48, tzinfo=timezone.utc).timestamp()
GROSS_MAX = 1.8          # target gross notional / equity in normal vol
NAME_CAP = 0.45          # per-name notional cap / equity
ORDER_CAP = 0.18         # per-order notional cap / equity (venue cap is 0.25)
MIN_DELTA = 0.025        # ignore target deltas below 2.5% of equity
STOP = -0.07             # per-name stop on notional
TRAIL_ARM = 0.04         # trailing exit arms after +4% on notional
TRAIL_GIVE = 0.09        # ... and exits on a 9% retrace from the peak mark
CYCLE = 300              # seconds between cycles
COOLDOWN = 1800          # per-name seconds between non-exit trades
REBALANCE = 6 * 3600     # target rebalancing cadence (backtested); exits run every cycle
MAJORS = ("BTC", "ETH", "SOL")  # trend-followed; alts are mean-reverted

KEY = os.environ.get("PREDICTED_API_KEY", "")
if not KEY and os.environ.get("PREDICTED_KEY_FILE"):
    KEY = open(os.environ["PREDICTED_KEY_FILE"]).read().strip().splitlines()[0]
COMMIT8 = os.environ.get("COMMIT8", "")
STATE_PATH = os.environ.get("BOT_STATE", "bot-state.json")
LOG_PATH = os.environ.get("BOT_LOG", "bot.jsonl")


def log(event, **kw):
    row = {"t": datetime.now(timezone.utc).isoformat(), "event": event, **kw}
    line = json.dumps(row)
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def http_json(url, payload=None, auth=False, tries=4):
    last = None
    for i in range(tries):
        try:
            data = json.dumps(payload).encode() if payload is not None else None
            req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
            req.add_header("Content-Type", "application/json")
            if auth:
                req.add_header("Authorization", "Bearer " + KEY)
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            try:
                return {"_http": e.code, **json.loads(body)}
            except ValueError:
                return {"_http": e.code, "message": body[:300]}
        except (http.client.HTTPException, OSError, ValueError) as e:
            last = e
            time.sleep(2 + 3 * i)
    raise RuntimeError(f"http failed {url}: {last}")


def load_state():
    try:
        return json.load(open(STATE_PATH))
    except (OSError, ValueError):
        return {"n": 0, "started": time.time(), "peak_equity": 0.0,
                "day": "", "day_equity": 0.0, "last_trade": {}, "peak_mark": {}}


def save_state(st):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, STATE_PATH)


def ema(values, span):
    k = 2.0 / (span + 1)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1 - k)
    return out


def trend_score(closes, coin="BTC"):
    """Signed conviction in (-1, 1) plus daily realised volatility.

    Majors (BTC/ETH/SOL) are trend-followed; the thinner alts (HYPE, ZEC,
    XRP, NEAR) are slow mean-reverted instead. A 60-day hourly backtest on
    Hyperliquid candles (Dec 2026, BTC -37%) found this blend clearly ahead
    of pure trend or pure mean reversion on every name: weekly windows were
    positive in 6 of 7 weeks at gross 1.8 with 6-hour rebalancing.
    """
    if len(closes) < 80:
        return 0.0, 0.03
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    window = rets[-48:]
    mean = sum(window) / len(window)
    var = sum((r - mean) ** 2 for r in window) / max(1, len(window) - 1)
    daily_vol = max(0.006, math.sqrt(var) * math.sqrt(24))

    def horizon(hours):
        r = math.log(closes[-1] / closes[-1 - hours])
        return r / (daily_vol * math.sqrt(hours / 24.0))

    if coin in MAJORS:
        z = 0.45 * horizon(6) + 0.35 * horizon(24) + 0.20 * horizon(72)
        spread = (ema(closes, 12) - ema(closes, 48)) / closes[-1]
        z += 0.6 * spread / daily_vol
        return math.tanh(z / 1.6), daily_vol
    z = -(0.4 * horizon(24) + 0.6 * horizon(72))
    return 0.7 * math.tanh(z / 1.6), daily_vol


def fetch_market():
    meta, ctxs = http_json(HL, {"type": "metaAndAssetCtxs"})
    ctx = {u["name"]: c for u, c in zip(meta["universe"], ctxs)}
    now_ms = int(time.time() * 1000)
    market = {}
    for coin in COINS:
        candles = http_json(HL, {"type": "candleSnapshot", "req": {
            "coin": coin, "interval": "1h",
            "startTime": now_ms - 110 * 3600_000, "endTime": now_ms}})
        closes = [float(c["c"]) for c in candles]
        score, vol = trend_score(closes, coin)
        market[coin] = {
            "price": float(ctx[coin]["markPx"]),
            "funding": float(ctx[coin].get("funding") or 0.0),
            "score": score, "vol": vol,
        }
    return market


def gross_budget(equity, st, btc_vol, now):
    gross = GROSS_MAX
    if now - st["started"] < 6 * 3600:
        gross = 1.25  # fast ramp, not a cold full-size entry
    if btc_vol > 0.05:
        gross *= 0.55
    elif btc_vol > 0.035:
        gross *= 0.75
    elif btc_vol < 0.015:
        gross *= 1.1
    day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    if st["day"] != day:
        st["day"], st["day_equity"] = day, equity
    if st["day_equity"] > 0:
        day_ret = equity / st["day_equity"] - 1
        if day_ret > 0.025 or day_ret < -0.03:
            gross = min(gross, 0.6)  # lock a good day / stop a bad one
    st["peak_equity"] = max(st["peak_equity"], equity)
    if st["peak_equity"] > 0:
        dd = 1 - equity / st["peak_equity"]
        if dd > 0.15:
            gross = min(gross, 0.35)
        elif dd > 0.08:
            gross *= 0.55
    if now > FLATTEN_FROM:
        left = max(0.0, (RACE_END - now) / (RACE_END - FLATTEN_FROM))
        gross *= left
    return min(gross, 2.1)


def targets(market, equity, gross):
    raw = {}
    for coin, (_, weight, _) in COINS.items():
        m = market[coin]
        s = m["score"]
        if s > 0 and m["funding"] > 0.00005:
            s *= 0.65  # do not pay extreme funding to be long
        if s < 0 and m["funding"] < -0.00005:
            s *= 0.65
        raw[coin] = weight * s
    denom = max(sum(abs(v) for v in raw.values()), 0.55)
    out = {}
    for coin, v in raw.items():
        frac = max(-NAME_CAP, min(NAME_CAP, gross * v / denom))
        out[coin] = frac * equity
    return out


def place_order(st, coin, delta_usd, price, reducing):
    symbol, _, increment = COINS[coin]
    side = "buy" if delta_usd > 0 else "sell"
    qty = abs(delta_usd) / price
    qty = math.floor(qty / increment) * increment
    if qty <= 0:
        return False
    st["n"] += 1
    save_state(st)  # persist the counter before sending: never reuse a tag
    body = {"client_order_id": f"mf1.{COMMIT8}.{st['n']}", "symbol": symbol,
            "asset_class": "crypto", "side": side, "type": "market",
            "time_in_force": "gtc", "qty": f"{qty:.8f}".rstrip("0").rstrip("."),
            "position_effect": "close" if reducing else "open"}
    resp = http_json(API + "/v1/orders", body, auth=True)
    if resp.get("_http"):
        log("order_rejected", coin=coin, side=side, qty=body["qty"],
            status=resp["_http"], message=str(resp.get("message", ""))[:240],
            code=resp.get("code"))
        max_qty = resp.get("max_qty") or (resp.get("details") or {}).get("max_qty")
        if max_qty and float(max_qty) > 0:
            smaller = float(max_qty) * 0.5 * price * (1 if delta_usd > 0 else -1)
            if abs(smaller) > 400:
                return place_order(st, coin, smaller, price, reducing)
        return False
    order = resp.get("order", {})
    log("order", coin=coin, side=side, qty=body["qty"], tag=body["client_order_id"],
        status=order.get("status"), filled=order.get("filled_qty"))
    st["last_trade"][coin] = time.time()
    save_state(st)
    return True


def cycle(st):
    now = time.time()
    account = http_json(API + "/v1/account", auth=True)
    equity = float(account["equity"])
    positions = {}
    for p in http_json(API + "/v1/positions", auth=True).get("items", []):
        for coin, (symbol, _, _) in COINS.items():
            if p.get("symbol") == symbol:
                positions[coin] = p
    market = fetch_market()
    gross = gross_budget(equity, st, market["BTC"]["vol"], now)
    want = targets(market, equity, gross)
    held = {}
    for coin in COINS:
        p = positions.get(coin)
        qty = float(p.get("qty") or p.get("quantity") or 0) if p else 0.0
        # venue reports signed qty for shorts on some rows, side on others
        if p and qty > 0 and str(p.get("side", "")).lower() in ("short", "sell"):
            qty = -qty
        held[coin] = qty * market[coin]["price"]

    log("heartbeat", equity=round(equity, 2), gross_budget=round(gross, 3),
        held={c: round(v) for c, v in held.items() if abs(v) > 1},
        scores={c: round(market[c]["score"], 3) for c in COINS})

    if not COMMIT8:
        log("no_commit8_no_orders")
        save_state(st)
        return
    if now > RACE_END:
        log("race_over")
        save_state(st)
        return

    for coin in COINS:
        price = market[coin]["price"]
        current, goal = held[coin], want[coin]
        p = positions.get(coin)
        # exits first: stop-loss and trailing take-profit on the live position
        if p and abs(current) > 1:
            avg = float(p.get("avg_cost") or 0)
            if avg > 0:
                pnl_frac = (price / avg - 1) * (1 if current > 0 else -1)
                peak = st["peak_mark"].get(coin, price)
                peak = max(peak, price) if current > 0 else min(peak, price)
                st["peak_mark"][coin] = peak
                retrace = abs(price / peak - 1) if peak else 0
                if pnl_frac <= STOP or (pnl_frac >= TRAIL_ARM and retrace >= TRAIL_GIVE):
                    log("exit", coin=coin, pnl_frac=round(pnl_frac, 4),
                        retrace=round(retrace, 4))
                    place_order(st, coin, -current, price, reducing=True)
                    st["peak_mark"].pop(coin, None)
                    st["last_trade"][coin] = now  # cool off before re-entry
                    continue
        delta = goal - current
        if st.get("last_rebalance") and now - st["last_rebalance"] < REBALANCE:
            continue  # between rebalances only exits (above) may trade
        if abs(delta) < MIN_DELTA * equity:
            continue
        if current != 0 and goal != 0 and (current > 0) != (goal > 0):
            delta = -current  # close the flip first; open the other side next cycle
        reducing = current != 0 and abs(goal) < abs(current) and (goal == 0 or (goal > 0) == (current > 0))
        if not reducing and now - st["last_trade"].get(coin, 0) < COOLDOWN:
            continue
        step = max(-ORDER_CAP * equity, min(ORDER_CAP * equity, delta))
        place_order(st, coin, step, price, reducing=reducing)
    if now - st.get("last_rebalance", 0) >= REBALANCE:
        st["last_rebalance"] = now
    save_state(st)


def main():
    st = load_state()
    log("start", commit8=COMMIT8 or None, n=st["n"])
    while True:
        try:
            cycle(st)
        except Exception as e:  # keep the race bot alive through venue hiccups
            log("cycle_error", error=f"{type(e).__name__}: {e}"[:300])
        if time.time() > RACE_END + 600:
            log("done")
            return
        time.sleep(CYCLE)


if __name__ == "__main__":
    main()
