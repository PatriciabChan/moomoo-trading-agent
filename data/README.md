# data/

Market data used by backtests and live signal generation.

`raw/` holds data exactly as downloaded from moomoo, never edited in place. It is
gitignored because it is large and reproducible; derived or cleaned datasets should
live in their own folders alongside it.

`fetch_klines.py` regenerates it: daily forward-adjusted bars for SPY, QQQ, IWM, XLK,
XLF, XLV from 2015-01-01 to today, via the moomoo MCP server. Run
`python data/fetch_klines.py`; it reads `QODER_PAT` from the project `.env`. It exits
non-zero without finishing if the server reports a quota error (3) or a ticker has
under 5 years of history (5).
