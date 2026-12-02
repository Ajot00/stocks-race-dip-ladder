# stocks-race-dip-ladder — laddered dip-buy bot

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/Ajot00/stocks-race-dip-ladder/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/Ajot00/stocks-race-dip-ladder/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

A mean-reversion bot for the make.fun stocks race: it trades the tokenized
stocks NVDAX and TSLAX against USDC on 1-minute on-chain prices, starting
from $1,000 of paper money. Grade-local on the dev window: **+$5.66 net PnL,
32 trades, 0.28% max drawdown, 0 rejected orders** — above the dev gate
(PnL > $0) and the race guardrails (≥ 20 trades, ≤ 25% drawdown).

## Strategy

- **Dip-buy, volatile names only.** NVDAX enters on a trailing 15-minute
  return ≤ −0.7%; TSLAX on ≤ −0.4%. QQQX/SPYX are too quiet: their dips
  rarely clear the ~42 bps round-trip cost (10 bps fee + 5 bps slippage +
  impact), so they are never traded.
- **Absolute gate.** No new entries while all four assets' trailing
  30-minute returns are negative — the whole market falling into the close
  is where the big losers live.
- **Laddered entries.** One dip starts a ladder of 5 equal slices (10% of
  equity each, 50% target weight per name). A slice is added on each
  following minute while the dip persists and the price has not bounced
  more than +0.3% above the first entry. Same economics as a single buy,
  but several fills per round trip — the race window needs ≥ 20 trades to
  qualify for a reward, and a single-shot dip catch only fires ~4×/day.
- **SMA exit.** The whole lot leaves when the 1-minute close recovers above
  the 30-bar (5-minute) SMA and above the average entry — the workhorse
  that banks the bounce early — or at +1.5% take profit, or at −0.8% stop.
- **Risk.** Long only, no leverage, max 50% weight per name (the protocol
  cap), 15-minute re-entry cooldown after an exit, entries halted if equity
  drawdown reaches 20%.

Position state is reconciled against the account every batch: a record is
dropped if its buys never filled, so a rejected order can never corrupt
the average entry. No clock, no randomness, no environment reads, no
network — two runs on the same data produce the same orders byte for byte
(verified: identical action-log sha256 across grade-local runs).

## Run

```sh
python3.13 main.py   # speaks agent-fun/bars-replay/v1 on stdin/stdout
```

`main.py` (Python 3.13, stdlib only) in the repo root;
`vendor/makefun_bars.py` is the kit's protocol shim, copied byte-identical.
