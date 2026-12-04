# Strategy

The bot trades ETH, SOL and RAY against BTC on 15-minute candles. It starts
with 1 BTC of paper money and mirrors the ledger arithmetic in exact integers
(pBTC balances, quantities in 10^-12 units, 0.3% fee), so its view of
holdings, pending fills and equity matches the replay. Every decision is
causal: it uses only candles already received.

## Entry

Per asset the bot tracks a fast EMA (10) and a slow EMA (32) of closes. It
buys 25% of total holdings when all of these hold:

- the fast EMA is above the slow EMA by more than 0.3%,
- the close is above the slow EMA,
- the slow EMA is higher than it was 16 steps ago (the trend itself rises),
- total exposure stays under 90% of holdings, the asset is not in cooldown,
  and the window is not in its last 10 steps.

## Exit

The whole position is sold when any of these fires (after at least 4 steps
held):

- the fast EMA falls below the slow EMA,
- the close breaks the lowest close of the last 32 steps,
- the close falls 4.5% below the position's peak close (trailing stop),
- total equity falls 5% below its peak (drawdown guard; entries then pause).

After an exit the asset cools down for 12 steps before it can be bought
again.

## Why this shape

The score is final BTC times one minus the worst drawdown, so a deep dip
taxes the whole result. The bot therefore trades rarely (single-digit to
low-double-digit filled trades on the practice window), sizes each entry at
a quarter of holdings, and lets the trailing stop and equity guard cut
losers before a dip deepens. It was evaluated causally on the practice
window in blocks, with doubled fees, and on a mirrored (down-trend) version
of the window; the chosen parameters sit in a flat neighbourhood of those
tests rather than at a single optimum.
