"""BTC Ledger bot: sequential dip-buying with a recovery exit.

Reads one BTC-quoted 15-minute candle per line (agent-fun/btc-ledger/v1) and
answers one decision per line. The bot mirrors the ledger arithmetic in exact
integers (pBTC balances, quantities in 10^-12 units, 0.3% fee) so its view of
holdings, pending fills and equity matches the replay. Indicators are causal:
every decision uses only candles already received.

Strategy:
- Hold at most one position, sized at 100% of holdings. Enter an asset when
  its close sits at least 2% below the highest close of the last 64 steps
  and the close has bounced back above a 5-step EMA (a dip that stopped
  falling). The 64-step high at entry is remembered as the recovery target.
- Exit the whole position when the close recovers to that target while
  slipping back below the 32-step EMA (the recovery is done), when the
  close falls 5% below the position's peak close, or when total equity
  falls 6% below its peak. After a recovery exit the asset is done for the
  window; after a stop exit it cools down for 8 steps.
- A leftover position worth under 1% of holdings (rounding dust from a
  100% sell) counts as flat. No new buys in the last 6 steps.
"""

import json
import sys

P = 10 ** 12
STEP_MS = 15 * 60_000
TOTAL_STEPS = 288
SIZE = 100
DIP_N = 64
DIP_KEEP = 980  # enter at or below 98.0% of the 64-step high
BOUNCE = 5
FAST = 10
SLOW = 32
STOP_KEEP = 950  # exit below 95.0% of the position peak close
GUARD_KEEP = 94  # exit/pause below 94% of peak equity
COOLDOWN = 8
WARMUP = 32
END_NO_BUY = 6
HOLD = {"action": "hold"}


def after_fee(x):
    return x * 9970 // 10000


class Asset:
    __slots__ = ("eb", "ef", "es", "hist", "peak_c", "cool_until", "ref_max", "done", "pend", "pend_t", "pend_ref")

    def __init__(self):
        self.eb = None
        self.ef = None
        self.es = None
        self.hist = []
        self.peak_c = 0
        self.cool_until = -1
        self.ref_max = 0
        self.done = False
        self.pend = None
        self.pend_t = None
        self.pend_ref = 0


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
                        st.ref_max = st.pend_ref
                else:
                    gross = amount * o // P
                    self.btc += after_fee(gross)
                    self.qty[asset] -= amount
            st.pend = None
            st.pend_t = None
            st.pend_ref = 0
        self.latest[asset] = cl
        st.hist.append(cl)
        cf = cl / P
        kb = 2 / (BOUNCE + 1)
        kf = 2 / (FAST + 1)
        ks = 2 / (SLOW + 1)
        st.eb = cf if st.eb is None else st.eb + kb * (cf - st.eb)
        st.ef = cf if st.ef is None else st.ef + kf * (cf - st.ef)
        st.es = cf if st.es is None else st.es + ks * (cf - st.es)
        e = self.equity()
        if e > self.peak:
            self.peak = e
        # Rounding dust from a 100% sell (under 1% of holdings) counts as flat.
        held = self.qty[asset] > 0 and self.qty[asset] * cl // P * 100 >= e
        if held:
            if cl > st.peak_c:
                st.peak_c = cl
            stop_hit = cl * 1000 < st.peak_c * STOP_KEEP
            guard_hit = e * 100 < self.peak * GUARD_KEEP
            rec_hit = st.ref_max > 0 and cl >= st.ref_max and cf < st.es
            if stop_hit or guard_hit or rec_hit:
                want = e
                q = want * P // cl
                if q > 0:
                    st.pend = ("sell", min(q, self.qty[asset]))
                    st.pend_t = t
                    st.cool_until = k + COOLDOWN
                    if rec_hit:
                        st.done = True
                    st.ref_max = 0
                    return {"action": "sell", "pct": 100}
            return HOLD
        if st.done or len(st.hist) < WARMUP or k < self.pause_until or k < st.cool_until or k >= TOTAL_STEPS - END_NO_BUY:
            return HOLD
        if e * 100 < self.peak * GUARD_KEEP:
            self.pause_until = k + COOLDOWN
            return HOLD
        if len(st.hist) >= DIP_N:
            mx = max(st.hist[-DIP_N:])
            if cl * 1000 <= mx * DIP_KEEP and cf > st.eb:
                exposure = sum(q * self.latest[a] // P for a, q in self.qty.items() if q > 0)
                spend = e * SIZE // 100
                waiting = sum(
                    s.pend[1] for s in self.assets.values() if s.pend is not None and s.pend[0] == "buy"
                )
                if exposure * 100 < 100 * e and 0 < spend <= self.btc - waiting:
                    st.pend = ("buy", spend)
                    st.pend_t = t
                    st.pend_ref = mx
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
