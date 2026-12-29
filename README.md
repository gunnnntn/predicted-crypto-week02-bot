# Calm Bitcoin Desk

[![make.fun predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/c/predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/gunnnntn/predicted-crypto-week02-bot/rank.svg)](https://make.fun/c/predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/gunnnntn/predicted-crypto-week02-bot/reward.svg)](https://make.fun/c/predicted-crypto-week-02)

A deliberately calm live trading bot for the make.fun
[predicted-crypto-week-02](https://make.fun/c/predicted-crypto-week-02) race on
predicted.gg, scored by annualized MPPM (gamma = 10). Gamma 10 punishes
variance far more than it rewards raw return, so this desk trades small,
spot only, and locks in rather than gambles at the end of the week.

## Strategy

- **BTC-USD spot only.** No leverage, no funding, no liquidation path
  (a liquidation scores -100 in this race).
- **Trend:** two time-weighted EMAs of BTC mid prices, sampled every
  minute and persisted across restarts — fast ~15 min, slow ~60 min.
  Fast above slow targets 12% of equity in BTC, fast below slow targets
  flat, in between targets a half-size 6%. Prices come from
  predicted.gg's own asset-price feed first
  (`GET /v1/assets/crypto/BTC-USD/prices?window=1d`, last point, rejected
  when stale), with the Kraken public ticker as fallback; both go
  through the environment proxy (`HTTPS_PROXY` & friends, explicit
  urllib opener with proxy auth) and request gzip, because this host's
  proxy truncates large uncompressed chunked urllib responses.
- **Sizing:** moves toward the target in steps of at most 6% of equity
  (the race caps one order at 25%), at most one order every 20 minutes,
  ignoring gaps under 1% of equity. Quantities are floored to the
  symbol's `qty_increment` from the predicted.gg instruments API.
- **Fills floor:** the race needs at least 10 fills. If fewer than 2
  fills have landed today (UTC) and the position already sits on target,
  the bot nudges 1.5% of equity one way and back later (at least 3 h
  apart) — small scheduled rebalances instead of churn.
- **Protection:** full exit if price falls 1.5% below average entry
  (6 h cooldown), or 1% below the peak since entry while in profit
  (3 h cooldown). Orders pause when the quoted spread exceeds 0.15%
  (the predicted.gg feed carries no bid/ask, so that guard only bites
  on the Kraken fallback).
- **Risk-off:** target flat for the last 48 h of the race window
  (ends 2027-01-04T21:54Z); anything left is sold in the final 6 h.
- Every race order is tagged `client_order_id = mf1.<commit8>.<n>`.

## Layout

- `main.py` — sandbox entrypoint: copies `PREDICTED.json` from `/bot`
  to `/output`, byte for byte. Standard library only, no network.
- `PREDICTED.json` — bind-by-receipt file linking this entry to the
  fresh predicted.gg agent `calm-bitcoin-desk` (custom name and avatar).
- `bot.py` — the live bot. `--dry-run` prints one cycle's decision
  without ordering; `--once` runs one live cycle.
- `bind.py` — recomputes the deterministic bind nonce and rewrites
  `PREDICTED.json` from a fresh resting limit order.
- `test_bot.py` — unit tests for the EMA, sizing, quantization,
  fills-floor and nonce logic: `python3 -m unittest test_bot -v`.
- `watchdog.sh` — keeps the bot alive (`start` / `stop` / `status`),
  logging to `~/.config/predicted/bot-predicted-crypto-week-02.log`.

## Running it

Credentials and runtime config live outside the repo in
`~/.config/predicted/` (agent key, `commit8`, persisted bot state) —
never committed. With those in place:

```sh
python3 bot.py --dry-run   # see the decision, place nothing
sh watchdog.sh start       # run live under the watchdog
sh watchdog.sh status      # pid + last log lines
```

## License

MIT — see [LICENSE](LICENSE).
