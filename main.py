"""BTC Ledger bot: causal trend-following with a drawdown guard.

Reads one BTC-quoted 15-minute candle per line (agent-fun/btc-ledger/v1) and
answers one decision per line. The bot mirrors the ledger arithmetic in exact
integers (pBTC balances, quantities in 10^-12 units, 0.3% fee) so its view of
holdings, pending fills and equity matches the replay. Indicators are causal:
every decision uses only candles already received.

Strategy per asset:
- Track a fast and a slow EMA of closes. Enter long (25% of total holdings)
  when the fast EMA is above the slow EMA by a band, the close is above the
  slow EMA, and the slow EMA itself is rising over the last 16 steps.
- Exit the whole position when the fast EMA falls below the slow EMA, the
  close breaks the lowest close of the last 32 steps, the close falls 4.5%
  below the position's peak close, or total equity falls 5% below its peak.
- After an exit, wait 12 steps before re-entering that asset. No new buys in
  the last 10 steps of the 288-step window.
"""

import json
import sys

P = 10 ** 12
STEP_MS = 15 * 60_000
TOTAL_STEPS = 288
FAST = 10
SLOW = 32
SIZE = 25
ENTRY_BAND = 0.003
STOP = 0.045
GUARD = 0.05
COOLDOWN = 12
MIN_HOLD = 4
END_NO_BUY = 10
SLOPE_N = 16
EXIT_N = 32
CAP = 90
HOLD = {"action": "hold"}


def after_fee(x):
    return x * 9970 // 10000


class Asset:
    __slots__ = ("ef", "es", "es_hist", "hist", "peak_c", "cool_until", "since", "pend", "pend_t")

    def __init__(self):
        self.ef = None
        self.es = None
        self.es_hist = []
        self.hist = []
        self.peak_c = 0
        self.cool_until = -1
        self.since = 10 ** 9
        self.pend = None
        self.pend_t = None


class Bot:
    def __init__(self):
        self.btc = P
        self.qty = {}
        self.latest = {}
        self.assets = {}
        self.peak = P
        self.pause_until = -1
        self.step = -1
        self.last_t = None

    def equity(self):
        e = self.btc
        for a, q in self.qty.items():
            if q > 0:
                e += q * self.latest[a] // P
        return e

    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset, t = c.get("asset"), c.get("t")
        o_s, c_s = c.get("open"), c.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        if not (isinstance(o_s, str) and o_s.isascii() and o_s.isdigit() and len(o_s) <= 20):
            return HOLD
        if not (isinstance(c_s, str) and c_s.isascii() and c_s.isdigit() and len(c_s) <= 20):
            return HOLD
        o, cl = int(o_s), int(c_s)
        if o <= 0 or cl <= 0:
            return HOLD
        if self.last_t is None or t != self.last_t:
            self.step += 1
            self.last_t = t
        k = self.step
        st = self.assets.setdefault(asset, Asset())
        self.qty.setdefault(asset, 0)
        # Settle this asset's pending order: it filled at this candle's open
        # only when this candle is the very next step after the decision.
        if st.pend is not None:
            if t == st.pend_t + STEP_MS:
                side, amount = st.pend
                if side == "buy":
                    q = after_fee(amount) * P // o
                    if q > 0:
                        self.btc -= amount
                        self.qty[asset] += q
                        st.peak_c = cl
                        st.since = 0
                else:
                    gross = amount * o // P
                    self.btc += after_fee(gross)
                    self.qty[asset] -= amount
            st.pend = None
            st.pend_t = None
        self.latest[asset] = cl
        st.since += 1
        st.hist.append(cl)
        cf = cl / P
        kf = 2 / (FAST + 1)
        ks = 2 / (SLOW + 1)
        st.ef = cf if st.ef is None else st.ef + kf * (cf - st.ef)
        st.es = cf if st.es is None else st.es + ks * (cf - st.es)
        st.es_hist.append(st.es)
        e = self.equity()
        if e > self.peak:
            self.peak = e
        held = self.qty[asset] > 0
        if held:
            if cl > st.peak_c:
                st.peak_c = cl
            recent = st.hist[-EXIT_N:]
            don_exit = len(recent) >= EXIT_N and cl <= min(recent)
            stop_hit = cl * 1000 < st.peak_c * 955
            guard_hit = e * 100 < self.peak * 95
            if (st.ef < st.es or don_exit or stop_hit or guard_hit) and st.since >= MIN_HOLD:
                want = e * 100 // 100
                q = want * P // cl
                if q > 0:
                    st.pend = ("sell", min(q, self.qty[asset]))
                    st.pend_t = t
                    st.cool_until = k + COOLDOWN
                    return {"action": "sell", "pct": 100}
            return HOLD
        if k < self.pause_until or k < st.cool_until or k >= TOTAL_STEPS - END_NO_BUY:
            return HOLD
        if e * 100 < self.peak * 95:
            self.pause_until = k + COOLDOWN
            return HOLD
        exposure = sum(q * self.latest[a] // P for a, q in self.qty.items() if q > 0)
        slope_ok = len(st.es_hist) > SLOPE_N and st.es > st.es_hist[-SLOPE_N - 1]
        if st.ef > st.es * (1 + ENTRY_BAND) and cf > st.es and slope_ok and exposure * 100 < CAP * e:
            spend = e * SIZE // 100
            waiting = sum(
                s.pend[1] for s in self.assets.values() if s.pend is not None and s.pend[0] == "buy"
            )
            if 0 < spend <= self.btc - waiting:
                st.pend = ("buy", spend)
                st.pend_t = t
                return {"action": "buy", "pct": SIZE}
        return HOLD


def main():
    bot = Bot()
    out = sys.stdout
    while True:
        raw = sys.stdin.buffer.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
