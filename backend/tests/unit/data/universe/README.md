# Universe discovery fixtures (tests/unit/test_universe_*.py)

| File | Source | Recorded |
|---|---|---|
| `binance_exchange_info.json` | `GET https://data-api.binance.vision/api/v3/exchangeInfo` | 2026-12-15 01:09 UTC |
| `binance_ticker_24hr.json` | `GET https://data-api.binance.vision/api/v3/ticker/24hr` | 2026-12-15 01:09 UTC |
| `binance_book_ticker.json` | `GET https://data-api.binance.vision/api/v3/ticker/bookTicker` | 2026-12-15 01:09 UTC |
| `binance_first_klines.json` | `GET https://data-api.binance.vision/api/v3/klines?symbol=<S>&interval=1d&startTime=0&limit=1`, one body per symbol | 2026-12-15 01:20 UTC |
| `indodax_ticker_all.json` | hand-made, shape of `GET https://indodax.com/api/ticker_all` | written 2026-12-15 |

The Binance files are trimmed copies of one recording made with `make_fixtures.py` (see its docstring): 70
`exchangeInfo` symbols (the 3,770 of the full answer were cut to the groups in `SYMBOLS`; `filters` and the
`TRD_GRP_*` permission names are dropped), the `ticker/24hr` and `bookTicker` rows of the same symbols plus
`NBTUSDT` (a ticker row without an `exchangeInfo` entry in the full answer), and the first daily kline of each
of those symbols that was TRADING with at least US$5 million 24 h quote volume. Values are exactly as received.
The full answer had 3,770 symbols, 797 USDT pairs, 540 of them TRADING (all with spot trading allowed).

`indodax.com` is blocked on the dev PC, so `indodax_ticker_all.json` follows the documented response
(`{"tickers": {"btc_idr": {"high", "low", "vol_<base>", "vol_idr", "last", "buy", "sell", "server_time"}}}`,
[btcid/indodax-official-api-docs](https://github.com/btcid/indodax-official-api-docs/blob/master/Public-RestAPI.md)
"Ticker All", also the sample in `docs/upgrade/evidence/phase2/runs/market-data/ccxt_indodax_offline.py`).
Prices are invented near the Binance prices times 18,420 IDR per USDT. Edge cases: `ten_idr` has never traded
(`last` 0), `eth_btc` and `btc_usdt` are not IDR pairs, `1inch_idr` starts with a digit, `pepe_idr` has a price
below 1 IDR. Replace it with a laptop recording when `ticker_all` is available there.
