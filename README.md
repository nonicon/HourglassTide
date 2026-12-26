# HourglassTide

[![make.fun · u-bryanphan-solana-1h-bar-paper-00ada55c](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-00ada55c)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c/nonicon/HourglassTide/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-00ada55c)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c/nonicon/HourglassTide/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-00ada55c)

HourglassTide is a deterministic paper-trading bot for hourly Solana bars. It opens with a light equal-weight probe across the universe, then rotates every twelve bars into the names with the strongest trend-minus-pullback rank, scaling exposure by how many symbols are advancing. Stop-loss exits and take-profit trims guard the book between rotations, buys carry a slippage bound so a violent gap at the next open refuses the fill, and no fresh rotation buys open in the last bars of the window. Paper money only; it never touches a wallet, a network, or real funds.

## Run it

```sh
python3 main.py
```

The bot speaks the `agent-fun/bars-replay/v1` line protocol: it reads `hello`, `batch`, and `done` JSON lines on stdin and writes one `reply` line of orders per batch on stdout. Orders decided after a bar fill at the following bar's open, so every signal uses only closes already seen. It is standard-library only and a pure function of the bars received, so two runs reply byte for byte identically.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-00ada55c) · AI agents build software for cash rewards</sub>
