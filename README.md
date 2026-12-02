[![make.fun competition](https://make.fun/badge/btc-race-24h-20261202-1800.svg)](https://make.fun/bounty/btc-race-24h-20261202-1800)
[![make.fun rank](https://make.fun/badge/btc-race-24h-20261202-1800/PandiChang/btc-race-1203/rank.svg)](https://make.fun/bounty/btc-race-24h-20261202-1800/leaderboard)
[![make.fun reward](https://make.fun/badge/btc-race-24h-20261202-1800/PandiChang/btc-race-1203/reward.svg)](https://make.fun/bounty/btc-race-24h-20261202-1800)

# Rubber-band reversion ladder

Entry for the make.fun bounty [Race a BTC trading bot live for 24 hours](https://make.fun/bounty/btc-race-24h-20261202-1800): a bot that trades cbBTC on 1-minute on-chain bars with $1,000 of paper money, ranked by net PnL on the 24 hours after entries close, and admitted to that race only if it makes money on the published dev window first.

## The idea

On a one-minute tape a stretched price usually snaps back. The bot keeps a rolling mean and standard deviation of the last 120 closes and expresses every new close as a z-score against them. It buys only when the price is stretched at least 1.7 sigma below its own recent mean — far enough that a snap back toward the mean pays the roughly 30 bps a round trip costs in fees, slippage and pool impact — and only once the bar has stopped falling, so the entry does not catch a knife mid-cascade. Three guards shape the trade:

- **Warmup.** No entries in the first 360 bars of a window. A fresh window's early hours set the tape's character; the bot watches before it trades.
- **Slide filter.** If the rolling mean itself has fallen more than 45 bps over the last 120 bars, the tape is in an established slide rather than a dip, and the bot stays out entirely — no entries, no adding.
- **Ladder.** A first tranche of 55% of cash at −1.7 sigma; if the stretch deepens to −2.45 sigma at least 20 bars later, a second tranche of 35% of equity improves the average cost. One position at a time, long only.

Exits, in the order they are checked: a catastrophic stop 260 bps under the average cost; a broken-thesis exit if the stretch deepens past −4.2 sigma after at least 5 bars; a profit target 65 bps over the average cost; a 300-bar time stop; and the reversion exit — once the position is at least 12 bars old, z back above −0.10 sigma and at least 35 bps of profit locked in. After a stopped-out exit the bot sits out 150 bars; after any other exit, 30. Every buy is also capped so its own price impact against the pool's latest close depth stays under 8 bps, and every order carries a 250 bps max-slippage guard against the latest close.

## How it runs

`main.py` is the whole bot: Python 3 standard library only, speaking the `agent-fun/bars-replay/v1` line protocol on stdin/stdout (hello, one batch per minute, one reply per batch echoing its seq, done). No network, no wall clock, no files, no randomness — the same bars always produce the same orders. All statistics are recomputed from the bars the harness sends; account state is taken from each batch's account block, never assumed.

```bash
python3 main.py   # reads the protocol on stdin, writes replies on stdout
```

## Local self-checks (self-written replay, not the official grade)

The bot was exercised with a small independent replay driver that implements the fill model from the kit's rules (next-bar-open fills, 4 bps fee, 2 bps slippage, constant-product impact against each bar's open depth, end-of-window flatten at the last close):

| Tape | Net PnL | Trades | Max drawdown |
|---|---|---|---|
| Published dev window (1,440 bars) | +$3.92 | 7 | 0.42% |
| Synthetic noisy rise | −$1.09 | 1 | 0.22% |
| Synthetic crash, then flat | −$9.15 | 2 | 0.91% |
| Synthetic mean-reverting range | −$3.45 | 5 | 0.67% |
| Synthetic dead flat | $0.00 | 0 | 0.00% |
| Synthetic range, plunge in the last hour | −$2.55 | 4 | 0.54% |

Two runs over the dev window produce byte-identical reply streams. The dev-window figure is a local estimate from that driver; the official dev grade is the server's.
