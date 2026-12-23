# NSE Daily Planner & Live F&O Trading Suite

A 10-view Streamlit dashboard and Python automation suite for NSE F&O analysis, intraday setup planning, BTST/STBT scanning, free live market-hours monitoring, Fyers API v3 automatic fallback, Telegram alerts, and historical backtesting.

## Features
- **Auto-Hide Grouped Navigation Menu** (`☰ Menu`, breadcrumb, `↩ Back`)
- **Market Overview:** Participant Wise OI & Volume, NIFTY & F&O Stocks OI Spurts (enriched with NSE Bhavdata exact prices, PDH/PDL, Delivery %)
- **Trading Setups:** Top 5–10 Buy/Sell Guide, Intraday Buying Setup (risk-based `Qty`, `Trigger PDH+`, `SL`, `T1`, `T2`, `Prob %`), BTST / STBT (3:15 PM), Swing Screener (`MTO`)
- **Live Market Monitor (`09:00–15:40 IST`):** Free NSE public JSON polling (`allIndices`, `option-chain-v3`, `pre-open`) with **automatic Fyers API v3 fallback**
- **Backtest & RSI Check:** Official NSE `sec_bhavdata_full` + F&O `BhavCopy` (`STF` Futures OI) cache & zero-lookahead tests
- **Telegram Alerts:** Deduplicated once-per-event alerts (`EOD` watchlist, live breakout/T1/T2/SL, Bias flip, and `3:15 PM` BTST/STBT scan)

## Local Setup
```powershell
pip install -r requirements.txt
copy .env.example .env   # fill in your Fyers & Telegram secrets locally
streamlit run nse_daily_planner.py --server.port 8501
```

## Streamlit Community Cloud Setup
- **Main file path:** `nse_daily_planner.py`
- Add your secrets under **App Settings → Secrets** (TOML format):
```toml
FYERS_APP_ID = "YOUR_APP_ID-100"
FYERS_SECRET_KEY = "YOUR_SECRET_KEY"
FYERS_REDIRECT_URI = "http://127.0.0.1:8787/fyers/callback"
TOTP_KEY = "YOUR_BASE32_TOTP_SECRET"
FYERS_CLIENT_ID = "YOUR_CLIENT_ID"
FYERS_PIN = "YOUR_PIN"
TELEGRAM_BOT_TOKEN = "YOUR_TELEGRAM_BOT_TOKEN"
TELEGRAM_CHAT_ID = "YOUR_TELEGRAM_CHAT_ID"
```

## Launchers (Windows)
- `run_live_alerts.bat` — live market-hours (`09:00–15:40 IST`) Telegram alerts & `3:15 PM` BTST/STBT scan
- `run_nse_8pm.bat` — evening EOD download, Excel log, and next-session Telegram watchlist

> **Disclaimer:** Educational research & analysis tool only — not financial or investment advice.
