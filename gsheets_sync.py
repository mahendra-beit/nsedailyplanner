import json
import os
import re
from datetime import datetime, timedelta, timezone
import pandas as pd

from telegram_utils import get_secret

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SA_FILE = os.path.join(BASE_DIR, "google_service_account.json")
IST = timezone(timedelta(hours=5, minutes=30))

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


def _extract_sheet_id(raw: str) -> str:
    text = (raw or "").strip()
    m = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", text)
    return m.group(1) if m else text


def format_dd_mm_yyyy(raw_date: str) -> str:
    """Normalize YYYY-MM-DD, DDMMYYYY, or DD-MM-YYYY into consistent DD-MM-YYYY."""
    text = str(raw_date or "").strip()
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d%m%Y", "%Y/%m/%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).strftime("%d-%m-%Y")
        except ValueError:
            continue
    return text


def _load_sa_credentials():
    from google.oauth2.service_account import Credentials

    # 1. Local JSON file path
    sa_file = get_secret("GOOGLE_SERVICE_ACCOUNT_FILE") or DEFAULT_SA_FILE
    if not os.path.isabs(sa_file):
        sa_file = os.path.join(BASE_DIR, sa_file)
    if os.path.exists(sa_file):
        return Credentials.from_service_account_file(sa_file, scopes=SCOPES)

    # 2. JSON string in env / st.secrets
    sa_json_str = get_secret("GOOGLE_SERVICE_ACCOUNT_JSON")
    if sa_json_str:
        info = json.loads(sa_json_str)
        return Credentials.from_service_account_info(info, scopes=SCOPES)

    # 3. TOML table [gcp_service_account] in Streamlit Cloud secrets
    try:
        import streamlit as st
        if "gcp_service_account" in st.secrets:
            return Credentials.from_service_account_info(dict(st.secrets["gcp_service_account"]), scopes=SCOPES)
    except Exception:
        pass

    return None


def get_gsheet_status() -> dict:
    sheet_id = _extract_sheet_id(get_secret("GOOGLE_SHEET_ID"))
    sa_file = get_secret("GOOGLE_SERVICE_ACCOUNT_FILE") or DEFAULT_SA_FILE
    if not os.path.isabs(sa_file):
        sa_file = os.path.join(BASE_DIR, sa_file)

    has_creds = os.path.exists(sa_file) or bool(get_secret("GOOGLE_SERVICE_ACCOUNT_JSON"))
    if not has_creds:
        try:
            import streamlit as st
            has_creds = "gcp_service_account" in st.secrets
        except Exception:
            pass

    return {
        "sheet_id_set": bool(sheet_id),
        "credentials_set": has_creds,
        "ready": bool(sheet_id and has_creds),
    }


def _open_spreadsheet():
    import gspread

    sheet_id = _extract_sheet_id(get_secret("GOOGLE_SHEET_ID"))
    if not sheet_id:
        raise RuntimeError("Missing GOOGLE_SHEET_ID in .env or Streamlit Secrets.")
    creds = _load_sa_credentials()
    if creds is None:
        raise RuntimeError("Missing google_service_account.json (or gcp_service_account in Streamlit Secrets).")
    gc = gspread.authorize(creds)
    return gc.open_by_key(sheet_id)


def _upsert_rows(ws_name: str, headers: list[str], rows: list[list], key_cols: tuple[int, ...]) -> str:
    sh = _open_spreadsheet()
    try:
        ws = sh.worksheet(ws_name)
    except Exception:
        ws = sh.add_worksheet(title=ws_name, rows=1000, cols=max(len(headers), 12))

    existing = ws.get_all_values()
    if not existing:
        ws.append_row(headers, value_input_option="USER_ENTERED")
        existing_keys = set()
    else:
        if existing[0] != headers:
            ws.update("A1", [headers])
        existing_keys = {
            tuple(str(r[i]) if i < len(r) else "" for i in key_cols)
            for r in existing[1:]
        }

    new_rows = []
    for r in rows:
        k = tuple(str(r[i]) for i in key_cols)
        if k not in existing_keys:
            new_rows.append(["" if v is None or pd.isna(v) else v for v in r])
            existing_keys.add(k)

    if new_rows:
        ws.append_rows(new_rows, value_input_option="USER_ENTERED")
    return f"Synced {len(new_rows)} new row(s) to '{ws_name}' (skipped {len(rows) - len(new_rows)} duplicate(s))."


def sync_btst_stbt_to_gsheet(
    df_btst: pd.DataFrame,
    df_stbt: pd.DataFrame,
    date_label: str,
    mode_label: str = "Live 3:15 PM",
    vix: float | None = None,
    nifty_chg: float | None = None,
) -> str:
    st_info = get_gsheet_status()
    if not st_info["ready"]:
        return "Google Sheet not configured yet."

    date_label = format_dd_mm_yyyy(date_label)
    now_t = datetime.now(IST).strftime("%H:%M:%S")
    headers = [
        "Date", "Time", "Mode", "Side", "Prob %", "Symbol", "Setup",
        "OI % Chg", "Price % Chg", "Close", "VWAP (Avg)", "Close Str %",
        "Option Play", "India VIX", "NIFTY Chg %", "Risk Note",
    ]
    rows = []
    for side, df in (("BTST", df_btst), ("STBT", df_stbt)):
        if df is None or df.empty:
            continue
        for _, r in df.iterrows():
            rows.append([
                date_label,
                now_t,
                mode_label,
                side,
                int(r["Prob %"]) if "Prob %" in r and pd.notna(r["Prob %"]) else "",
                str(r.get("Symbol", "")),
                str(r.get("Setup", "")),
                round(float(r["OI % Chg"]), 2) if pd.notna(r.get("OI % Chg")) else "",
                round(float(r["Price % Chg"]), 2) if pd.notna(r.get("Price % Chg")) else "",
                round(float(r["Close"]), 2) if pd.notna(r.get("Close")) else "",
                round(float(r["VWAP (Avg)"]), 2) if pd.notna(r.get("VWAP (Avg)")) else "",
                round(float(r["Close Str %"]), 1) if pd.notna(r.get("Close Str %")) else "",
                str(r.get("Option Play", "")),
                round(float(vix), 2) if vix is not None else "",
                round(float(nifty_chg), 2) if nifty_chg is not None else "",
                str(r.get("Risk Note", "")),
            ])
    if not rows:
        return "No BTST/STBT setups to sync."
    # Deduplicate by (Date, Mode, Side, Symbol)
    return _upsert_rows("BTST_STBT_Log", headers, rows, key_cols=(0, 2, 3, 5))


def sync_intraday_buy_to_gsheet(df_buy: pd.DataFrame, date_label: str) -> str:
    st_info = get_gsheet_status()
    if not st_info["ready"]:
        return "Google Sheet not configured yet."
    if df_buy is None or df_buy.empty:
        return "No Intraday BUY setups to sync."

    date_label = format_dd_mm_yyyy(date_label)

    headers = [
        "Date", "Grade", "Prob %", "Buy Score", "Symbol", "Setup",
        "OI % Chg", "Price % Chg", "Close", "Close Str %", "Delivery %",
        "Trigger (PDH+)", "SL", "SL %", "T1 (1:1.5)", "T2 (1:2.5)", "Qty (Risk)", "Note",
    ]
    rows = []
    for _, r in df_buy.iterrows():
        rows.append([
            date_label,
            str(r.get("Grade", "")),
            int(r["Prob %"]) if "Prob %" in r and pd.notna(r["Prob %"]) else "",
            round(float(r["Buy Score"]), 1) if pd.notna(r.get("Buy Score")) else "",
            str(r.get("Symbol", "")),
            str(r.get("Setup", "")),
            round(float(r["OI % Chg"]), 2) if pd.notna(r.get("OI % Chg")) else "",
            round(float(r["Price % Chg"]), 2) if pd.notna(r.get("Price % Chg")) else "",
            round(float(r["Close"]), 2) if pd.notna(r.get("Close")) else "",
            round(float(r["Close Str %"]), 1) if pd.notna(r.get("Close Str %")) else "",
            round(float(r["Delivery %"]), 2) if pd.notna(r.get("Delivery %")) else "",
            round(float(r["Trigger (PDH+)"]), 2) if pd.notna(r.get("Trigger (PDH+)")) else "",
            round(float(r["SL"]), 2) if pd.notna(r.get("SL")) else "",
            round(float(r["SL %"]), 2) if pd.notna(r.get("SL %")) else "",
            round(float(r["T1 (1:1.5)"]), 2) if pd.notna(r.get("T1 (1:1.5)")) else "",
            round(float(r["T2 (1:2.5)"]), 2) if pd.notna(r.get("T2 (1:2.5)")) else "",
            int(r["Qty (Risk)"]) if pd.notna(r.get("Qty (Risk)")) else "",
            str(r.get("Note", "")),
        ])
    return _upsert_rows("Intraday_BUY_Log", headers, rows, key_cols=(0, 4))


def sync_daily_plan_to_gsheet(df_plan: pd.DataFrame, date_label: str) -> str:
    st_info = get_gsheet_status()
    if not st_info["ready"]:
        return "Google Sheet not configured yet."
    if df_plan is None or df_plan.empty:
        return "No Daily Plan rows to sync."

    date_label = format_dd_mm_yyyy(date_label)

    headers = ["Date", "Action", "Symbol", "OI % Chg", "Price % Chg", "Close", "PDH", "PDL", "Delivery %", "Qty Traded", "Volume"]
    sym_col = "symbol" if "symbol" in df_plan.columns else "Symbol"
    oi_col = "avgInOI" if "avgInOI" in df_plan.columns else "%chng in OI"
    rows = []
    for _, r in df_plan.iterrows():
        rows.append([
            date_label,
            str(r.get("Action", "")),
            str(r.get(sym_col, "")),
            round(float(r[oi_col]), 2) if oi_col in r and pd.notna(r[oi_col]) else "",
            round(float(r["Price % Chg"]), 2) if "Price % Chg" in r and pd.notna(r["Price % Chg"]) else "",
            round(float(r["Close"]), 2) if "Close" in r and pd.notna(r["Close"]) else (r.get("underlyingValue", "")),
            round(float(r["PDH"]), 2) if "PDH" in r and pd.notna(r["PDH"]) else "",
            round(float(r["PDL"]), 2) if "PDL" in r and pd.notna(r["PDL"]) else "",
            round(float(r["Delivery %"]), 2) if "Delivery %" in r and pd.notna(r["Delivery %"]) else "",
            int(r["Qty Traded"]) if "Qty Traded" in r and pd.notna(r["Qty Traded"]) else "",
            int(r["volume"]) if "volume" in r and pd.notna(r["volume"]) else "",
        ])
    return _upsert_rows("Daily_Equity_Plan", headers, rows, key_cols=(0, 2))


def sync_paper_trades_to_gsheet(df_trades: pd.DataFrame, df_report: pd.DataFrame | None = None) -> str:
    """Sync full Paper Trades ledger and General Report summary to Google Sheets."""
    st_info = get_gsheet_status()
    if not st_info["ready"]:
        return "Google Sheet not configured yet."
    if df_trades is None or df_trades.empty:
        return "No paper trades to sync."

    sh = _open_spreadsheet()
    # 1. Replace Paper_Trades_Log cleanly so status/exit/SL/comment updates stay in sync
    try:
        ws_log = sh.worksheet("Paper_Trades_Log")
    except Exception:
        ws_log = sh.add_worksheet(title="Paper_Trades_Log", rows=1000, cols=22)

    headers = list(df_trades.columns)
    values = [headers]
    for _, r in df_trades.iterrows():
        values.append(["" if v is None or pd.isna(v) else v for v in r.tolist()])
    ws_log.clear()
    ws_log.update("A1", values, value_input_option="USER_ENTERED")

    # 2. Update Paper_Trade_Report summary tab
    if df_report is not None and not df_report.empty:
        try:
            ws_rep = sh.worksheet("Paper_Trade_Report")
        except Exception:
            ws_rep = sh.add_worksheet(title="Paper_Trade_Report", rows=50, cols=15)
        rep_vals = [list(df_report.columns)]
        for _, r in df_report.iterrows():
            rep_vals.append(["" if v is None or pd.isna(v) else v for v in r.tolist()])
        ws_rep.clear()
        ws_rep.update("A1", rep_vals, value_input_option="USER_ENTERED")

    return f"Synced {len(df_trades)} paper trade(s) & General Report to Google Sheet."
