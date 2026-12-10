#!/usr/bin/env python3
"""Surge-scalp paper-trading bot for make.fun pumpfun-replay/v2.

Protocol: newline-delimited JSON on stdin (hello, batch..., done);
one {"type": "reply", "seq": <seq>, "orders": [...]} per batch on stdout.

Strategy (all my own design, tuned for a 6h window):
  * Watch every mint's trade flow in a short slot window.
  * Buy a mint only while it is young and its recent flow is dominated by
    buys whose size is large and whose price is climbing fast.
  * Stake a small fixed amount per mint, capped by the harness order-size
    cap, so one bad coin cannot hurt the book.
  * Exit on take-profit, stop-loss, a trailing stop off the peak, a max
    hold, or when the mint goes quiet below cost. One entry per mint per
    run: an exit is never chased straight back into the same coin.
  * Flattening at the end is the harness's closing mark; this bot never
    holds a position it cannot price from the latest marks.

Determinism: no randomness, no clock, no network, no environment reads.
Money is integer lamports; ratios are plain float division of integers,
which is deterministic for identical inputs. Mints are always visited in
sorted order so iteration order can never change the replies.
"""

import json
import sys
from collections import deque

LAMPORTS_PER_SOL = 1_000_000_000

# --- strategy knobs (all in slots / lamports / ratios) -----------------------
FLOW_WINDOW_SLOTS = 150       # how far back buy/sell flow is counted
MIN_TRADES = 5                # trades a mint needs before it can be bought
MIN_BUY_FLOW_LAMPORTS = 4 * LAMPORTS_PER_SOL   # buy volume in the window
MIN_BUY_SHARE = 0.70          # buys must dominate the window's flow
MIN_RISE = 1.05               # price now vs price at the window's first trade
MAX_AGE_SLOTS = 1000          # only buy mints this young (from CreateEvent)
STAKE_LAMPORTS = 100_000_000  # 0.10 SOL per entry
CASH_RESERVE_LAMPORTS = 50_000_000  # keep this much cash unspent
BUY_SLIPPAGE_BPS = 1000       # fills land 2 slots later; a surging coin
SELL_SLIPPAGE_BPS = 1000      # moves fast, so allow a wide tolerance
TAKE_PROFIT = 1.08            # sell when the mark is 8% above entry
STOP_LOSS = 0.94              # sell when the mark is 6% below entry
TRAIL_DROP = 0.96             # sell when the mark falls 4% off its peak
MAX_HOLD_SLOTS = 600          # sell when a position gets this old
STALE_SLOTS = 600             # sell a loser that has not traded in this long


def price_from_reserves(virtual_quote, virtual_token):
    """SOL per token from a bonding curve's virtual reserves."""
    if virtual_token <= 0:
        return None
    return virtual_quote / virtual_token


class MintState:
    __slots__ = (
        "created_slot", "complete", "trades", "last_price",
        "last_trade_slot", "real_quote_reserves", "entry_price",
        "entry_slot", "peak_price", "entry_tokens", "exited",
    )

    def __init__(self, created_slot):
        self.created_slot = created_slot
        self.complete = False
        # (slot, is_buy, sol_lamports, price) — newest last, pruned by slot.
        self.trades = deque()
        self.last_price = None
        self.last_trade_slot = None
        self.real_quote_reserves = None
        self.entry_price = None
        self.entry_slot = None
        self.peak_price = None
        self.entry_tokens = 0
        # True once this bot has exited a position in the mint: one entry
        # per mint per run, so a take-profit is never chased straight back
        # into the same coin at the top of its surge.
        self.exited = False


class Bot:
    def __init__(self, hello):
        self.seed = hello.get("seed", "0")
        self.capital = int(hello["capital"]["lamports"])
        caps = hello["caps"]
        self.max_open_positions = int(caps["max_open_positions"])
        self.max_order_bps = int(caps["max_order_bps_of_real_reserve"])
        self.max_orders_per_batch = int(caps["max_orders_per_batch"])
        self.latency_slots = int(hello.get("latency_slots", 0))
        fees = hello["fees"]
        self.base_fee = int(fees["base_fee_lamports"])
        self.priority_fee = int(fees["priority_fee_lamports"])
        self.cash = self.capital
        self.mints = {}
        self.order_counter = 0
        self.pending_buys = {}   # client_id -> mint (buys awaiting a fill)
        self.held = {}           # mint -> dict(entry_price, entry_slot, peak)
        self.slot = 0

    # -- state updates ------------------------------------------------------
    def mint_state(self, mint, slot):
        st = self.mints.get(mint)
        if st is None:
            st = MintState(slot)
            self.mints[mint] = st
        return st

    def apply_event(self, ev):
        kind = ev.get("event")
        mint = ev.get("mint")
        if mint is None:
            return
        slot = int(ev.get("slot", self.slot))
        st = self.mint_state(mint, slot)
        if kind == "CreateEvent":
            st.created_slot = slot
        elif kind == "CompleteEvent":
            st.complete = True
        elif kind == "TradeEvent":
            sol = int(ev["sol_amount"])
            price = price_from_reserves(
                int(ev["virtual_quote_reserves"]),
                int(ev["virtual_token_reserves"]),
            )
            st.trades.append((slot, bool(ev["is_buy"]), sol, price))
            st.last_price = price
            st.last_trade_slot = slot
            st.real_quote_reserves = int(ev["real_quote_reserves"])
            # Prune trades older than the flow window (plus slack).
            cutoff = slot - FLOW_WINDOW_SLOTS
            while st.trades and st.trades[0][0] < cutoff:
                st.trades.popleft()

    def apply_mark(self, mark):
        mint = mark["mint"]
        slot = int(mark.get("slot", self.slot))
        st = self.mint_state(mint, slot)
        price = price_from_reserves(
            int(mark["virtual_quote_reserves"]),
            int(mark["virtual_token_reserves"]),
        )
        if price is not None:
            st.last_price = price
        st.real_quote_reserves = int(mark["real_quote_reserves"])

    def apply_fill(self, fill):
        if fill.get("status") != "filled":
            self.pending_buys.pop(fill.get("client_id", ""), None)
            return
        mint = fill["mint"]
        st = self.mint_state(mint, self.slot)
        if fill["side"] == "buy":
            self.pending_buys.pop(fill.get("client_id", ""), None)
            tokens = int(fill["token_amount"])
            quote = int(fill["quote_lamports"])
            if tokens > 0:
                st.entry_price = quote / tokens
                st.entry_slot = int(fill["slot"])
                st.peak_price = st.entry_price
                st.entry_tokens = tokens
        else:
            # A sell fill closes the position we tracked for this mint.
            st.entry_price = None
            st.entry_slot = None
            st.peak_price = None
            st.entry_tokens = 0
            st.exited = True

    def sync_account(self, account):
        self.cash = int(account["cash_lamports"])
        live = set()
        for pos in account.get("positions", []):
            mint = pos["mint"]
            tokens = int(pos["token_amount"])
            if tokens <= 0:
                continue
            live.add(mint)
            st = self.mint_state(mint, self.slot)
            if st.entry_price is None and int(pos["cost_lamports"]) > 0:
                # Position opened without a fill we saw (e.g. first batch
                # after a restart): cost basis from the account itself.
                st.entry_price = int(pos["cost_lamports"]) / tokens
                st.entry_slot = self.slot
                st.peak_price = st.entry_price
                st.entry_tokens = tokens
        # Drop entry records for positions the account no longer holds.
        for mint in list(self.mints):
            st = self.mints[mint]
            if st.entry_price is not None and mint not in live:
                st.entry_price = None
                st.entry_slot = None
                st.peak_price = None
                st.entry_tokens = 0

    # -- decisions ----------------------------------------------------------
    def window_flow(self, st, now_slot):
        """(buy_lamports, sell_lamports, first_price) in the flow window."""
        cutoff = now_slot - FLOW_WINDOW_SLOTS
        buy = 0
        sell = 0
        first_price = None
        for slot, is_buy, sol, price in st.trades:
            if slot < cutoff:
                continue
            if first_price is None and price is not None:
                first_price = price
            if is_buy:
                buy += sol
            else:
                sell += sol
        return buy, sell, first_price

    def buy_size(self, st):
        """Stake, capped by the harness order-size cap on real reserves.

        The cap is checked against the decision-time real reserves, which
        can move between the last mark and the fill, so take only 80% of
        the computed cap to stay clear of max_order_size rejections.
        """
        size = STAKE_LAMPORTS
        if st.real_quote_reserves is not None and self.max_order_bps > 0:
            cap = st.real_quote_reserves * self.max_order_bps // 10000
            cap = cap * 4 // 5
            if cap < size:
                size = cap
        return size

    def decide(self, batch):
        orders = []
        now_slot = int(batch["slot"])
        self.slot = now_slot

        # 1. Exits first: every held position is re-priced from the marks.
        held_mints = sorted(self.mints)
        for mint in held_mints:
            st = self.mints[mint]
            if st.entry_price is None:
                continue
            price = st.last_price
            if price is None:
                continue
            if price > st.peak_price:
                st.peak_price = price
            reason = None
            if price >= st.entry_price * TAKE_PROFIT:
                reason = "take-profit"
            elif price <= st.entry_price * STOP_LOSS:
                reason = "stop-loss"
            elif price <= st.peak_price * TRAIL_DROP and price > st.entry_price:
                reason = "trailing-stop"
            elif now_slot - st.entry_slot > MAX_HOLD_SLOTS:
                reason = "max-hold"
            elif (
                price < st.entry_price
                and st.last_trade_slot is not None
                and now_slot - st.last_trade_slot > STALE_SLOTS
            ):
                reason = "stale-loser"
            if reason is None:
                continue
            tokens = st.entry_tokens
            if tokens <= 0:
                continue
            self.order_counter += 1
            orders.append({
                "side": "sell",
                "client_id": "sell-%d" % self.order_counter,
                "mint": mint,
                "token_amount": str(tokens),
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            })
            # Assume the sell lands; the fill (or the account sync) will
            # correct this if it does not.
            st.entry_price = None
            st.entry_slot = None
            st.peak_price = None
            st.entry_tokens = 0
            st.exited = True
            if len(orders) >= self.max_orders_per_batch:
                return orders

        # 2. Entries: young mints with a strong, rising buy surge.
        open_positions = sum(
            1 for st in self.mints.values() if st.entry_price is not None
        )
        open_positions += len(self.pending_buys)
        for mint in sorted(self.mints):
            if len(orders) >= self.max_orders_per_batch:
                break
            if open_positions >= self.max_open_positions:
                break
            st = self.mints[mint]
            if st.complete or st.entry_price is not None or st.exited:
                continue
            if mint in self.pending_buys.values():
                continue
            if now_slot - st.created_slot > MAX_AGE_SLOTS:
                continue
            if len(st.trades) < MIN_TRADES:
                continue
            buy, sell, first_price = self.window_flow(st, now_slot)
            if buy < MIN_BUY_FLOW_LAMPORTS:
                continue
            total = buy + sell
            if total <= 0 or buy / total < MIN_BUY_SHARE:
                continue
            if first_price is None or st.last_price is None:
                continue
            if st.last_price < first_price * MIN_RISE:
                continue
            size = self.buy_size(st)
            if size <= 0:
                continue
            if self.cash < size + CASH_RESERVE_LAMPORTS + self.base_fee + self.priority_fee:
                continue
            self.order_counter += 1
            client_id = "buy-%d" % self.order_counter
            self.pending_buys[client_id] = mint
            orders.append({
                "side": "buy",
                "client_id": client_id,
                "mint": mint,
                "quote_lamports": str(size),
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
            open_positions += 1
            # Spend the cash on paper now so one batch cannot over-commit.
            self.cash -= size
        return orders


def main():
    out = sys.stdout
    bot = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        mtype = msg.get("type")
        if mtype == "hello":
            bot = Bot(msg)
        elif mtype == "batch":
            if bot is None:
                continue
            for ev in msg.get("events", []):
                bot.apply_event(ev)
            for mark in msg.get("marks", []):
                bot.apply_mark(mark)
            for fill in msg.get("fills", []):
                bot.apply_fill(fill)
            bot.sync_account(msg.get("account", {"cash_lamports": "0", "positions": []}))
            orders = bot.decide(msg)
            out.write(json.dumps(
                {"type": "reply", "seq": msg["seq"], "orders": orders},
                separators=(",", ":"),
            ) + "\n")
            out.flush()
        elif mtype == "done":
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
