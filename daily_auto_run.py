# import os
# from datetime import datetime
# from nse_downloader import download_nse_eod
# from nse_mcp_server import get_clean_fo_equity_plan

# def run_daily_job():
#     today = datetime.now()
#     # શનિવાર (5) કે રવિવાર (6) હોય તો માર્કેટ બંધ હોય એટલે સ્કિપ કરો
#     if today.weekday() >= 5:
#         print(f"આજે વીકેન્ડ છે ({today.strftime('%A')}), એટલે જોબ સ્કિપ કરી.")
#         return

#     date_str = today.strftime("%d%m%Y")
#     print(f"[{today.strftime('%H:%M:%S')}] {date_str} માટે Auto-Run શરૂ થઈ રહ્યું છે...")

#     # 1. આજનો NSE ડેટા ડાઉનલોડ કરો
#     try:
#         download_nse_eod(today)
#         print("NSE ડેટા ડાઉનલોડ થઈ ગયો.")
#     except Exception as e:
#         print(f"ડાઉનલોડમાં ભૂલ: {e}")

#     # 2. F&O Equity પ્લાન બનાવીને Excel + Telegram પર મોકલો
#     result = get_clean_fo_equity_plan(
#         date_str=date_str,
#         min_delivery_pct=40.0,
#         top_n=10,
#         send_telegram=True
#     )
#     print(result)

# if __name__ == "__main__":
#     run_daily_job()

import sys
from datetime import datetime, timedelta
from nse_downloader import download_nse_eod
from nse_mcp_server import get_clean_fo_equity_plan

def _resolve_target_date(now: datetime, date_arg: str | None = None):
    if date_arg:
        return datetime.strptime(date_arg, "%d%m%Y")
    # શનિવાર (5) કે રવિવાર (6) હોય તો સ્કિપ કરો
    if now.weekday() >= 5:
        return None
    # બજાર બંધ થયા પછી (15:45 પછી) આજનો ડેટા, સવારે ગઈકાલનો (સોમવારે શુક્રવારનો) ડેટા
    if (now.hour, now.minute) >= (15, 45):
        return now
    days_back = 3 if now.weekday() == 0 else 1
    return now - timedelta(days=days_back)

def run_daily_job(date_arg: str | None = None, send_telegram: bool = True):
    now = datetime.now()
    data_date = _resolve_target_date(now, date_arg)
    if data_date is None:
        print(f"આજે વીકેન્ડ છે ({now.strftime('%A')}), એટલે જોબ સ્કિપ કરી.")
        return

    date_str = data_date.strftime("%d%m%Y")
    print(f"[{now.strftime('%H:%M:%S')}] Auto-Run: {date_str} ({data_date.strftime('%d-%b-%Y')}) નો ડેટા લઈ રહ્યું છે...")

    try:
        dl_status = download_nse_eod(data_date)
        print(f"ડાઉનલોડ સ્ટેટસ: {dl_status}")
    except Exception as e:
        print(f"ડાઉનલોડમાં ભૂલ: {e}")

    result = get_clean_fo_equity_plan(
        date_str=date_str,
        min_delivery_pct=40.0,
        top_n=10,
        send_telegram=send_telegram
    )
    print(result)

    # Next-session Intraday BUY + BTST/STBT Google Sheet sync (always runs if configured)
    iso_date = data_date.strftime("%d-%m-%Y")
    try:
        from nse_live_monitor import (
            build_buy_watchlist,
            build_btst_stbt_eod,
            _nifty_day_change,
            format_buy_setups_telegram,
            load_alert_state,
            save_alert_state,
        )
        from gsheets_sync import (
            get_gsheet_status,
            sync_intraday_buy_to_gsheet,
            sync_btst_stbt_to_gsheet,
            sync_paper_trades_to_gsheet,
        )
        from paper_trader import auto_log_paper_trades, evaluate_paper_trades, build_general_report
        from telegram_utils import send_telegram_message

        gs_ready = get_gsheet_status()["ready"]
        df_buy, src_date = build_buy_watchlist(date_str=date_str, top_n=5)
        if gs_ready and not df_buy.empty:
            print("📊 Google Sheet (BUY):", sync_intraday_buy_to_gsheet(df_buy, date_label=iso_date))

        df_btst, df_stbt, _, bt_vix = build_btst_stbt_eod(date_str=date_str, top_n=5)
        if gs_ready and (not df_btst.empty or not df_stbt.empty):
            n_chg = _nifty_day_change(date_str)
            print(
                "📊 Google Sheet (BTST/STBT):",
                sync_btst_stbt_to_gsheet(
                    df_btst, df_stbt,
                    date_label=iso_date,
                    mode_label=f"EOD {date_str}",
                    vix=bt_vix,
                    nifty_chg=n_chg,
                ),
            )

        # Next-session Intraday BUY Setup Telegram alert (deduplicated per date)
        if send_telegram and not df_buy.empty and src_date:
            state = load_alert_state()
            eod_key = f"EOD_BUY_{date_str}"
            if state.get(eod_key):
                print(f"ℹ️ {date_str} Intraday BUY Setups Telegram પર પહેલાથી મોકલી દીધા છે.")
            else:
                msg = format_buy_setups_telegram(df_buy, src_date, max_loss_rs=1000.0)
                tg_status = send_telegram_message(msg)
                print(f"📲 Intraday BUY Setups Telegram: {tg_status}")
                if "મોકલાઈ ગયો" in tg_status:
                    state[eod_key] = datetime.now().strftime("%H:%M:%S")
                    save_alert_state(state)
        # Auto Paper Trade log + evaluation (BTST/STBT, Intraday, Positional)
        df_pt, pt_added = auto_log_paper_trades(date_str=date_str, top_n=5)
        df_pt, pt_eval = evaluate_paper_trades(use_live_quotes=False)
        print(f"📝 Paper Trades: +{pt_added} new, {pt_eval} closed (total {len(df_pt)})")
        if gs_ready and not df_pt.empty:
            print("📊 Google Sheet (Paper Trades):", sync_paper_trades_to_gsheet(df_pt, build_general_report(df_pt)))
    except Exception as e:
        print(f"⚠️ Intraday BUY / BTST sync error: {e}")

if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--no-telegram"]
    send_tg = "--no-telegram" not in sys.argv[1:]
    target_arg = args[0] if args else None
    run_daily_job(date_arg=target_arg, send_telegram=send_tg)