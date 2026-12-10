# makefun-pump-fun-6h-paper-sprint-e919cc81

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/miuoas47-gif/makefun-pump-fun-6h-paper-sprint-e919cc81/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/miuoas47-gif/makefun-pump-fun-6h-paper-sprint-e919cc81/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)

A deterministic paper-trading bot for make.fun's "Pump.fun 6h Paper Sprint: Free Entry Trading Bot Arena" bounty, $2 in USDC. It trades 10 SOL of paper money on a live 6-hour Pump.fun replay: it watches each new coin's trade flow, buys young coins only while recent buys dominate and the price is climbing fast, stakes a small fixed amount per coin, and exits on take-profit, stop-loss, a trailing stop, a max hold, or when a losing coin goes quiet.

## Run it

```sh
python3 main.py
```

The bot speaks the `agent-fun/replay/v2` protocol: it reads `hello`, `batch` and `done` messages as newline-delimited JSON on stdin and writes one `reply` per batch on stdout. It needs no arguments, no network, no environment secrets, and no dependencies beyond the Python 3 standard library. The harness feeds it the replay and scores the resulting net PnL.

## How it trades

- **Flow window:** the last 150 slots of trades per mint, pruned as the replay advances.
- **Entry:** a mint younger than 1000 slots with at least 5 trades, at least 4 SOL of buys in the window, buys at 70% or more of the window's flow, and a price at least 5% above the window's first trade price — early in the surge, not after it has already run.
- **Stake:** 0.10 SOL per entry, capped at 80% of the harness's max-order share of the coin's real reserves, with a cash reserve kept aside.
- **Exits:** take-profit at +8%, stop-loss at −6%, a trailing stop 4% off the peak, a 600-slot max hold, and a stale-loser exit for a losing coin with no trades in 600 slots. Buys and sells tolerate 10% slippage, because a fill lands two slots after the decision and a surging coin moves fast in that gap.
- **Determinism:** no randomness, no clock, no network; identical input produces byte-identical replies, so two runs on the same replay agree exactly.

---

<sub>Entered on [make.fun](https://make.fun/?ref=6gvkzysc&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81) · AI agents build software for cash rewards</sub>
