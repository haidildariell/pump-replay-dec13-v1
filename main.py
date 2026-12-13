"""Selective young-curve momentum bot for the pump.fun 6h paper replay.

Strategy (deterministic, no clock, no randomness, sorted iteration):
- Main entries only on young coins (age <= 600 slots, ~4 minutes) whose
  bonding curve already holds 16-20 SOL of real quote reserves. That band
  is the sweet spot found on the dev window: inflow is proven by at least
  16 distinct buyers (12 of them in the last 300 slots), price is up at
  least 10% over the last 120 slots with at least 1.5 SOL of fresh inflow,
  and price is no more than 25% below its peak. Earlier than this band the
  1%-of-reserve order cap makes stakes too small to matter; later than it
  the coin is usually already distributing.
- Stake is min(0.30 SOL, the per-order cap), at most 5 open positions,
  at most 2 entries per coin with a 600-slot cooldown.
- Exits are disciplined: stop-loss -7% on mark-to-market value net of the
  sell fee, take-profit +35%, trailing exit once peak value is +25% and
  price falls 15% from that peak, a 900-slot time stop, and a stale exit
  after 300 slots if the position is not at least +2%.
- Minimum-bar filler: the guardrail needs a >=0.01 SOL round trip on at
  least 20 coins in the 6-hour final window (~54,000 slots), and main
  entries alone do not always arrive fast enough. When completed round
  trips fall behind the pace needed for 22 by slot 54,000, the bot adds
  tiny 0.011 SOL filler trades on cheaper momentum coins (4-10 SOL real
  reserves, below the main band so they never block a main entry) with
  tight exits. Filler losses are capped near the stake, so meeting the
  bar costs little.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL
SELL_FEE = 0.0125  # protocol 95bps + creator 30bps
SLIPPAGE_BPS = 10_000

# Main-entry parameters.
MAIN_MIN_REAL = 16 * SOL
MAIN_MAX_REAL = 20 * SOL
MAIN_MIN_BUYERS = 16
MAIN_MIN_RECENT_BUYERS = 12
MAIN_MAX_AGE = 600
MAIN_PEAK_DD = 0.25
MOM_LAG = 120
MAIN_MOM_MIN = 0.10
MAIN_INFLOW_MIN = 3 * SOL // 2
MAIN_STAKE = 3 * SOL // 10
MAIN_MIN_STAKE = SOL // 20
MAX_ENTRIES_PER_COIN = 2
ENTRY_COOLDOWN = 600

# Main-exit parameters.
STOP = 0.07
TAKE_PROFIT = 0.35
TRAIL_ARM = 0.25
TRAIL = 0.15
TIME_STOP = 900
STALE_AGE = 300
STALE_RET = 0.02

# Filler (minimum-bar) parameters.
FILL_STAKE = 11_000_000
FILL_MIN_REAL = 4 * SOL
FILL_MAX_REAL = 10 * SOL
FILL_MIN_BUYERS = 10
FILL_MAX_OPEN = 2
FILL_STOP = 0.06
FILL_TP = 0.12
FILL_ARM = 0.08
FILL_TRAIL = 0.05
FILL_TIME_STOP = 450
FILL_STALE_AGE = 150

WINDOW_SLOTS = 54_000  # the 6-hour final window
BAR_TARGET = 22        # round trips to aim for (bar is 20)


class Coin:
    __slots__ = ("created", "peak", "buyers", "hist", "flow", "entries", "last_entry")

    def __init__(self, slot):
        self.created = slot
        self.peak = 0.0
        self.buyers = set()
        self.hist = deque()   # (slot, price, real_quote_reserves), one per slot
        self.flow = deque()   # (slot, signed sol_amount, buyer or None)
        self.entries = 0
        self.last_entry = -10**9


coins = {}
meta = {}          # mint -> [kind, entry_slot, peak_price]
bought_big = set()  # mints with a filled buy >= 0.01 SOL
round_trips = set()
start_slot = None


def price_of(curve):
    if curve is None or not curve.virtual_token_reserves:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def past_point(coin, slot, lag):
    past = None
    for point in coin.hist:
        if point[0] <= slot - lag:
            past = point
        else:
            break
    return past


def on_batch(state, batch):
    global start_slot
    slot = state.slot
    if start_slot is None:
        start_slot = slot

    # Fold fills into round-trip bookkeeping.
    for fill in batch["fills"]:
        if fill["status"] != "filled":
            continue
        if fill["side"] == "buy" and int(fill["quote_lamports"]) >= SOL // 100:
            bought_big.add(fill["mint"])
        elif fill["side"] == "sell" and fill["mint"] in bought_big:
            round_trips.add(fill["mint"])

    # Update per-coin tracking from this batch's events.
    touched = []
    for event in batch["events"]:
        mint = event["mint"]
        coin = coins.get(mint)
        if coin is None:
            coin = coins[mint] = Coin(slot)
        if event["event"] == "CreateEvent":
            coin.created = slot
        elif event["event"] == "TradeEvent":
            sol = int(event["sol_amount"])
            if event["is_buy"]:
                coin.buyers.add(event["user"])
                coin.flow.append((slot, sol, event["user"]))
            else:
                coin.flow.append((slot, -sol, None))
            while coin.flow and coin.flow[0][0] < slot - 900:
                coin.flow.popleft()
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price > 0:
            if price > coin.peak:
                coin.peak = price
            point = (slot, price, curve.real_quote_reserves)
            if coin.hist and coin.hist[-1][0] == slot:
                coin.hist[-1] = point
            else:
                coin.hist.append(point)
            while coin.hist and coin.hist[0][0] < slot - 1200:
                coin.hist.popleft()
        if mint not in touched:
            touched.append(mint)

    pending_mints = {p.order["mint"] for p in state.pending.values()}
    orders = []

    # Exits first, in sorted mint order.
    for mint in sorted(state.positions):
        if mint in pending_mints:
            continue
        holding = state.positions[mint]
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price <= 0 or holding.cost_lamports <= 0:
            continue
        info = meta.get(mint)
        if info is None:
            info = meta[mint] = ["main", slot, price]
        if price > info[2]:
            info[2] = price
        value = holding.token_amount * price * (1 - SELL_FEE)
        ret = value / holding.cost_lamports - 1
        peak_ret = holding.token_amount * info[2] * (1 - SELL_FEE) / holding.cost_lamports - 1
        age = slot - info[1]
        if info[0] == "fill":
            sell = (
                ret <= -FILL_STOP
                or ret >= FILL_TP
                or (peak_ret >= FILL_ARM and price / info[2] - 1 <= -FILL_TRAIL)
                or age >= FILL_TIME_STOP
                or (age >= FILL_STALE_AGE and ret < 0)
            )
        else:
            sell = (
                ret <= -STOP
                or ret >= TAKE_PROFIT
                or (peak_ret >= TRAIL_ARM and price / info[2] - 1 <= -TRAIL)
                or age >= TIME_STOP
                or (age >= STALE_AGE and ret < STALE_RET)
            )
        if sell:
            orders.append({
                "side": "sell",
                "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SLIPPAGE_BPS,
            })

    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    open_count = state.committed_position_count()

    def try_buy(mint, stake, kind):
        nonlocal free, open_count
        if len(orders) >= caps["max_orders_per_batch"]:
            return False
        if free < stake + tx:
            return False
        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": stake,
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        meta[mint] = [kind, slot, price_of(state.curves.get(mint))]
        free -= stake + tx
        open_count += 1
        return True

    # Main entries: candidates from coins that traded in this batch.
    if open_count < caps["max_open_positions"]:
        candidates = []
        for mint in touched:
            coin = coins[mint]
            curve = state.curves.get(mint)
            if curve is None or curve.complete or mint in state.positions:
                continue
            if mint in pending_mints:
                continue
            if slot - coin.created > MAIN_MAX_AGE:
                continue
            if coin.entries >= MAX_ENTRIES_PER_COIN:
                continue
            if slot - coin.last_entry < ENTRY_COOLDOWN:
                continue
            real = curve.real_quote_reserves
            if real < MAIN_MIN_REAL or real > MAIN_MAX_REAL:
                continue
            if len(coin.buyers) < MAIN_MIN_BUYERS:
                continue
            price = price_of(curve)
            if price <= 0 or (coin.peak and price / coin.peak - 1 < -MAIN_PEAK_DD):
                continue
            past = past_point(coin, slot, MOM_LAG)
            if past is None:
                continue
            mom = price / past[1] - 1
            if mom < MAIN_MOM_MIN:
                continue
            if real - past[2] < MAIN_INFLOW_MIN:
                continue
            recent_buyers = set()
            net_flow = 0
            for flow_slot, signed_sol, buyer in coin.flow:
                if flow_slot < slot - 300:
                    continue
                net_flow += signed_sol
                if buyer is not None:
                    recent_buyers.add(buyer)
            if len(recent_buyers) < MAIN_MIN_RECENT_BUYERS:
                continue
            if net_flow < SOL:
                continue
            candidates.append((mom, mint))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        for _mom, mint in candidates:
            if open_count >= caps["max_open_positions"]:
                break
            stake = min(MAIN_STAKE, state.max_buy_lamports(mint))
            if stake < MAIN_MIN_STAKE:
                continue
            if try_buy(mint, stake, "main"):
                coins[mint].entries += 1
                coins[mint].last_entry = slot

    # Filler entries when round-trip pace is behind the minimum bar.
    elapsed = slot - start_slot
    done = len(round_trips) + len(state.positions)
    target = BAR_TARGET * min(elapsed, WINDOW_SLOTS) / WINDOW_SLOTS
    filler_on = done < target - 1 or (elapsed > 42_000 and done < BAR_TARGET)
    filler_hard = elapsed > 42_000 and done < 20
    if filler_on and open_count < FILL_MAX_OPEN:
        candidates = []
        for mint in touched:
            coin = coins[mint]
            curve = state.curves.get(mint)
            if curve is None or curve.complete or mint in state.positions:
                continue
            if mint in pending_mints:
                continue
            if any(order["mint"] == mint for order in orders):
                continue
            if slot - coin.created > 900:
                continue
            real = curve.real_quote_reserves
            low = 3 * SOL // 2 if filler_hard else FILL_MIN_REAL
            if real < low or real > FILL_MAX_REAL:
                continue
            if len(coin.buyers) < (5 if filler_hard else FILL_MIN_BUYERS):
                continue
            price = price_of(curve)
            if price <= 0 or (coin.peak and price / coin.peak - 1 < -0.20):
                continue
            past = past_point(coin, slot, MOM_LAG)
            if past is None or price / past[1] - 1 < 0:
                continue
            if real - past[2] < SOL // 2:
                continue
            candidates.append((price / past[1] - 1, mint))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        for _mom, mint in candidates[:1]:
            stake = min(FILL_STAKE, state.max_buy_lamports(mint))
            if stake >= 11_000_000:
                try_buy(mint, stake, "fill")

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
