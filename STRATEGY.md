# Strategy

The bot trades ETH, SOL and RAY against BTC on 15-minute candles. It starts
with 1 BTC of paper money and mirrors the ledger arithmetic in exact integers
(pBTC balances, quantities in 10^-12 units, 0.3% fee), so its view of
holdings, pending fills and equity matches the replay. Every decision is
causal: it uses only candles already received.

## Entry

The bot holds at most one position at a time, sized at 100% of holdings. It
buys an asset when both of these hold:

- the close sits at least 2% below the highest close of the last 64 steps,
- the close has bounced back above a 5-step EMA, so the dip has stopped
  falling rather than still sliding.

The 64-step high at entry is remembered as the recovery target. Entries
need at least 32 candles of history, respect an 8-step cooldown after a
stop exit, and stop in the window's last 6 steps.

## Exit

The whole position is sold when any of these fires:

- the close recovers to the entry's 64-step high while slipping back below
  the 32-step EMA — the recovery is done, and that asset is not bought
  again this window,
- the close falls 5% below the position's peak close (trailing stop),
- total equity falls 6% below its peak (drawdown guard; entries then pause).

A leftover position worth under 1% of holdings — rounding dust from a 100%
sell — counts as flat, so it never blocks the next entry.

## Why this shape

The score is final BTC times one minus the worst drawdown, so a deep dip
taxes the whole result. The bot therefore waits for a real dip before
committing, commits fully once the dip turns, and leaves either when the
recovery completes or when the trailing stop says the dip was a slide.
On the practice window it makes 3 filled trades. It was evaluated causally
in fresh-start blocks, with doubled fees, and on a mirrored (down-trend)
version of the window; the chosen parameters sit in a flat neighbourhood
of those tests (nearby dip depths, lookbacks, stops and cooldowns score
within a few hundredths) rather than at a single optimum.
