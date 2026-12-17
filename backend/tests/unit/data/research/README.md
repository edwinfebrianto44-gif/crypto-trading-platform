# Recorded data.binance.vision files

Used by `tests/unit/test_research_vision.py` and `tests/unit/test_research_es_repro.py`. Recorded once from this
PC with `app.research.binance_vision.VisionCache` (normal TLS checks), unchanged, each with its published
`.CHECKSUM`: the 1d files on 2026-12-14 12:21 UTC, the 15m file on 2026-12-14 12:31 UTC (byte copy from the
verified cache of the Phase 2 reproduction run):

| File | Source | SHA-256 | Rows | Open time unit |
|---|---|---|---:|---|
| `BTCUSDT-1d-2026-11.zip` | https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2026-11.zip | `df3ba0e39dbec673a17de89459a745efec95e03265146ed73013cce6bfeecc94` | 30 | microseconds |
| `BTCUSDT-1d-2024-12.zip` | https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2024-12.zip | `82ec90210f492694b9d01722f97f579108ee787968b8485b53d736ea735700da` | 31 | milliseconds |
| `BTCUSDT-15m-2026-11.zip` | https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/15m/BTCUSDT-15m-2026-11.zip | `627eae59704122637b3432f382a61f07aa1179a5fe84a10c8934911193523907` (same as the Phase 2 evidence) | 2880 | microseconds |

`es_repro_reference.json`: output of the original Phase 2 harness
(`docs/upgrade/evidence/phase2/runs/backtest/scripts/es_core.py`, numpy 2.5.5) on `BTCUSDT-15m-2026-11.zip`, written
by `make_es_repro_reference.py` on 2026-12-17 (not run by the test suite).

Binance Vision Dataset Terms v1.0, CC BY-NC-SA 4.0 (source: Binance, data.binance.vision).
