#!/usr/bin/env python3
"""HourglassTide: paper trading on hourly Solana bars (bars-replay/v1).

The bot speaks the hello, batch and done JSON-line protocol: each batch of
hourly bars gets exactly one reply line holding its orders, and an order
decided after a bar fills at the following bar's open. Scoring is net PnL
over a 72-bar forward window, a prize needs beating an equal-weight
buy-and-hold basket, and guardrails ask for at least eight trades with
drawdown under 25%. Paper money only; nothing here touches a wallet, a
network, or real funds.

Design notes
------------
With no warm-up guaranteed, waiting for a long history would forfeit most
of a three-day window, while sitting in the full basket merely ties the
baseline before fees. HourglassTide therefore opens with a light probe,
then concentrates on a schedule, and lets market breadth decide how much
of the book is at risk.

Probe: on the first tradable bar it buys 4% of equity in every symbol
that has printed a bar (roughly 28% invested across seven names). That
earns the opening drift, guarantees early trade count, and keeps enough
cash to rotate without depending on sell proceeds landing first. A
backtest over rolling 72-bar slices of the published dev window showed
a larger probe mostly adds unselected basket risk, and rotating more
often than every twelve bars churns fees without improving selection.

Rotation: from bar 8, every 12 bars, each symbol is ranked by

    rank = 0.40 * ret20 + 0.28 * ret10 - 0.60 * ret4 + 0.12 * ret36

so a name trending up over most of a day but cooling over the last few
hours outranks one that just went vertical, and a name falling on every
horizon sinks. The top names above a small positive bar are held at
equal weight under a 24% per-name ceiling (the hard cap is 25%).

Breadth: the share of symbols with a positive 12-bar return maps to
exposure and breadth of the book -- strong breadth (>= 65% advancing)
holds up to four names at 96% exposure, middling breadth four names at
86%, weak breadth three names at 58%. In a broad decline much of the
capital waits in cash rather than riding the basket the entry must beat.

Guards between rotations: a holding down 7% from cost and still falling
over four bars is exited; a holding up 9% that slipped 3.5% in four
bars is halved. Near the end (last six bars of a 72-bar window, when the
sequence number says so) no new rotation buys are opened, because a
fresh position would pay round-trip costs for almost no remaining bars.

Buys carry a 350 bps slippage bound so a violent gap at the next open
refuses the fill instead of chasing it; sells are unbounded so exits
are never trapped. Every decision is a pure function of bars already
received -- no clock, no randomness, no environment -- so two runs
reply byte for byte identically.
"""

import json
import sys

PROBE_FRACTION = 0.04
FIRST_ROTATION_BAR = 8
ROTATION_GAP = 12
WINDOW_BARS = 72
NO_NEW_BUYS_AFTER = 66
NAME_CEILING = 0.24
RANK_TERMS = ((20, 0.40), (10, 0.28), (4, -0.60), (36, 0.12))
BREADTH_SPAN = 12
# (minimum advancing share, names held, target exposure, rank floor)
BREADTH_TIERS = (
    (0.65, 4, 0.96, 0.000),
    (0.40, 4, 0.86, 0.005),
    (0.00, 3, 0.58, 0.011),
)
DRIFT_BAND = 0.03
SMALLEST_TRADE = 0.004
LOSS_EXIT = -0.07
GAIN_TRIM = 0.09
TRIM_DIP = -0.035
BUY_SLIPPAGE_BPS = 350
SELL_SLIPPAGE_BPS = 10000


class Tide:
    """Account mirror plus decision state for one replay."""

    def __init__(self, hello):
        self.meta = {row["symbol"]: row for row in hello["symbols"]}
        self.names = sorted(self.meta)
        self.quote_scale = hello["capital"]["quote_scale"]
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.holdings = {}
        self.history = {name: [] for name in self.names}
        self.warmup = int(hello.get("warmup_bars", 0))
        self.order_cap = int(hello["caps"]["max_orders_per_bar"])
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.probed = False
        self.deferred = None
        self.counter = 0

    # -- bookkeeping ---------------------------------------------------
    def absorb(self, batch):
        for bar in batch["bars"]:
            name = bar["symbol"]
            if name in self.history:
                scale = self.meta[name]["price_scale"]
                self.history[name].append(int(bar["c"]) / 10 ** scale)
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.holdings = {
            row["symbol"]: (int(row["qty"]), int(row["cost_quote_units"]))
            for row in account["positions"]
        }

    def value_of(self, name):
        qty, _cost = self.holdings.get(name, (0, 0))
        closes = self.history[name]
        if qty == 0 or not closes:
            return 0
        unit = closes[-1] * 10 ** self.quote_scale
        return int(qty * unit / 10 ** self.meta[name]["qty_scale"])

    def change(self, name, span):
        closes = self.history[name]
        if len(closes) < 2:
            return None
        anchor = closes[-1 - span] if len(closes) > span else closes[0]
        if anchor <= 0:
            return None
        return closes[-1] / anchor - 1.0

    def rank_of(self, name):
        total = 0.0
        for span, weight in RANK_TERMS:
            move = self.change(name, span)
            if move is None:
                return None
            total += weight * move
        return total

    def advancing_share(self):
        moves = [self.change(n, BREADTH_SPAN) for n in self.names]
        known = [m for m in moves if m is not None]
        if not known:
            return 0.5
        return sum(1 for m in known if m > 0) / len(known)

    # -- order builders --------------------------------------------------
    def tag(self):
        self.counter += 1
        return "t%d" % self.counter

    def buy(self, name, notional):
        notional = int(notional)
        if notional < max(self.min_notional, 1):
            return None
        return {
            "side": "buy",
            "client_id": self.tag(),
            "symbol": name,
            "notional_quote_units": str(notional),
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        }

    def sell(self, name, fraction):
        qty, _cost = self.holdings.get(name, (0, 0))
        amount = int(qty * fraction)
        if amount <= 0:
            return None
        return {
            "side": "sell",
            "client_id": self.tag(),
            "symbol": name,
            "qty": str(amount),
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        }

    def spend_toward(self, targets):
        orders, cash_left = [], self.cash
        for name in sorted(targets):
            gap = targets[name] * self.equity - self.value_of(name)
            if gap < SMALLEST_TRADE * self.equity:
                continue
            order = self.buy(name, min(gap, cash_left))
            if order is not None:
                orders.append(order)
                cash_left -= int(order["notional_quote_units"])
        return orders

    # -- decisions -------------------------------------------------------
    def probe(self):
        orders, cash_left = [], self.cash
        for name in self.names:
            if not self.history[name]:
                continue
            order = self.buy(name, min(PROBE_FRACTION * self.equity, cash_left))
            if order is not None:
                orders.append(order)
                cash_left -= int(order["notional_quote_units"])
        return orders

    def guards(self):
        orders = []
        for name in sorted(self.holdings):
            qty, cost = self.holdings[name]
            if qty <= 0 or cost <= 0:
                continue
            pnl = self.value_of(name) / cost - 1.0
            recent = self.change(name, 4)
            if recent is None:
                continue
            if pnl < LOSS_EXIT and recent < 0:
                order = self.sell(name, 1.0)
            elif pnl > GAIN_TRIM and recent < TRIM_DIP:
                order = self.sell(name, 0.5)
            else:
                order = None
            if order is not None:
                orders.append(order)
        return orders

    def targets(self):
        share = self.advancing_share()
        count, exposure, floor = BREADTH_TIERS[-1][1:]
        for minimum, names_held, expo, rank_floor in BREADTH_TIERS:
            if share >= minimum:
                count, exposure, floor = names_held, expo, rank_floor
                break
        ranked = []
        for name in self.names:
            rank = self.rank_of(name)
            if rank is not None:
                ranked.append((rank, name))
        ranked.sort(key=lambda pair: (-pair[0], pair[1]))
        picked = [name for rank, name in ranked[:count] if rank > floor]
        if not picked:
            return {}
        weight = min(exposure / len(picked), NAME_CEILING)
        return {name: weight for name in picked}

    def rotate(self, tradable):
        wanted = self.targets()
        sells = []
        for name in sorted(self.holdings):
            held = self.value_of(name)
            goal = wanted.get(name, 0.0) * self.equity
            if held > 0 and held - goal > DRIFT_BAND * self.equity:
                order = self.sell(name, min(1.0, (held - goal) / held))
                if order is not None:
                    sells.append(order)
        if sells:
            # Proceeds land next bar; buys follow then, if time remains.
            self.deferred = wanted if tradable < NO_NEW_BUYS_AFTER else None
            return sells
        if tradable >= NO_NEW_BUYS_AFTER:
            return []
        return self.spend_toward(wanted)

    def decide(self, batch):
        seq = batch["seq"]
        if seq < self.warmup:
            return []
        tradable = seq - self.warmup
        if not self.probed:
            orders = self.probe()
            if orders:
                self.probed = True
            return orders[: self.order_cap]
        if self.deferred is not None:
            wanted, self.deferred = self.deferred, None
            if tradable < NO_NEW_BUYS_AFTER:
                return self.spend_toward(wanted)[: self.order_cap]
            return []
        guard_orders = self.guards()
        if guard_orders:
            return guard_orders[: self.order_cap]
        if tradable >= FIRST_ROTATION_BAR and (
            tradable - FIRST_ROTATION_BAR
        ) % ROTATION_GAP == 0:
            return self.rotate(tradable)[: self.order_cap]
        return []


def run():
    bot = None
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            bot = Tide(message)
        elif kind == "batch" and bot is not None:
            bot.absorb(message)
            reply = {
                "type": "reply",
                "seq": message["seq"],
                "orders": bot.decide(message),
            }
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    run()
