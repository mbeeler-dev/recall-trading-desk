# Recall

A 12-expert paper-trading desk with a pattern memory, for nine major coins: BTC, ETH, XRP, LTC, BCH, DOGE, ADA, LINK and XLM. Pretend money only: there are no keys and no code that can place a real order. This is a research tool, not financial advice.

## Run it on a Mac

Double-click **Start Recall.command**. It opens `live.html` in Safari and checks every 15 minutes. Keep the Terminal window open. The first time, it also runs an exam that takes about 10 minutes.

It decides once a day, after midnight UTC (7 PM New York in winter, 8 PM in summer). Other checks only update prices and stops.

## Two accounts race, $200 each

- **Core:** the trend, momentum, breakout, volume, whale and dip experts vote. The risk experts can veto.
- **Memory:** the same desk, but the pattern memory must agree before a buy, and can order a sale.

The page also shows what just holding the nine coins would have made.

## The page

Click a coin (or use the left and right arrow keys) to change every panel. Drag the memory cloud to turn it. Each line is one coin's real path through chart patterns since 2013, smoothed for the picture. The dots are today's 40 closest matches: green rose over the next ten days, red fell. Live prices come straight from Coinbase's public feed and are for display: the bot trades only on its own checks.

## The 12 experts

| Expert | Job |
|---|---|
| Pattern memory | Finds the 40 most similar past days out of about 200,000 and asks what happened next |
| Trend | Price against its 50- and 200-day averages |
| Momentum | 30- and 90-day moves |
| Breakout | New 20-day highs and 10-day lows |
| Volume flow | Is unusual trading behind the move? |
| Smart money | Coins moving onto or off exchanges (BTC and ETH only) |
| Dip timing | Sharp dips inside an uptrend |
| News filter | Blocks a buy on hacks, halts and insolvencies |
| Crowd mood | Blocks buys when the Fear & Greed index is 90 or higher |
| Size calc | Sizes each trade so the planned loss at the stop is 1% of the account |
| Exit manager | A trailing stop that only rises, or the desk turning bearish |
| Risk gate | Limits total risk, halves bets after an 8% fall, stops buying for 30 days after 15% |

There is no X or Telegram expert: neither has a free, testable history.

## What testing showed

Daily prices, 0.7% cost on every buy and sell, trades one day late:

| Period | Core | Memory | Just holding |
|---|---|---|---|
| 2018 to 2019 | +5% (worst drop 12%) | +12% (10%) | -57% (89%) |
| 2020 to 2021 | +229% (26%) | +114% (14%) | +1,960% (69%) |
| 2022 to 2023 | -5% (21%) | +0% (12%) | -40% (69%) |
| 2024 to May 2026 | +52% (23%) | +29% (21%) | +12% (61%) |

- **These numbers flatter it.** Today's major coins are the survivors. Picking the nine biggest coins at each point in time instead gave Core +11% for 2024 to May 2026, and -3% for 2022 to 2023.
- About one trade in three wins. The winners are larger than the losers.
- The memory is a weak signal. Its most confident calls were right 53 to 56% of the time. Trading on the memory alone broke even from 2022 to 2026.
- Core and Memory were chosen after seeing all of these periods, so the fair tests are the exam (prices after May 23, 2026) and the live race.

## Files

- `memory.bin`: the past days (from the Coin Metrics community archive)
- `learned.json`: new days it has added since, each once its next 20 days are known
- `accounts.json`: both pretend accounts. Delete it to start over
- `exam.json`: the exam result. Delete it to run the exam again
- `python3 recall.py why BTC` lists the closest past days. `python3 test_recall.py` runs the checks
