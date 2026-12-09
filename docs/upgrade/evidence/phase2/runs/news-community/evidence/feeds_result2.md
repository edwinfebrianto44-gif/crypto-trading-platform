# Feed smoke test batch 2 2026-12-09T04:14:41+00:00

| group | name | ok | status | latency ms | entries | newest age (min) | items/h | tz | summary len | robots | error |
|---|---|---|---|---:|---:|---:|---:|---|---:|---|---|
| macro-en | CNBC US top news | True | 200 | 171 | 30 | 1.9 | 2.05 | True | 149 | allowed |  |
| macro-en | CNBC US economy | True | 200 | 91 | 30 | 58.6 | 0.09 | True | 109 | allowed |  |
| macro-en | Bloomberg markets | True | 200 | 1035 | 20 | 31.4 | 0.66 | True | 234 | robots HTTP 404 |  |
| macro-en | WSJ markets | True | 200 | 184 | 61 | 107.6 | 0.15 | True | 77 | robots HTTP 403 |  |
| macro-en | MarketWatch top | True | 200 | 254 | 10 | 6.6 | 1.7 | True | 109 | robots HTTP 403 |  |
| macro-en | Yahoo Finance | False | 404 | 45 |  |  |  |  |  | allowed | HTTP 404 |
| macro-en | Investing.com news | True | 200 | 85 | 10 | 13.6 | 20.08 | False | 0 | robots HTTP 403 |  |
| macro-en | FT home | True | 200 | 823 | 9 | 134.2 | 0.68 | True | 79 | allowed |  |
| macro-en | BBC business | True | 200 | 51 | 51 | 1.4 | 0.01 | True | 111 | allowed |  |
| macro-en | Al Jazeera all | True | 200 | 54 | 25 | 73.6 | 3.87 | True | 124 | allowed |  |
| crypto-en | BeInCrypto | False |  | 111 |  |  |  |  |  | robots error ConnectError | ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get lo |
| crypto-en | Bitcoin.com News | False |  | 117 |  |  |  |  |  | robots error ConnectError | ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get lo |
| crypto-en | NewsBTC | True | 200 | 96 | 10 | 34.7 | 0.31 | True | 203 | allowed |  |
| crypto-en | Bitcoinist | False |  | 294 |  |  |  |  |  | robots error ConnectError | ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get lo |
| crypto-en | U.Today | False |  | 115 |  |  |  |  |  | robots error ConnectError | ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get lo |
| crypto-en | CryptoBriefing | True | 200 | 306 | 30 | 12.4 | 5.29 | True | 432 | robots HTTP 403 |  |
| crypto-en | Ethereum Foundation blog | False |  | 114 |  |  |  |  |  | robots error ConnectError | ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get lo |
| crypto-en | CoinDesk feedburner | True | 200 | 306 | 25 | 117.6 | 0.93 | True | 0 | allowed |  |
| crypto-id | BeInCrypto Indonesia | False |  | 113 |  |  |  |  |  | robots error ConnectError | ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get lo |
| crypto-id | Blockchainmedia.id | False |  | 109 |  |  |  |  |  | robots error ConnectError | ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get lo |
| crypto-id | Coinvestasi | False | 403 | 151 |  |  |  |  |  | allowed | HTTP 403 |
| crypto-id | Cointelegraph Indonesia | False |  | 110 |  |  |  |  |  | robots error ConnectError | ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get lo |
| official-us | US Treasury press | True | 200 | 193 | 41 | 1941734.7 | 0.02 | False | 78 | allowed |  |
| official-intl | BIS press | True | 200 | 1295 | 5 | 1694.7 | 0.01 | True | 447 | allowed |  |
