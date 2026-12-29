"""Standalone 3:15 PM IST BTST/STBT scanner -> Telegram + Google Sheets."""
from datetime import datetime, timedelta, timezone
from nse_live_monitor import build_btst_stbt_live, format_btst_stbt_telegram
from telegram_utils import send_telegram_message
from gsheets_sync import sync_btst_stbt_to_gsheet

IST = timezone(timedelta(hours=5, minutes=30))


def main():
    now = datetime.now(IST)
    date_label = now.strftime("%d-%m-%Y")
    df_btst, df_stbt, meta = build_btst_stbt_live(top_n=5)
    print(f"[{now.strftime('%H:%M:%S IST')}] BTST: {len(df_btst)} | STBT: {len(df_stbt)}")
    if df_btst.empty and df_stbt.empty:
        print("No BTST/STBT setups found (holiday or market data unavailable).")
        return
    msg = format_btst_stbt_telegram(
        df_btst,
        df_stbt,
        label=f"{date_label} Live {meta.get('time', '15:15')}",
        vix=meta.get("vix"),
        nifty_chg=meta.get("nifty_chg"),
    )
    print("Telegram:", send_telegram_message(msg))
    print(
        "Google Sheet:",
        sync_btst_stbt_to_gsheet(
            df_btst,
            df_stbt,
            date_label=date_label,
            mode_label="Live 3:15 PM",
            vix=meta.get("vix"),
            nifty_chg=meta.get("nifty_chg"),
        ),
    )


if __name__ == "__main__":
    main()
