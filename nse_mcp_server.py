# import os
# import pandas as pd
# from datetime import datetime
# from mcp.server.fastmcp import FastMCP
# from nse_downloader import download_nse_eod, DATA_DIR

# # MCP Server initialize
# mcp = FastMCP("NSE-Daily-Planner")

# def parse_mto_file(filepath):
#     rows = []
#     with open(filepath, "r") as f:
#         for line in f:
#             parts = line.strip().split(",")
#             if len(parts) >= 7 and parts[0] == "20":
#                 rows.append({
#                     "Symbol": parts[2].strip(),
#                     "Series": parts[3].strip(),
#                     "Qty Traded": pd.to_numeric(parts[4], errors="coerce"),
#                     "Deliverable Qty": pd.to_numeric(parts[5], errors="coerce"),
#                     "Delivery %": pd.to_numeric(parts[6], errors="coerce")
#                 })
#     return pd.DataFrame(rows)

# @mcp.tool()
# def download_nse_data(date_str: str = "") -> str:
#     """
#     આપેલી તારીખ (DDMMYYYY) માટે NSE ની Participant OI, Volume, MTO Delivery અને Spurts in OI ડાઉનલોડ કરે.
#     date_str ખાલી હોય તો આજની તારીખ લેશે.
#     """
#     try:
#         if date_str:
#             dt = datetime.strptime(date_str, "%d%m%Y")
#         else:
#             dt = datetime.now()
#         download_nse_eod(dt)
#         return f"સફળતાપૂર્વક {dt.strftime('%d-%b-%Y')} નો NSE ડેટા ડાઉનલોડ થઈ ગયો."
#     except Exception as e:
#         return f"ભૂલ: {e}"

# @mcp.tool()
# def get_fii_pro_net_oi(date_str: str) -> str:
#     """
#     FII, DII, Pro અને Client નો Net Index Futures (Long - Short) અને તેજી/મંદીનું સિગ્નલ આપે.
#     date_str ફોર્મેટ: DDMMYYYY (દા.ત. 18122026)
#     """
#     path = os.path.join(DATA_DIR, f"fao_participant_oi_{date_str}.csv")
#     if not os.path.exists(path):
#         return f"{path} મળી નથી. પહેલા download_nse_data('{date_str}') ચલાવો."

#     df = pd.read_csv(path, skiprows=1)
#     df.columns = df.columns.str.strip()
#     for c in df.columns:
#         if c != "Client Type":
#             df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0)

#     df["Net Index Futures"] = df["Future Index Long"] - df["Future Index Short"]
#     df["Net Index Call"] = df["Option Index Call Long"] - df["Option Index Call Short"]
#     df["Net Index Put"] = df["Option Index Put Long"] - df["Option Index Put Short"]

#     summary = df[["Client Type", "Net Index Futures", "Net Index Call", "Net Index Put"]]
#     return summary.to_string(index=False)

# @mcp.tool()
# def get_swing_delivery_stocks(date_str: str, min_delivery_pct: float = 50.0, min_qty: int = 100000, top_n: int = 10) -> str:
#     """
#     MTO ફાઈલમાંથી સ્વિંગ ટ્રેડિંગ માટે હાઈ Delivery % વાળા EQ શેરો શોધીને આપે.
#     date_str ફોર્મેટ: DDMMYYYY (દા.ત. 18122026)
#     """
#     path = os.path.join(DATA_DIR, f"MTO_{date_str}.DAT")
#     if not os.path.exists(path):
#         return f"{path} મળી નથી. પહેલા download_nse_data('{date_str}') ચલાવો."

#     df = parse_mto_file(path)
#     df_eq = df[
#         (df["Series"] == "EQ") &
#         (df["Delivery %"] >= min_delivery_pct) &
#         (df["Qty Traded"] >= min_qty)
#     ].sort_values(by="Delivery %", ascending=False).head(top_n)

#     return df_eq.to_string(index=False)

# @mcp.tool()
# def get_top_oi_spurts(date_str: str, top_n: int = 10) -> str:
#     """
#     Spurts in OI ફાઈલમાંથી સૌથી વધુ OI ફેરફાર વાળા ટોપ સ્ટોક્સ બતાવે.
#     date_str ફોર્મેટ: DDMMYYYY (દા.ત. 18122026)
#     """
#     path = os.path.join(DATA_DIR, f"Spurts-in-OI-auto-{date_str}.csv")
#     if not os.path.exists(path):
#         return f"{path} મળી નથી. પહેલા download_nse_data('{date_str}') ચલાવો."

#     df = pd.read_csv(path)
#     df.columns = df.columns.str.strip()
#     oi_col = "avgInOI" if "avgInOI" in df.columns else ("%chng in OI" if "%chng in OI" in df.columns else None)
#     if oi_col:
#         df[oi_col] = pd.to_numeric(df[oi_col], errors="coerce").fillna(0)
#         df = df.sort_values(by=oi_col, ascending=False).head(top_n)
#     return df.head(top_n).to_string(index=False)

# if __name__ == "__main__":
#     mcp.run()

import os
import requests
import pandas as pd
from datetime import datetime
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from nse_downloader import download_nse_eod, DATA_DIR

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

# --- Telegram Settings (loaded from .env or Streamlit Cloud secrets) ---
def _get_secret(key: str) -> str:
    val = os.getenv(key, "").strip()
    if val:
        return val
    try:
        import streamlit as st
        return str(st.secrets.get(key, "")).strip()
    except Exception:
        return ""

TELEGRAM_BOT_TOKEN = _get_secret("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = _get_secret("TELEGRAM_CHAT_ID")
EXCEL_LOG_PATH = os.path.join(DATA_DIR, "NSE_Daily_Trading_Plan.xlsx")


mcp = FastMCP("NSE-Daily-Planner")

def send_telegram_message(text: str) -> str:
    token = TELEGRAM_BOT_TOKEN or _get_secret("TELEGRAM_BOT_TOKEN")
    chat_id = TELEGRAM_CHAT_ID or _get_secret("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return "Telegram Token/Chat ID સેટ કરેલા નથી."
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "Markdown"}
    try:
        r = requests.post(url, json=payload, timeout=10)
        if r.status_code == 200:
            return "Telegram મેસેજ મોકલાઈ ગયો!"
        if r.status_code == 400 and "parse entities" in r.text.lower():
            # Fallback to plain text if Markdown parsing fails on special characters
            r_plain = requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": text}, timeout=10)
            if r_plain.status_code == 200:
                return "Telegram મેસેજ મોકલાઈ ગયો (plain text)!"
            return f"Telegram ભૂલ: {r_plain.text}"
        return f"Telegram ભૂલ: {r.text}"
    except Exception as e:
        return f"Telegram કનેક્શન ભૂલ: {e}"

def parse_mto_file(filepath):
    rows = []
    with open(filepath, "r") as f:
        for line in f:
            parts = line.strip().split(",")
            if len(parts) >= 7 and parts[0] == "20":
                rows.append({
                    "Symbol": parts[2].strip().upper(),
                    "Series": parts[3].strip(),
                    "Qty Traded": pd.to_numeric(parts[4], errors="coerce"),
                    "Deliverable Qty": pd.to_numeric(parts[5], errors="coerce"),
                    "Delivery %": pd.to_numeric(parts[6], errors="coerce")
                })
    return pd.DataFrame(rows)

@mcp.tool()
def get_clean_fo_equity_plan(date_str: str, min_delivery_pct: float = 40.0, top_n: int = 10, send_telegram: bool = False) -> str:
    """
    ETF અને સર્કિટ સ્ટોક્સ હટાવીને ફક્ત F&O Equity Stocks માટે Delivery % + OI Spurts નું કોમ્બિનેશન આપે છે.
    સાથે જ Excel માં સેવ કરે છે અને ઈચ્છા હોય તો Telegram પર મોકલે છે.
    """
    mto_path = os.path.join(DATA_DIR, f"MTO_{date_str}.DAT")
    sp_path = os.path.join(DATA_DIR, f"Spurts-in-OI-auto-{date_str}.csv")
    oi_path = os.path.join(DATA_DIR, f"fao_participant_oi_{date_str}.csv")
    bhav_path = os.path.join(DATA_DIR, f"sec_bhavdata_full_{date_str}.csv")

    if not os.path.exists(mto_path) or not os.path.exists(sp_path):
        return f"{date_str} ની MTO અથવા Spurts in OI ફાઈલ મળી નથી."

    # 1. MTO EQ ડેટા લો
    df_mto = parse_mto_file(mto_path)
    df_mto = df_mto[(df_mto["Series"] == "EQ") & (df_mto["Delivery %"] >= min_delivery_pct)]

    # 2. Spurts in OI (ફક્ત F&O Stocks - Index હટાવીને)
    df_sp = pd.read_csv(sp_path)
    df_sp.columns = df_sp.columns.str.strip()
    sym_col = "symbol" if "symbol" in df_sp.columns else "Symbol"
    oi_col = "avgInOI" if "avgInOI" in df_sp.columns else "%chng in OI"

    df_sp[sym_col] = df_sp[sym_col].astype(str).str.strip().str.upper()
    index_exclude = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "NIFTYFPI"]
    df_sp = df_sp[~df_sp[sym_col].isin(index_exclude)].copy()

    # 3. Cross-Match: ફક્ત F&O Equity Stocks જ રહેશે (કોઈ ETF નહીં!)
    sp_cols = [sym_col, oi_col] + [c for c in ("volume", "underlyingValue") if c in df_sp.columns]
    df_merged = pd.merge(
        df_sp[sp_cols],
        df_mto[["Symbol", "Qty Traded", "Delivery %"]],
        left_on=sym_col,
        right_on="Symbol",
        how="inner"
    ).drop(columns=["Symbol"])

    if df_merged.empty:
        return f"{date_str} માટે ≥{min_delivery_pct}% Delivery વાળા કોઈ F&O Equity સ્ટોક્સ મળ્યા નથી."

    # Enrich with exact Close, Price % Chg, PDH, PDL from Bhavdata if available
    if os.path.exists(bhav_path):
        df_b = pd.read_csv(bhav_path)
        df_b.columns = df_b.columns.str.strip()
        df_b["SYMBOL"] = df_b["SYMBOL"].astype(str).str.strip().str.upper()
        df_b["SERIES"] = df_b["SERIES"].astype(str).str.strip().str.upper()
        df_b = df_b[df_b["SERIES"] == "EQ"].copy()
        for col in ("PREV_CLOSE", "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE"):
            df_b[col] = pd.to_numeric(df_b[col], errors="coerce")
        df_b["Price % Chg"] = ((df_b["CLOSE_PRICE"] - df_b["PREV_CLOSE"]) / df_b["PREV_CLOSE"] * 100).round(2)
        df_b = df_b.rename(columns={
            "SYMBOL": sym_col,
            "CLOSE_PRICE": "Close",
            "HIGH_PRICE": "PDH",
            "LOW_PRICE": "PDL",
        })[[sym_col, "Close", "Price % Chg", "PDH", "PDL"]]
        df_merged = pd.merge(df_merged, df_b, on=sym_col, how="left")
        if "underlyingValue" in df_merged.columns:
            df_merged["underlyingValue"] = df_merged["Close"].combine_first(
                pd.to_numeric(df_merged["underlyingValue"], errors="coerce")
            )

    df_merged[oi_col] = pd.to_numeric(df_merged[oi_col], errors="coerce").fillna(0)
    df_merged["Delivery %"] = pd.to_numeric(df_merged["Delivery %"], errors="coerce").fillna(0)

    if "Price % Chg" in df_merged.columns:
        def _classify(row):
            oi = row[oi_col]
            prc = row["Price % Chg"]
            if pd.isna(prc):
                return "HIGH OI"
            if oi > 0 and prc > 0:
                return "BUY (Long Build-up)"
            if oi < 0 and prc > 0:
                return "BUY (Short Covering)"
            if oi > 0 and prc < 0:
                return "SELL (Short Build-up)"
            if oi < 0 and prc < 0:
                return "SELL (Long Unwinding)"
            return "NEUTRAL"
        df_merged["Action"] = df_merged.apply(_classify, axis=1)

    df_merged = df_merged.sort_values(by=[oi_col, "Delivery %"], ascending=False).head(top_n)

    # 4. Excel માં સેવ કરો (Date-wise Sheet)
    sheet_name = f"Plan_{date_str}"
    mode = "a" if os.path.exists(EXCEL_LOG_PATH) else "w"
    with pd.ExcelWriter(EXCEL_LOG_PATH, engine="openpyxl", mode=mode, if_sheet_exists="replace" if mode == "a" else None) as writer:
        df_merged.to_excel(writer, sheet_name=sheet_name, index=False)

    # 5. Summary બનાવો
    summary = f"📊 *NSE F&O Equity Plan ({date_str})*\n"
    summary += f"*(ETF વગર — High OI + ≥{min_delivery_pct}% Delivery)*\n\n"
    for _, r in df_merged.iterrows():
        act = f"{r['Action']} | " if "Action" in r else ""
        chg = f" | Price: {r['Price % Chg']:+.2f}%" if "Price % Chg" in r and pd.notna(r["Price % Chg"]) else ""
        spot_val = r["Close"] if "Close" in r and pd.notna(r["Close"]) else r.get("underlyingValue")
        spot_txt = f" | Close: {spot_val}" if spot_val is not None else ""
        summary += f"• *{r[sym_col]}* | {act}OI Chg: {r[oi_col]}%{chg} | Deliv: {r['Delivery %']}%{spot_txt}\n"

    # Participant OI summary (if available)
    if os.path.exists(oi_path):
        try:
            df_oi = pd.read_csv(oi_path, skiprows=1)
            df_oi.columns = df_oi.columns.str.strip()
            for col in ("Future Index Long", "Future Index Short"):
                df_oi[col] = pd.to_numeric(df_oi[col], errors="coerce").fillna(0)
            oi_lines = []
            for ctype in ("FII", "Pro", "Client"):
                row = df_oi[df_oi["Client Type"].astype(str).str.strip() == ctype]
                if not row.empty:
                    net_fut = int(row["Future Index Long"].iloc[0] - row["Future Index Short"].iloc[0])
                    oi_lines.append(f"{ctype}: {net_fut:,}")
            if oi_lines:
                summary += f"\n🏦 *Participant Net Index Fut:* {' | '.join(oi_lines)}"
        except Exception:
            pass
    else:
        summary += f"\n⏳ _Participant OI ({date_str}) હજુ NSE પર ઉપલબ્ધ નથી._"

    summary += f"\n✅ Excel માં સેવ થયું: `{EXCEL_LOG_PATH}`"

    if send_telegram:
        tg_status = send_telegram_message(summary)
        summary += f"\n📲 Telegram: {tg_status}"

    return summary

if __name__ == "__main__":
    mcp.run()