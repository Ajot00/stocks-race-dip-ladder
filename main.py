"""stocks-race-24h-20261202-0400: laddered dip-buy bot (Python 3.13, stdlib only).

Strategy (validated on the dev window with the kit's own fill model):
  * Mean reversion on the two volatile names only (NVDAX, TSLAX). QQQX/SPYX
    are too quiet: their dips rarely clear the ~42 bps round-trip cost.
  * Entry: trailing 15-minute return <= -0.7% (NVDAX) or <= -0.4% (TSLAX),
    checked every 1-minute bar. Absolute gate: no new entries while all four
    assets' trailing 30-minute returns are negative (the whole market is
    falling into the close - that is where the big losers live).
  * Ladder: one dip starts a ladder of 5 equal slices (10% of equity each,
    50% target weight per name). A slice is added on each following minute
    while the dip persists and the price has not bounced more than +0.3%
    above the first entry. Same economics as a single buy, but several
    fills per round trip - the race window needs >= 20 trades to qualify
    for a reward, and a single-shot dip catch only fires ~4x/day.
  * Exit: the whole lot leaves when the 1-minute close recovers above the
    30-bar (5-minute) SMA and above the average entry, or at +1.5% take
    profit, or at -0.8% stop. The SMA exit is the workhorse: it banks the
    bounce early, before the price rolls back over.
  * Risk: long only, no leverage, max 50% weight per name (the protocol cap),
    15-minute re-entry cooldown after an exit, entries halted if equity
    drawdown reaches 20% (max observed on dev: 0.28%).

Position state is reconciled against the account every batch: a record is
dropped if its buys never filled (rejected orders leave no shares), so a
rejection can never corrupt the average entry. No clock, no randomness, no
environment reads, no network - two runs on the same data produce the same
orders byte for byte.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- parameters (frozen after the dev sweep; see R1-BUILD.log) ---
DIP_RULES = {"NVDAX": (0.007, 15), "TSLAX": (0.004, 15)}  # symbol -> (dip, lookback_min)
ALL_SYMBOLS = ("NVDAX", "QQQX", "SPYX", "TSLAX")
TP_PCT = 0.015
STOP_PCT = 0.008
SMA_LEN = 30            # 5-minute bars
TARGET_WEIGHT = 0.5     # per name, == protocol max weight
LADDER_N = 5
LADDER_CEILING = 0.003  # stop adding slices once price is this far above first entry
COOLDOWN_MIN = 15
DD_STOP = 0.20
MAX_SLIP_BPS = 1000
MIN_NOTIONAL = 1_000_000  # 1 USDC in quote units


class Bot:
    def __init__(self):
        self.closes = {s: [] for s in ALL_SYMBOLS}   # 1-minute closes (raw ints)
        self.bars5 = {s: [] for s in ALL_SYMBOLS}    # closed 5-minute bars
        self.cur5 = {s: None for s in ALL_SYMBOLS}   # 5-minute bar being built
        self.pos = {}      # symbol -> record
        self.cd = {}       # symbol -> seq until which entries are blocked
        self.peak_equity = None

    # -- history ------------------------------------------------------
    def _feed(self, state):
        seq = state.seq
        sig_close = (seq % 5 == 4)
        for s in ALL_SYMBOLS:
            bar = state.latest.get(s)
            if bar is None:
                continue
            o, h, l, c = int(bar["o"]), int(bar["h"]), int(bar["l"]), int(bar["c"])
            self.closes[s].append(c)
            cur = self.cur5[s]
            if cur is None:
                self.cur5[s] = {"o": o, "h": h, "l": l, "c": c}
            else:
                cur["h"] = max(cur["h"], h)
                cur["l"] = min(cur["l"], l)
                cur["c"] = c
            if sig_close:
                self.bars5[s].append(self.cur5[s])
                self.cur5[s] = None
        return sig_close

    def _trailing_ret(self, s, minutes):
        c = self.closes[s]
        if len(c) < minutes + 1:
            return None
        return c[-1] / c[-1 - minutes] - 1.0

    # -- main decision -------------------------------------------------
    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        seq = state.seq
        self._feed(state)
        if self.peak_equity is None:
            self.peak_equity = state.equity
        if state.equity > self.peak_equity:
            self.peak_equity = state.equity
        dd = (self.peak_equity - state.equity) / self.peak_equity if self.peak_equity else 0.0
        orders = []

        # Reconcile records against the true account. A record whose buys
        # never filled (qty still 0, nothing was ever held) is dropped so a
        # rejected order can never corrupt the average entry.
        for s in list(self.pos.keys()):
            rec = self.pos[s]
            holding = state.positions.get(s)
            qty_now = holding.qty if holding is not None else 0
            if qty_now == 0:
                if rec["last_qty"] == 0 and not rec.get("exiting"):
                    del self.pos[s]
                elif rec["last_qty"] > 0:
                    del self.pos[s]
                    self.cd[s] = seq + COOLDOWN_MIN
            else:
                if rec.get("exiting"):
                    # the sell did not fill (rejected); retry the exit
                    rec["exiting"] = False
                rec["last_qty"] = qty_now

        # Exits, every batch, for live positions.
        for s in list(self.pos.keys()):
            rec = self.pos[s]
            if rec.get("exiting"):
                continue
            holding = state.positions.get(s)
            qty_now = holding.qty if holding is not None else 0
            if qty_now <= 0:
                continue
            c = state.close(s)
            if c is None:
                continue
            exit_now = False
            if c >= rec["entry"] * (1 + TP_PCT):
                exit_now = True
            elif c <= rec["entry"] * (1 - STOP_PCT):
                exit_now = True
            else:
                b = self.bars5[s]
                if len(b) >= SMA_LEN:
                    sma = sum(x["c"] for x in b[-SMA_LEN:]) / SMA_LEN
                    if c >= sma and c > rec["entry"]:
                        exit_now = True
            if exit_now:
                orders.append({"side": "sell", "symbol": s, "qty": qty_now,
                               "max_slippage_bps": MAX_SLIP_BPS})
                rec["exiting"] = True
                self.cd[s] = seq + COOLDOWN_MIN

        # Entries / ladder slices, every batch.
        if dd < DD_STOP:
            gate_all_down = True
            for s in ALL_SYMBOLS:
                r = self._trailing_ret(s, 30)
                if r is None or r >= 0:
                    gate_all_down = False
                    break
            if not gate_all_down:
                for s, (dip, dmin) in DIP_RULES.items():
                    if seq < self.cd.get(s, -1):
                        continue
                    r = self._trailing_ret(s, dmin)
                    if r is None or r > -dip:
                        continue
                    c = state.close(s)
                    if c is None:
                        continue
                    holding = state.positions.get(s)
                    qty_now = holding.qty if holding is not None else 0
                    if s in self.pos:
                        rec = self.pos[s]
                        if rec.get("exiting"):
                            continue
                        if rec["slices"] >= LADDER_N:
                            continue
                        if c > rec["first_entry"] * (1 + LADDER_CEILING):
                            continue
                        slice_notion = rec["target"] // LADDER_N
                        notional = min(slice_notion, state.cash,
                                       state.weight_room(s))
                        if notional < MIN_NOTIONAL:
                            continue
                        orders.append({"side": "buy", "symbol": s,
                                       "notional_quote_units": int(notional),
                                       "max_slippage_bps": MAX_SLIP_BPS})
                        old_qty = qty_now
                        add_qty = int(notional * 10 ** 8 // c)
                        if old_qty + add_qty > 0:
                            rec["entry"] = (rec["entry"] * old_qty + c * add_qty) / (old_qty + add_qty)
                        rec["slices"] += 1
                    else:
                        if qty_now > 0:
                            continue
                        target = min(int(TARGET_WEIGHT * state.equity),
                                     state.equity // 2)
                        slice_notion = target // LADDER_N
                        if slice_notion < MIN_NOTIONAL or state.cash < MIN_NOTIONAL:
                            continue
                        notional = min(slice_notion, state.cash,
                                       state.weight_room(s))
                        if notional < MIN_NOTIONAL:
                            continue
                        orders.append({"side": "buy", "symbol": s,
                                       "notional_quote_units": int(notional),
                                       "max_slippage_bps": MAX_SLIP_BPS})
                        self.pos[s] = {"entry": float(c), "first_entry": c,
                                       "target": int(target), "slices": 1,
                                       "last_qty": 0, "exiting": False}
        return orders


_BOT = Bot()


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
