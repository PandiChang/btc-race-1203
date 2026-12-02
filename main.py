#!/usr/bin/env python3
"""Rubber-band reversion ladder - make.fun BTC 24h race entry.

Trades cbBTC on 1-minute bars over the agent-fun/bars-replay/v1 line
protocol (newline-delimited JSON on stdin/stdout). Python 3 standard
library only, no network, no clock, no files: the same bars always
produce the same orders.

Idea: on a one-minute tape a stretched price usually snaps back. The
bot keeps a rolling mean and standard deviation of the last 120
closes, expresses the latest close as a z-score, and buys only when
the price is stretched well below its own recent mean - far enough
that a snap back to the mean pays the roughly 30 bps a round trip
costs in fees, slippage and pool impact. It ladders in a second,
smaller tranche if the stretch deepens, and leaves on any of four
exits: the reversion completes (z back near zero), a profit target
over the position's average cost, a hard stop under it, or a time
stop. After a stopped-out exit it sits out longer than after a
winning one, and it never trades a tape too quiet for the round
trip to pay.
"""

import json
import math
import sys

SYMBOL = "CBBTC"

# --- strategy constants (z in hundredths of a sigma, money in bps) ---
WINDOW = 120            # bars of closes behind the rolling mean/sigma
Z_ENTER = -170          # first tranche at z <= -1.70 sigma
Z_ADD = -245            # second tranche at z <= -2.45 sigma
Z_EXIT = -10            # reversion done at z >= -0.10 sigma
Z_BROKEN = -420         # stretch far past entry: the thesis is broken
MIN_VOL_BPS = 16        # sigma/mean floor: quieter tape cannot pay costs
TRANCHE1_BPS = 5500     # first buy: 55% of cash
TRANCHE2_BPS = 3500     # second buy: 35% of equity
ADD_GAP_BARS = 20       # bars between the two tranches
TARGET_BPS = 65         # profit target over average cost
Z_EXIT_MIN_BPS = 35     # z-exit only once it locks in a real margin
Z_EXIT_MIN_BARS = 12    # and only after this many bars in the position
BROKEN_MIN_BARS = 5     # the broken-stretch exit waits this long too
ENTRY_WARMUP_BARS = 360  # no entries in the first 6 hours of a window
SLOPE_BLOCK_BPS = 45    # 120-bar mean fell more than this in 120 bars:
                        # an established slide, not a dip - stay out
STOP_BPS = 260          # catastrophic stop under average cost
TIME_STOP_BARS = 300    # longest hold, in bars
COOLDOWN_BARS = 30      # pause after a normal exit
STOP_COOLDOWN_BARS = 150  # longer pause after a stopped-out exit
IMPACT_CAP_BPS = 8      # size a buy so its own impact stays under this
MAX_SLIPPAGE_BPS = 250  # per-order slippage guard vs the latest close


class Bot:
    def __init__(self):
        self.closes = []          # recent closes, integer price units
        self.bar_no = 0           # batches seen
        self.order_no = 0
        self.tranches = 0         # buys in the current position
        self.entry_bar = -1       # bar_no of the first fill of the position
        self.last_buy_bar = -10 ** 9
        self.cooldown_until = -1  # first bar_no a new entry is allowed
        self.was_holding = False

    # -- helpers ------------------------------------------------------
    def _next_id(self, side):
        self.order_no += 1
        return "%s%d" % (side, self.order_no)

    def _stats(self):
        n = len(self.closes)
        if n < WINDOW:
            return None
        window = self.closes[-WINDOW:]
        mean = sum(window) / float(WINDOW)
        var = sum((c - mean) ** 2 for c in window) / float(WINDOW)
        return mean, math.sqrt(var)

    def _slope_bps(self):
        """Fall of the rolling mean over the last WINDOW bars, in bps.

        Compares the mean of the latest window with the mean of the
        window before it; negative means the tape's centre of gravity
        is sinking. Needs 2 * WINDOW closes.
        """
        if len(self.closes) < 2 * WINDOW:
            return 0
        now = sum(self.closes[-WINDOW:]) / float(WINDOW)
        before = sum(self.closes[-2 * WINDOW:-WINDOW]) / float(WINDOW)
        if before <= 0:
            return 0
        return int((now - before) * 10000.0 / before)

    # -- one batch ----------------------------------------------------
    def on_batch(self, msg):
        self.bar_no += 1
        account = msg["account"]
        cash = int(account["cash_quote_units"])
        qty = 0
        cost = 0
        for pos in account["positions"]:
            if pos["symbol"] == SYMBOL:
                qty = int(pos["qty"])
                cost = int(pos["cost_quote_units"])
        equity = int(account["equity_quote_units"])

        bar = None
        for b in msg["bars"]:
            if b["symbol"] == SYMBOL:
                bar = b
        if bar is None:
            return []
        close = int(bar["c"])
        self.closes.append(close)
        if len(self.closes) > 4 * WINDOW:
            self.closes = self.closes[-2 * WINDOW:]

        holding = qty > 0
        if holding and not self.was_holding:
            self.entry_bar = self.bar_no
            self.tranches = 1
        if not holding and self.was_holding:
            self.tranches = 0
        self.was_holding = holding

        stats = self._stats()
        if stats is None:
            return []
        mean, sigma = stats
        if mean <= 0 or sigma <= 0:
            return []
        z100 = int((close - mean) * 100.0 / sigma)  # z in hundredths
        vol_bps = sigma * 10000.0 / mean

        orders = []

        if holding:
            # average cost in the same integer price units as the bars:
            # cost is quote units (1e6 per USDC), qty is base units
            # (1e8 per coin) and price units are 1e5 per USDC, so
            # avg = cost * 10**7 // qty.
            avg_cost = (cost * 10000000) // qty if qty else 0
            held_bars = self.bar_no - self.entry_bar
            exit_now = False
            stopped = False
            if avg_cost > 0 and close * 10000 <= avg_cost * (10000 - STOP_BPS):
                exit_now = True
                stopped = True
            elif z100 <= Z_BROKEN and held_bars >= BROKEN_MIN_BARS:
                exit_now = True
                stopped = True
            elif avg_cost > 0 and close * 10000 >= avg_cost * (10000 + TARGET_BPS):
                exit_now = True
            elif held_bars >= TIME_STOP_BARS:
                exit_now = True
            elif (held_bars >= Z_EXIT_MIN_BARS and z100 >= Z_EXIT
                    and avg_cost > 0
                    and close * 10000 >= avg_cost * (10000 + Z_EXIT_MIN_BPS)):
                # the snap back happened; take it once it pays the costs
                exit_now = True
            if exit_now:
                orders.append({
                    "side": "sell",
                    "client_id": self._next_id("s"),
                    "symbol": SYMBOL,
                    "qty": str(qty),
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                pause = STOP_COOLDOWN_BARS if stopped else COOLDOWN_BARS
                self.cooldown_until = self.bar_no + pause
                return orders
            # ladder the second tranche into a deeper stretch, but
            # never add while the tape's mean is in an established slide
            if (self.tranches == 1 and z100 <= Z_ADD
                    and self.bar_no - self.last_buy_bar >= ADD_GAP_BARS
                    and vol_bps >= MIN_VOL_BPS
                    and self._slope_bps() >= -SLOPE_BLOCK_BPS):
                notional = self._buy_size(equity * TRANCHE2_BPS // 10000,
                                          cash, bar)
                if notional > 0:
                    orders.append(self._buy(notional))
                    self.tranches = 2
            return orders

        # flat: look for a stretched close worth buying. The stretch
        # alone is not enough - the bar must have stopped falling
        # (an uptick or a flat bar), or the entry catches a knife.
        # The first hours of a window are warmup: no entries there.
        if self.bar_no < self.cooldown_until:
            return []
        if self.bar_no < ENTRY_WARMUP_BARS:
            return []
        if self._slope_bps() < -SLOPE_BLOCK_BPS:
            return []
        if (z100 <= Z_ENTER and vol_bps >= MIN_VOL_BPS
                and len(self.closes) >= 2
                and close >= self.closes[-2]):
            notional = self._buy_size(cash * TRANCHE1_BPS // 10000, cash, bar)
            if notional > 0:
                orders.append(self._buy(notional))
                self.tranches = 1
        return orders

    # -- order construction -------------------------------------------
    def _buy_size(self, want, cash, bar):
        """Cap a buy by cash, by the 1 USDC minimum and by its impact."""
        notional = min(want, cash)
        depth = int(bar["c_depth"][0]) if bar["c_depth"] else 0
        if depth > 0:
            # impact of a buy of size a is about a/depth; keep it small
            cap = depth * IMPACT_CAP_BPS // 10000
            notional = min(notional, cap)
        if notional < 1000000:  # below the 1 USDC minimum notional
            return 0
        return notional

    def _buy(self, notional):
        self.last_buy_bar = self.bar_no
        return {
            "side": "buy",
            "client_id": self._next_id("b"),
            "symbol": SYMBOL,
            "notional_quote_units": str(notional),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "batch":
            reply = {"type": "reply", "seq": msg["seq"],
                     "orders": bot.on_batch(msg)}
            out.write(json.dumps(reply) + "\n")
            out.flush()
        elif kind == "done":
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
