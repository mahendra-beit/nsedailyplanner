import importlib
import streamlit as st
import pandas as pd
import os
from datetime import datetime, timedelta, timezone
from nse_downloader import download_nse_eod, DATA_DIR, get_nse_session
import nse_live_monitor as _nlm
importlib.reload(_nlm)
from nse_live_monitor import (
    INDEX_DISPLAY_MAP,
    is_market_hours,
    fetch_indices_and_vix_with_fallback,
    fetch_option_chain_with_fallback,
    fetch_pre_open,
    evaluate_live_bias,
    save_live_snapshot,
    load_live_snapshots,
    compute_setup_probability,
    _nifty_day_change,
    format_buy_setups_telegram,
    check_live_buy_triggers,
    build_btst_stbt_eod,
    build_btst_stbt_live,
    format_btst_stbt_telegram,
)

def now_ist() -> datetime:
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None)
from fyers_fallback import get_fyers_status
from gsheets_sync import (
    get_gsheet_status,
    sync_btst_stbt_to_gsheet,
    sync_intraday_buy_to_gsheet,
    sync_paper_trades_to_gsheet,
)
from paper_trader import (
    auto_log_paper_trades,
    evaluate_paper_trades,
    build_general_report,
    load_paper_trades,
    save_paper_trades,
    format_general_report_telegram,
)
from nse_backtester import (
    sync_nse_history,
    load_cached_panel,
    run_backtests,
)
from telegram_utils import send_telegram_message

st.set_page_config(page_title="NSE Daily 8 PM Planner", layout="wide")
st.markdown(
    "<style>.block-container{padding-top:3.1rem;padding-bottom:1.5rem;}</style>",
    unsafe_allow_html=True,
)

def _default_report_date():
    """Pick today's EOD after 15:45 IST on weekdays, else latest complete local/previous trading day."""
    from datetime import timedelta
    if st.session_state.get("resolved_default_date"):
        return st.session_state["resolved_default_date"]
    now = now_ist()
    # On weekdays after 15:45 IST, check today's EOD first (auto-falls back if not yet published)
    if now.weekday() < 5 and (now.hour, now.minute) >= (15, 45):
        return now.date()
    candidates = []
    if os.path.exists(DATA_DIR):
        for name in os.listdir(DATA_DIR):
            if name.startswith("fao_participant_oi_") and name.endswith(".csv"):
                d_txt = name[len("fao_participant_oi_"):-len(".csv")]
                if os.path.exists(os.path.join(DATA_DIR, f"sec_bhavdata_full_{d_txt}.csv")):
                    try:
                        candidates.append(datetime.strptime(d_txt, "%d%m%Y").date())
                    except ValueError:
                        pass
    if candidates:
        return max(candidates)
    if now.weekday() == 5:
        return (now - timedelta(days=1)).date()
    if now.weekday() == 6:
        return (now - timedelta(days=2)).date()
    days_back = 3 if now.weekday() == 0 else 1
    return (now - timedelta(days=days_back)).date()

def _prev_weekday(d):
    from datetime import timedelta
    d = d - timedelta(days=1)
    while d.weekday() >= 5:
        d = d - timedelta(days=1)
    return d

# --- SIDEBAR ---
st.sidebar.header("📅 1. Date Select Karo")
selected_date = st.sidebar.date_input("Report Date", value=_default_report_date())

# Auto-fetch once on first load when any core file is missing (e.g., fresh Streamlit Cloud deploy)
_boot_ddmmyyyy = selected_date.strftime("%d%m%Y")
_boot_has_all = all(
    os.path.exists(os.path.join(DATA_DIR, fn))
    for fn in (
        f"fao_participant_oi_{_boot_ddmmyyyy}.csv",
        f"MTO_{_boot_ddmmyyyy}.DAT",
        f"sec_bhavdata_full_{_boot_ddmmyyyy}.csv",
        f"Spurts-in-OI-auto-{_boot_ddmmyyyy}.csv",
    )
)
if not _boot_has_all and not st.session_state.get(f"boot_tried_{_boot_ddmmyyyy}"):
    st.session_state[f"boot_tried_{_boot_ddmmyyyy}"] = True
    with st.spinner(f"Fetching latest EOD data for {selected_date.strftime('%d-%b-%Y')}..."):
        try:
            _dl = download_nse_eod(selected_date)
            # If selected_date was an NSE holiday (missing F&O participant_oi or bhavdata), step back to previous trading day
            if not (_dl.get("bhavdata") and _dl.get("participant_oi")) and not st.session_state.get("resolved_default_date"):
                _cand = selected_date
                for _ in range(4):
                    _cand = _prev_weekday(_cand)
                    _dl2 = download_nse_eod(_cand)
                    if _dl2.get("bhavdata") and _dl2.get("participant_oi"):
                        st.session_state["resolved_default_date"] = _cand
                        st.rerun()
                        break
        except Exception:
            pass

if st.sidebar.button("🔄 Download & Load Data"):
    with st.spinner("NSE par thi badhi files download thai rahi che..."):
        dl_status = download_nse_eod(selected_date)
    missing = [k for k in ("participant_oi", "participant_vol", "mto", "bhavdata", "spurts_oi", "indices") if not dl_status.get(k)]
    if not missing:
        st.sidebar.success("Download complete! Badhi files mali gai.")
    elif not (dl_status.get("bhavdata") and dl_status.get("participant_oi")):
        st.sidebar.warning(f"{selected_date.strftime('%d-%b-%Y')} seems to be an NSE Holiday or EOD not published yet. Try the previous trading day.")
    else:
        st.sidebar.warning(f"Partial download. Missing/pending: {', '.join(missing)}")

st.sidebar.markdown("---")
st.sidebar.header("⚙️ 2. Swing Filter Settings")
min_deliv_pct = st.sidebar.slider("Min Delivery % (Swing)", 30, 90, 50)
min_traded_qty = st.sidebar.number_input("Min Traded Qty", min_value=1000, value=100000, step=10000)

st.sidebar.markdown("---")
spurts_file = st.sidebar.file_uploader("Spurts in OI (Manual CSV - Optional)", type=["csv"])

st.sidebar.markdown("---")
with st.sidebar.expander("🔑 Fyers Fallback Status", expanded=False):
    fy_st = get_fyers_status()
    st.write(f"**App Configured:** {'✅' if fy_st['configured'] else '❌'}")
    st.write(f"**TOTP Ready:** {'✅' if fy_st['totp_ready'] else '⚠️ Needs Client ID & PIN in .env'}")
    st.write(f"**Today Token:** {'✅ Active (' + str(fy_st['token_method']) + ')' if fy_st['token_valid'] else '⏳ Not logged in'}")
    if not fy_st["token_valid"]:
        st.caption("Run `python fyers_fallback.py --login-browser` or fill `FYERS_CLIENT_ID` & `FYERS_PIN` in `.env` and run `--login-totp`.")

with st.sidebar.expander("📊 Google Sheets Sync", expanded=False):
    gs_st = get_gsheet_status()
    st.write(f"**Sheet ID:** {'✅' if gs_st['sheet_id_set'] else '⏳ Not set'}")
    st.write(f"**Service Account:** {'✅' if gs_st['credentials_set'] else '⏳ Not set'}")
    st.write(f"**Status:** {'✅ Connected' if gs_st['ready'] else '⏳ Waiting for setup'}")

# --- FILE PATHS ---
ddmmyyyy = selected_date.strftime("%d%m%Y")
part_oi_path = os.path.join(DATA_DIR, f"fao_participant_oi_{ddmmyyyy}.csv")
part_vol_path = os.path.join(DATA_DIR, f"fao_participant_vol_{ddmmyyyy}.csv")
mto_path = os.path.join(DATA_DIR, f"MTO_{ddmmyyyy}.DAT")
bhavdata_path = os.path.join(DATA_DIR, f"sec_bhavdata_full_{ddmmyyyy}.csv")
indices_path = os.path.join(DATA_DIR, f"indices_{ddmmyyyy}.csv")
spurts_auto_path = os.path.join(DATA_DIR, f"Spurts-in-OI-auto-{ddmmyyyy}.csv")

INDEX_SYMBOLS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "NIFTYFPI"]
INDEX_NAME_MAP = {
    "NIFTY 50": "NIFTY",
    "NIFTY BANK": "BANKNIFTY",
    "NIFTY FIN SERVICE": "FINNIFTY",
    "NIFTY MIDCAP SELECT": "MIDCPNIFTY",
    "NIFTY NEXT 50": "NIFTYNXT50",
}

def load_price_lookup():
    rows = []
    if os.path.exists(bhavdata_path):
        df_b = pd.read_csv(bhavdata_path)
        df_b.columns = df_b.columns.str.strip()
        df_b["SYMBOL"] = df_b["SYMBOL"].astype(str).str.strip().str.upper()
        df_b["SERIES"] = df_b["SERIES"].astype(str).str.strip().str.upper()
        df_b = df_b[df_b["SERIES"] == "EQ"].copy()
        for col in ("PREV_CLOSE", "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE", "DELIV_PER"):
            df_b[col] = pd.to_numeric(df_b[col], errors="coerce")
        df_b["Price % Chg"] = ((df_b["CLOSE_PRICE"] - df_b["PREV_CLOSE"]) / df_b["PREV_CLOSE"] * 100).round(2)
        rows.append(pd.DataFrame({
            "Symbol": df_b["SYMBOL"],
            "Close": df_b["CLOSE_PRICE"].round(2),
            "Prev Close": df_b["PREV_CLOSE"].round(2),
            "Price % Chg": df_b["Price % Chg"],
            "PDH": df_b["HIGH_PRICE"].round(2),
            "PDL": df_b["LOW_PRICE"].round(2),
            "Delivery %": df_b["DELIV_PER"].round(2),
        }))
    if os.path.exists(indices_path):
        df_i = pd.read_csv(indices_path)
        df_i.columns = df_i.columns.str.strip()
        df_i = df_i[df_i["index"].isin(INDEX_NAME_MAP.keys())].copy()
        if not df_i.empty:
            rows.append(pd.DataFrame({
                "Symbol": df_i["index"].map(INDEX_NAME_MAP),
                "Close": pd.to_numeric(df_i["last"], errors="coerce").round(2),
                "Prev Close": pd.to_numeric(df_i["previousClose"], errors="coerce").round(2),
                "Price % Chg": pd.to_numeric(df_i["percentChange"], errors="coerce").round(2),
                "PDH": pd.to_numeric(df_i["high"], errors="coerce").round(2) if "high" in df_i.columns else None,
                "PDL": pd.to_numeric(df_i["low"], errors="coerce").round(2) if "low" in df_i.columns else None,
                "Delivery %": None,
            }))
    if not rows:
        return None
    return pd.concat(rows, ignore_index=True).drop_duplicates(subset=["Symbol"], keep="first")

def enrich_with_prices(df_raw):
    df_out = df_raw.copy()
    df_out.columns = df_out.columns.str.strip()
    sym_col = next((c for c in df_out.columns if c.lower() == "symbol"), None)
    price_df = load_price_lookup()
    if sym_col and price_df is not None:
        df_out["_sym_key"] = df_out[sym_col].astype(str).str.strip().str.upper()
        df_out = pd.merge(df_out, price_df, left_on="_sym_key", right_on="Symbol", how="left")
        df_out = df_out.drop(columns=["_sym_key"] + (["Symbol"] if sym_col != "Symbol" else []))
        # Replace truncated underlyingValue with exact Close where available
        if "underlyingValue" in df_out.columns and "Close" in df_out.columns:
            df_out["underlyingValue"] = df_out["Close"].combine_first(
                pd.to_numeric(df_out["underlyingValue"], errors="coerce")
            )
    return df_out

# --- HELPER FUNCTIONS ---
def parse_mto_file(filepath):
    rows = []
    with open(filepath, "r") as f:
        for line in f:
            parts = line.strip().split(",")
            if len(parts) >= 7 and parts[0] == "20":
                rows.append({
                    "Symbol": parts[2].strip(),
                    "Series": parts[3].strip(),
                    "Qty Traded": pd.to_numeric(parts[4], errors="coerce"),
                    "Deliverable Qty": pd.to_numeric(parts[5], errors="coerce"),
                    "Delivery %": pd.to_numeric(parts[6], errors="coerce")
                })
    return pd.DataFrame(rows)

def load_spurts_data():
    if spurts_file is not None:
        df = pd.read_csv(spurts_file)
        df.columns = df.columns.str.strip()
        return df, "Manual Uploaded CSV"
    elif os.path.exists(spurts_auto_path):
        df = pd.read_csv(spurts_auto_path)
        df.columns = df.columns.str.strip()
        return df, f"Auto-Downloaded ({spurts_auto_path})"
    return None, None

df_sp, sp_source = load_spurts_data()

# --- SLEEK 2-TIER PILL NAVIGATION ---
MENU_GROUPS = {
    "📊 Market Overview": [
        ("part_oi", "🏦 Participant OI"),
        ("part_vol", "📈 Volume"),
        ("nifty_sp", "📊 NIFTY OI"),
        ("fo_sp", "🔥 F&O Spurts"),
        ("top_movers", "🚀 Top Cash+F&O Movers"),
    ],
    "🎯 Trading Setups": [
        ("intraday_buy", "⚡ Intraday BUY"),
        ("btst", "🌙 BTST / STBT"),
        ("buysell", "🎯 Buy/Sell Guide"),
        ("swing", "📦 Swing (MTO %)"),
        ("paper_trades", "📝 Paper Trade & Report"),
    ],
    "📡 Live Market": [
        ("live", "📡 Live Monitor"),
    ],
    "🧪 Backtest & RSI": [
        ("backtest", "📈 Backtest & RSI"),
    ],
}

PAGE_META = {}
for _grp, _items in MENU_GROUPS.items():
    for _pid, _label in _items:
        PAGE_META[_pid] = (_grp, _label)

if "active_group" not in st.session_state:
    st.session_state["active_group"] = "🎯 Trading Setups"
if "active_page" not in st.session_state:
    st.session_state["active_page"] = "intraday_buy"

# Compact single-line header (kept clear of Streamlit Cloud's top-right toolbar)
_m_open, _m_txt = is_market_hours()
_m_badge = "🟢 Market Open" if _m_open else "⏸️ Market Closed"
st.markdown(
    f"### 📊 NSE Daily Planner &nbsp; "
    f"<span style='font-size:0.85rem;opacity:0.7;'>Date: <b>{selected_date.strftime('%d-%b-%Y')}</b> &nbsp;•&nbsp; {_m_badge}</span>",
    unsafe_allow_html=True,
)

grp_names = list(MENU_GROUPS.keys())
sel_grp = st.segmented_control(
    "Section",
    grp_names,
    default=st.session_state["active_group"],
    label_visibility="collapsed",
    key="nav_grp_ctrl",
)
if sel_grp and sel_grp != st.session_state["active_group"]:
    st.session_state["active_group"] = sel_grp
    st.session_state["active_page"] = MENU_GROUPS[sel_grp][0][0]

cur_items = MENU_GROUPS[st.session_state["active_group"]]
if len(cur_items) > 1:
    lbl_to_pid = {lbl: pid for pid, lbl in cur_items}
    pid_to_lbl = {pid: lbl for pid, lbl in cur_items}
    cur_lbl = pid_to_lbl.get(st.session_state["active_page"], cur_items[0][1])
    sel_lbl = st.segmented_control(
        "View",
        list(lbl_to_pid.keys()),
        default=cur_lbl,
        label_visibility="collapsed",
        key=f"nav_sub_{st.session_state['active_group']}",
    )
    if sel_lbl:
        st.session_state["active_page"] = lbl_to_pid[sel_lbl]
else:
    st.session_state["active_page"] = cur_items[0][0]

st.divider()
active_page = st.session_state["active_page"]

# --- TAB 1: Participant Wise OI ---
if active_page == "part_oi":
    st.subheader(f"Participant Wise OI & Next Day Bias ({selected_date.strftime('%d-%b-%Y')})")
    if os.path.exists(part_oi_path):
        df_oi = pd.read_csv(part_oi_path, skiprows=1)
        df_oi.columns = df_oi.columns.str.strip()
        for c in df_oi.columns:
            if c != "Client Type":
                df_oi[c] = pd.to_numeric(df_oi[c], errors="coerce").fillna(0)

        df_net = pd.DataFrame()
        df_net["Client Type"] = df_oi["Client Type"].str.strip()
        df_net["Net Index Futures"] = df_oi["Future Index Long"] - df_oi["Future Index Short"]
        df_net["Net Stock Futures"] = df_oi["Future Stock Long"] - df_oi["Future Stock Short"]
        df_net["Net Index Call"] = df_oi["Option Index Call Long"] - df_oi["Option Index Call Short"]
        df_net["Net Index Put"] = df_oi["Option Index Put Long"] - df_oi["Option Index Put Short"]

        def get_signal(row):
            if row["Client Type"] == "TOTAL":
                return "-"
            fut = row["Net Index Futures"]
            if fut > 10000:
                return "🟢 BULLISH (Net Long)"
            elif fut < -10000:
                return "🔴 BEARISH (Net Short)"
            return "🟡 NEUTRAL / SIDEWAYS"

        df_net["Index Fut Signal"] = df_net.apply(get_signal, axis=1)

        fii_row = df_net[df_net["Client Type"] == "FII"]
        pro_row = df_net[df_net["Client Type"] == "Pro"]
        cli_row = df_net[df_net["Client Type"] == "Client"]

        col1, col2, col3 = st.columns(3)
        if not fii_row.empty:
            fii_fut = int(fii_row["Net Index Futures"].values[0])
            col1.metric("FII Net Index Futures", f"{fii_fut:,}", delta="BULLISH" if fii_fut > 0 else "BEARISH")
        if not pro_row.empty:
            pro_fut = int(pro_row["Net Index Futures"].values[0])
            col2.metric("Pro Net Index Futures", f"{pro_fut:,}", delta="BULLISH" if pro_fut > 0 else "BEARISH")
        if not cli_row.empty:
            cli_fut = int(cli_row["Net Index Futures"].values[0])
            col3.metric("Client (Retail) Net Index Futures", f"{cli_fut:,}", delta="BULLISH" if cli_fut > 0 else "BEARISH")

        st.dataframe(df_net, width="stretch")
        st.download_button(
            "📥 Download Net OI Summary (CSV)",
            df_net.to_csv(index=False).encode("utf-8"),
            f"Net_OI_Summary_{ddmmyyyy}.csv",
            "text/csv"
        )
        with st.expander("📄 Raw Participant Wise OI Data"):
            st.dataframe(df_oi, width="stretch")
    else:
        st.info("Sidebar mathi 'Download & Load Data' button dabavo.")

# --- TOP CASH + F&O MOVERS (CATCHES BOSCH, XEROX, ETC.) ---
elif active_page == "top_movers":
    st.subheader(f"🚀 Top Cash + F&O Movers ({selected_date.strftime('%d-%b-%Y')})")
    st.caption("Scans ALL NSE EQ stocks (both F&O like BOSCHLTD and non-F&O cash stocks like XEROX) from sec_bhavdata_full.")
    if os.path.exists(bhavdata_path):
        mc1, mc2, mc3 = st.columns(3)
        with mc1:
            mv_dir = st.selectbox("Direction", ["🟢 Top Gainers", "🔴 Top Losers", "All Big Movers"], key="mv_dir")
        with mc2:
            mv_min_pct = st.number_input("Min |Price % Chg|", 1.0, 20.0, 4.0, 0.5, key="mv_min_pct")
        with mc3:
            mv_min_turn = st.number_input("Min Turnover (Cr ₹)", 0.0, 500.0, 10.0, 5.0, key="mv_min_turn")

        df_m = pd.read_csv(bhavdata_path)
        df_m.columns = df_m.columns.str.strip()
        df_m["SYMBOL"] = df_m["SYMBOL"].astype(str).str.strip().str.upper()
        df_m["SERIES"] = df_m["SERIES"].astype(str).str.strip().str.upper()
        df_m = df_m[df_m["SERIES"] == "EQ"].copy()
        for c in ("PREV_CLOSE", "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE", "DELIV_PER", "TURNOVER_LACS"):
            if c in df_m.columns:
                df_m[c] = pd.to_numeric(df_m[c], errors="coerce")
        df_m["Price % Chg"] = ((df_m["CLOSE_PRICE"] - df_m["PREV_CLOSE"]) / df_m["PREV_CLOSE"] * 100).round(2)
        rng = (df_m["HIGH_PRICE"] - df_m["LOW_PRICE"]).replace(0, float("nan"))
        df_m["Close Str %"] = (((df_m["CLOSE_PRICE"] - df_m["LOW_PRICE"]) / rng) * 100).clip(0, 100).round(1)
        df_m["Turnover Cr"] = (df_m["TURNOVER_LACS"] / 100.0).round(2)

        df_m = df_m[(df_m["Price % Chg"].abs() >= mv_min_pct) & (df_m["Turnover Cr"] >= mv_min_turn)].copy()
        if mv_dir == "🟢 Top Gainers":
            df_m = df_m[df_m["Price % Chg"] > 0].sort_values("Price % Chg", ascending=False)
        elif mv_dir == "🔴 Top Losers":
            df_m = df_m[df_m["Price % Chg"] < 0].sort_values("Price % Chg", ascending=True)
        else:
            df_m = df_m.reindex(df_m["Price % Chg"].abs().sort_values(ascending=False).index)

        show_m = df_m[["SYMBOL", "CLOSE_PRICE", "Price % Chg", "Close Str %", "DELIV_PER", "Turnover Cr", "HIGH_PRICE", "LOW_PRICE"]].head(30).rename(columns={
            "SYMBOL": "Symbol", "CLOSE_PRICE": "Close", "DELIV_PER": "Delivery %", "HIGH_PRICE": "PDH", "LOW_PRICE": "PDL"
        })
        st.metric("Matching Stocks", len(df_m))
        st.dataframe(show_m, width="stretch", hide_index=True)
    else:
        st.info("sec_bhavdata_full nathi mali. Sidebar mathi 'Download & Load Data' dabavo.")

# --- TAB 2: Swing Screener ---
elif active_page == "swing":
    st.subheader(f"🚀 Swing Screener — High Delivery % Stocks ({selected_date.strftime('%d-%b-%Y')})")
    if os.path.exists(mto_path):
        df_mto = parse_mto_file(mto_path)
        df_eq = df_mto[df_mto["Series"] == "EQ"].copy()
        swing_df = df_eq[
            (df_eq["Delivery %"] >= min_deliv_pct) &
            (df_eq["Qty Traded"] >= min_traded_qty)
        ].sort_values(by="Delivery %", ascending=False)

        c1, c2 = st.columns(2)
        c1.metric("Total EQ Stocks", len(df_eq))
        c2.metric(f"Filtered Swing Stocks (≥ {min_deliv_pct}% Deliv)", len(swing_df))

        st.dataframe(swing_df, width="stretch")
        st.download_button(
            "📥 Download Swing Watchlist (CSV)",
            swing_df.to_csv(index=False).encode("utf-8"),
            f"Swing_Delivery_Watchlist_{ddmmyyyy}.csv",
            "text/csv"
        )
    else:
        st.info("MTO file nathi mali. Sidebar mathi 'Download & Load Data' dabavo.")

# --- TAB 3: Volume ---
elif active_page == "part_vol":
    st.subheader(f"Participant Wise Trading Volume ({selected_date.strftime('%d-%b-%Y')})")
    if os.path.exists(part_vol_path):
        df_vol = pd.read_csv(part_vol_path, skiprows=1)
        df_vol.columns = df_vol.columns.str.strip()
        st.dataframe(df_vol, width="stretch")
        st.download_button(
            "📥 Download Trading Volume (CSV)",
            df_vol.to_csv(index=False).encode("utf-8"),
            f"Participant_Volume_{ddmmyyyy}.csv",
            "text/csv"
        )
    else:
        st.info("Sidebar mathi 'Download & Load Data' button dabavo.")

# --- TAB 4: NIFTY (Spurts in OI) ---
elif active_page == "nifty_sp":
    st.subheader("📊 NIFTY — Spurts in OI")
    if df_sp is not None:
        st.caption(f"Source: {sp_source}")
        df_sp_e = enrich_with_prices(df_sp)
        sym_col = next((c for c in df_sp_e.columns if c.lower() == "symbol"), None)
        if sym_col:
            df_nifty = df_sp_e[df_sp_e[sym_col].astype(str).str.upper() == "NIFTY"].copy()
            st.metric("NIFTY Contracts", len(df_nifty))
            st.dataframe(df_nifty, width="stretch", hide_index=True)
            st.download_button(
                "📥 Download NIFTY Spurts (CSV)",
                df_nifty.to_csv(index=False).encode("utf-8"),
                f"NIFTY_Spurts_{ddmmyyyy}.csv",
                "text/csv"
            )
        else:
            st.dataframe(df_sp_e, width="stretch")
    else:
        st.info("Auto-download file nathi mali. Sidebar mathi 'Download & Load Data' dabavo athva Manual CSV upload karo.")

# --- TAB 5: F&O Stocks (Spurts in OI) ---
elif active_page == "fo_sp":
    st.subheader("🔥 F&O Stocks — Spurts in OI")
    if df_sp is not None:
        st.caption(f"Source: {sp_source}")
        df_sp_e = enrich_with_prices(df_sp)
        sym_col = next((c for c in df_sp_e.columns if c.lower() == "symbol"), None)
        if sym_col:
            df_stocks = df_sp_e[~df_sp_e[sym_col].astype(str).str.upper().isin(INDEX_SYMBOLS)].copy()
            st.metric("F&O Stock Contracts", len(df_stocks))
            st.dataframe(df_stocks, width="stretch", hide_index=True)
            st.download_button(
                "📥 Download F&O Stocks Spurts (CSV)",
                df_stocks.to_csv(index=False).encode("utf-8"),
                f"FO_Stocks_Spurts_{ddmmyyyy}.csv",
                "text/csv"
            )
        else:
            st.dataframe(df_sp_e, width="stretch")
    else:
        st.info("Auto-download file nathi mali. Sidebar mathi 'Download & Load Data' dabavo athva Manual CSV upload karo.")

# --- TAB 6: Next Day Buy/Sell Guide (Top 5/10 High Probability) ---
# elif active_page == "buysell":
#     st.subheader("🎯 Next Day Buy / Sell Guide — Top 5 / 10 High Probability Setups")
#     if df_sp is not None:
#         st.caption(f"Source: {sp_source}")
#         top_n = st.radio("Top ketla setups jova che?", [5, 10], horizontal=True)

#         df_hp = df_sp.copy()
#         df_hp.columns = df_hp.columns.str.strip()

#         oi_pct_col = next((c for c in df_hp.columns if "chng" in c.lower() and "oi" in c.lower() and "%" in c), None)
#         ltp_pct_col = next((c for c in df_hp.columns if "chng" in c.lower() and "ltp" in c.lower() and "%" in c), None)
#         vol_col = next((c for c in df_hp.columns if "volume" in c.lower()), None)

#         if oi_pct_col and ltp_pct_col:
#             df_hp[oi_pct_col] = pd.to_numeric(df_hp[oi_pct_col], errors="coerce").fillna(0)
#             df_hp[ltp_pct_col] = pd.to_numeric(df_hp[ltp_pct_col], errors="coerce").fillna(0)
#             if vol_col:
#                 df_hp[vol_col] = pd.to_numeric(df_hp[vol_col], errors="coerce").fillna(0)

#             df_hp["Momentum Score"] = (df_hp[oi_pct_col].abs() * 0.6) + (df_hp[ltp_pct_col].abs() * 0.4)

#             def classify_setup(row):
#                 oi = row[oi_pct_col]
#                 prc = row[ltp_pct_col]
#                 if oi > 0 and prc > 0:
#                     return "🟢 BUY (Long Build-up)"
#                 elif oi < 0 and prc > 0:
#                     return "🟢 BUY (Short Covering)"
#                 elif oi > 0 and prc < 0:
#                     return "🔴 SELL (Short Build-up)"
#                 elif oi < 0 and prc < 0:
#                     return "🔴 SELL (Long Unwinding)"
#                 return "🟡 NEUTRAL"

#             df_hp["Setup Signal"] = df_hp.apply(classify_setup, axis=1)

#             buy_df = df_hp[df_hp["Setup Signal"].str.contains("BUY")].sort_values(
#                 by=["Momentum Score", vol_col] if vol_col else ["Momentum Score"],
#                 ascending=False
#             ).head(top_n)

#             sell_df = df_hp[df_hp["Setup Signal"].str.contains("SELL")].sort_values(
#                 by=["Momentum Score", vol_col] if vol_col else ["Momentum Score"],
#                 ascending=False
#             ).head(top_n)

#             col_b, col_s = st.columns(2)
#             with col_b:
#                 st.markdown(f"### 🟢 Top {top_n} High Probability **BUY** Setups")
#                 if not buy_df.empty:
#                     st.dataframe(buy_df, width="stretch")
#                 else:
#                     st.info("Aa data ma BUY setup malya nathi.")

#             with col_s:
#                 st.markdown(f"### 🔴 Top {top_n} High Probability **SELL** Setups")
#                 if not sell_df.empty:
#                     st.dataframe(sell_df, width="stretch")
#                 else:
#                     st.info("Aa data ma SELL setup malya nathi.")

#             st.info(
#                 "📌 **Next Day Execution Guide:** Savare **9:15–9:30 AM** wait karo. "
#                 "BUY setup mate stock **PDH + VWAP** upar sustain thay tyare j entry lo. "
#                 "SELL setup mate **PDL + VWAP** niche sustain thay tyare j entry lo. Fixed SL rakho."
#             )

#             combined_hp = pd.concat([buy_df, sell_df])
#             st.download_button(
#                 label=f"📥 Download Top {top_n} Buy/Sell Guide (CSV)",
#                 data=combined_hp.to_csv(index=False).encode("utf-8"),
#                 file_name=f"Top_{top_n}_Buy_Sell_Guide_{ddmmyyyy}.csv",
#                 mime="text/csv"
#             )
#         else:
#             st.warning("Spurts in OI file ma '%chng in OI' athva '% CHNG in LTP' column nathi mali.")
#             st.dataframe(df_hp.head(20), width="stretch")
#     else:
#         st.info("Pehla sidebar mathi 'Download & Load Data' dabavo athva Spurts in OI CSV upload karo.")

# --- TAB 6: Next Day Buy/Sell Guide (Arrows + Color Highlight + Filter) ---
elif active_page == "buysell":
    st.subheader("🎯 Next Day Buy / Sell Guide — ⬆️ BUY | ⬇️ SELL (Color Highlighted)")
    if df_sp is not None:
        bhav_note = " + NSE Bhavdata (exact Close, Price % Chg, PDH, PDL, Delivery %)" if os.path.exists(bhavdata_path) else ""
        st.caption(f"સ્ત્રોત: {sp_source}{bhav_note}")

        # યુઝર ફિલ્ટર કંટ્રોલ્સ
        col_f1, col_f2, col_f3, col_f4 = st.columns(4)
        with col_f1:
            top_n = st.radio("કેટલા ટોપ સ્ટોક્સ જોવા છે?", [5, 10, 20], horizontal=True)
        with col_f2:
            signal_filter = st.selectbox("ફિલ્ટર પસંદ કરો:", ["બધા (All)", "⬆️ ફક્ત BUY", "⬇️ ફક્ત SELL"])
        with col_f3:
            min_oi_filter = st.number_input("ઓછામાં ઓછો OI % ફેરફાર", min_value=0.0, value=5.0, step=1.0)
        with col_f4:
            include_indices = st.checkbox("Indices પણ બતાવો (NIFTY/BANKNIFTY)", value=False)

        df_hp = enrich_with_prices(df_sp)
        sym_col = next((c for c in df_hp.columns if c.lower() == "symbol"), None)
        if sym_col and not include_indices:
            df_hp = df_hp[~df_hp[sym_col].astype(str).str.strip().str.upper().isin(INDEX_SYMBOLS)].copy()

        # કોલમ શોધવી (Auto API + Bhavdata અને Manual CSV બંને માટે)
        oi_pct_col = next((c for c in df_hp.columns if ("chng" in c.lower() and "oi" in c.lower() and "%" in c) or c.lower() == "avginoi"), None)
        ltp_pct_col = next((c for c in df_hp.columns if ("chng" in c.lower() and "ltp" in c.lower() and "%" in c) or c == "Price % Chg"), None)
        vol_col = next((c for c in df_hp.columns if "volume" in c.lower()), None)

        if oi_pct_col:
            df_hp[oi_pct_col] = pd.to_numeric(df_hp[oi_pct_col], errors="coerce").fillna(0)
            if vol_col:
                df_hp[vol_col] = pd.to_numeric(df_hp[vol_col], errors="coerce").fillna(0)

            # મિનિમમ OI % ફિલ્ટર લાગુ કરો
            df_hp = df_hp[df_hp[oi_pct_col].abs() >= min_oi_filter].copy()

            # જો Price % Change કોલમ હોય (Auto Bhavdata OR Manual CSV)
            if ltp_pct_col and df_hp[ltp_pct_col].notna().any():
                df_hp[ltp_pct_col] = pd.to_numeric(df_hp[ltp_pct_col], errors="coerce")
                df_hp["Momentum Score"] = (df_hp[oi_pct_col].abs() * 0.6) + (df_hp[ltp_pct_col].fillna(0).abs() * 0.4)

                def get_arrow_signal(row):
                    oi = row[oi_pct_col]
                    prc = row[ltp_pct_col]
                    if pd.isna(prc):
                        return "⚡ HIGH OI (Price data pending)"
                    if oi > 0 and prc > 0:
                        return "⬆️ BUY (Long Build-up)"
                    elif oi < 0 and prc > 0:
                        return "⬆️ BUY (Short Covering)"
                    elif oi > 0 and prc < 0:
                        return "⬇️ SELL (Short Build-up)"
                    elif oi < 0 and prc < 0:
                        return "⬇️ SELL (Long Unwinding)"
                    return "➡️ NEUTRAL"

                df_hp["Action"] = df_hp.apply(get_arrow_signal, axis=1)
                nifty_chg_t6 = _nifty_day_change(ddmmyyyy)
                def _row_prob_t6(row):
                    oi_v = abs(float(row[oi_pct_col]))
                    pr_v = float(row[ltp_pct_col]) if pd.notna(row[ltp_pct_col]) else 0.0
                    del_v = float(row["Delivery %"]) if "Delivery %" in row and pd.notna(row["Delivery %"]) else 0.0
                    close_str_v = None
                    if all(c in row for c in ("Close", "PDH", "PDL")) and pd.notna(row["PDH"]) and pd.notna(row["PDL"]) and row["PDH"] > row["PDL"]:
                        close_str_v = max(0.0, min(100.0, (float(row["Close"]) - float(row["PDL"])) / (float(row["PDH"]) - float(row["PDL"])) * 100.0))
                    base_score = (min(oi_v, 20.0) / 20.0) * 35.0 + (min(abs(pr_v), 5.0) / 5.0) * 25.0 + ((close_str_v if close_str_v is not None else 50.0) / 100.0) * 25.0 + (min(del_v, 60.0) / 60.0) * 15.0
                    return compute_setup_probability(
                        base_score, pr_v, close_str=close_str_v, delivery_pct=del_v, nifty_chg=nifty_chg_t6, is_sell=str(row["Action"]).startswith("⬇️ SELL")
                    )
                df_hp["Prob %"] = df_hp.apply(_row_prob_t6, axis=1)
                df_hp = df_hp.sort_values(by="Momentum Score", ascending=False)
            else:
                df_hp["Action"] = "⚡ HIGH OI (ચાર્ટ જુઓ: PDH/PDL બ્રેકઆઉટ)"
                df_hp = df_hp.sort_values(by=oi_pct_col, ascending=False)
                st.warning("નોંધ: 'Price % Change' માટે સાઇડબારમાંથી 'Download & Load Data' દબાવો (sec_bhavdata_full CSV જરૂરી છે).")

            # ફિલ્ટર લાગુ કરો
            if signal_filter == "⬆️ ફક્ત BUY":
                df_hp = df_hp[df_hp["Action"].str.startswith("⬆️ BUY")]
            elif signal_filter == "⬇️ ફક્ત SELL":
                df_hp = df_hp[df_hp["Action"].str.startswith("⬇️ SELL")]

            # Top N સિલેક્ટ કરો
            df_show = df_hp.head(top_n).copy()

            # Clean display columns in logical order
            preferred = [
                "Action", "Prob %", sym_col, oi_pct_col, ltp_pct_col,
                "Close", "Prev Close", "PDH", "PDL", "Delivery %",
                "Momentum Score", vol_col, "latestOI", "prevOI", "changeInOI"
            ]
            ordered_cols = [c for c in preferred if c and c in df_show.columns]
            # Keep unique order
            ordered_cols = list(dict.fromkeys(ordered_cols))
            if ordered_cols:
                df_show = df_show[ordered_cols]

            # Friendly header rename for Auto API column
            rename_map = {}
            if oi_pct_col == "avgInOI":
                rename_map["avgInOI"] = "OI % Chg"
            if sym_col and sym_col != "Symbol":
                rename_map[sym_col] = "Symbol"
            if rename_map:
                df_show = df_show.rename(columns=rename_map)

            def highlight_rows(row):
                action_val = str(row["Action"])
                if action_val.startswith("⬆️ BUY"):
                    return ["background-color: rgba(34, 197, 94, 0.22); font-weight: bold;" for _ in row]
                elif action_val.startswith("⬇️ SELL"):
                    return ["background-color: rgba(239, 68, 68, 0.20); font-weight: bold;" for _ in row]
                elif action_val.startswith("⚡ HIGH OI"):
                    return ["background-color: rgba(245, 158, 11, 0.22); font-weight: bold;" for _ in row]
                return ["" for _ in row]

            if not df_show.empty:
                fmt_map = {}
                for c in ("OI % Chg", "Price % Chg", "Close", "Prev Close", "PDH", "PDL", "Delivery %", "Momentum Score"):
                    if c in df_show.columns:
                        fmt_map[c] = "{:.2f}"
                if "Prob %" in df_show.columns:
                    fmt_map["Prob %"] = "{:.0f}%"
                for c in ("volume", "latestOI", "prevOI", "changeInOI"):
                    if c in df_show.columns:
                        fmt_map[c] = "{:,.0f}"

                st.dataframe(
                    df_show.style.apply(highlight_rows, axis=1).format(fmt_map, na_rep="-"),
                    width="stretch",
                    hide_index=True
                )

                # Quick summary counts
                buy_cnt = int(df_hp["Action"].str.startswith("⬆️ BUY").sum())
                sell_cnt = int(df_hp["Action"].str.startswith("⬇️ SELL").sum())
                st.caption(f"Filtered pool: ⬆️ BUY: **{buy_cnt}** | ⬇️ SELL: **{sell_cnt}** | Total matching OI ≥ {min_oi_filter}%: **{len(df_hp)}**")

                # CSV ડાઉનલોડ બટન
                st.download_button(
                    label=f"📥 Download Filtered Top {top_n} Signals (CSV)",
                    data=df_show.to_csv(index=False).encode("utf-8"),
                    file_name=f"Trade_Signals_Top_{top_n}_{ddmmyyyy}.csv",
                    mime="text/csv"
                )
            else:
                st.info("તમે પસંદ કરેલા ફિલ્ટર મુજબ કોઈ સ્ટોક મળ્યો નથી. 'Min OI %' ઓછો કરીને ટ્રાય કરો.")
        else:
            st.error("ફાઈલમાં OI % ફેરફારની કોલમ મળી નથી.")
    else:
        st.info("પહેલા સાઇડબારમાંથી 'Download & Load Data' દબાવો અથવા Spurts in OI CSV અપલોડ કરો.")

# --- TAB 7: Live Market Monitor (Free NSE Polling — Market Hours Only) ---
elif active_page == "live":
    st.subheader("📡 Live Market Monitor (Free NSE — Market Hours Only)")
    market_open, market_status = is_market_hours()
    if market_open:
        st.success(f"🟢 **{market_status}** — auto-refresh polls NSE every 2 min.")
    else:
        st.warning(f"⏸️ **{market_status}** — auto-polling is paused so no unnecessary NSE calls are made. Click **Refresh** only if you want one manual check.")

    lc1, lc2, lc3 = st.columns([2, 2, 2])
    with lc1:
        live_symbol = st.selectbox("Index Symbol", list(INDEX_DISPLAY_MAP.keys()), index=0, key="live_sym")
    with lc2:
        auto_refresh = st.checkbox(
            "Auto-refresh every 2 min (market hours only)",
            value=market_open,
            disabled=not market_open,
            key="live_auto"
        )
    with lc3:
        fetch_clicked = st.button("🔄 Refresh Live Snapshot", key="live_refresh_btn")

    def _render_live_panel(symbol: str, do_fetch: bool):
        cache_key = f"live_cache_{symbol}"
        should_fetch = do_fetch or (market_open and cache_key not in st.session_state)
        if should_fetch:
            with st.spinner(f"Fetching live NSE snapshot for {symbol}..."):
                try:
                    sess = get_nse_session()
                    idx_info = fetch_indices_and_vix_with_fallback(sess)
                    oc = fetch_option_chain_with_fallback(symbol=symbol, session=sess)
                    try:
                        pre = fetch_pre_open(symbol=symbol, session=sess)
                    except Exception:
                        pre = {"available": False, "timestamp": "", "advances": 0, "declines": 0, "unchanged": 0, "df": pd.DataFrame()}
                    bias = evaluate_live_bias(oc, idx_info)
                    # Only log intraday snapshots during actual market hours
                    save_live_snapshot(oc, vix=idx_info.get("vix"), bias=bias, only_market_hours=True)
                    st.session_state[cache_key] = {
                        "ok": True,
                        "fetched_at": now_ist().strftime("%d-%b-%Y %H:%M:%S IST"),
                        "idx_info": idx_info,
                        "oc": oc,
                        "pre": pre,
                        "bias": bias,
                    }
                except Exception as e:
                    st.session_state[cache_key] = {"ok": False, "error": str(e)}

        data = st.session_state.get(cache_key)
        if not data:
            snap_df = load_live_snapshots(symbol=symbol)
            st.info("No live NSE call was made because market is currently closed. Click **Refresh Live Snapshot** for a manual one-time check, or wait until **09:00 AM IST**.")
            if not snap_df.empty:
                st.markdown("#### Saved Snapshots From Today")
                st.dataframe(snap_df.tail(10), width="stretch", hide_index=True)
            return
        if not data.get("ok"):
            err = data.get("error", "Unknown error")
            st.error(f"Could not fetch live NSE data right now: {err}")
            return

        idx_info = data["idx_info"]
        oc = data["oc"]
        pre = data["pre"]
        bias = data["bias"]

        disp_name = INDEX_DISPLAY_MAP.get(symbol, "NIFTY 50")
        m_idx = idx_info.get("main_indices", {}).get(disp_name, {})
        day_chg = m_idx.get("pChange")

        st.caption(f"Source: **`{oc.get('source', 'NSE Live')}`** | Last fetched: `{data['fetched_at']}` | OC Timestamp: `{oc['timestamp']}` | Expiry: **`{oc['expiry']}`**")

        # Bias banner
        banner_fn = getattr(st, bias["color"], st.info)
        banner_text = f"**{bias['verdict']}** (Score: `{bias['score']:+d}`)\n\n" + "\n".join(f"- {r}" for r in bias["reasons"])
        banner_fn(banner_text)

        # Key metrics row
        m1, m2, m3, m4, m5, m6 = st.columns(6)
        m1.metric(f"{symbol} Spot", f"{oc['spot']:,.2f}" if oc["spot"] is not None else "-", delta=f"{day_chg:+.2f}%" if day_chg is not None else None)
        m2.metric("India VIX", f"{idx_info['vix']:.2f}" if idx_info.get("vix") is not None else "-", delta=f"{idx_info['vix_chg']:+.2f}%" if idx_info.get("vix_chg") is not None else None)
        m3.metric("Overall PCR", f"{oc['pcr']:.2f}" if oc["pcr"] is not None else "-")
        m4.metric("Chg-OI PCR", f"{oc['chg_pcr']:.2f}" if oc["chg_pcr"] is not None else "-")
        m5.metric("Max Pain", f"{int(oc['max_pain']):,}" if oc["max_pain"] is not None else "-")
        m6.metric("ATM Straddle", f"{oc['atm_straddle']:.2f}" if oc["atm_straddle"] is not None else "-")

        # Implied range + PDH/PDL hint from saved indices file
        range_parts = []
        if oc["atm_strike"] is not None and oc["atm_straddle"] is not None:
            lo_r = int(round(oc["atm_strike"] - oc["atm_straddle"]))
            hi_r = int(round(oc["atm_strike"] + oc["atm_straddle"]))
            range_parts.append(f"Implied Expiry Range: **`{lo_r:,}` – `{hi_r:,}`** (ATM `{oc['atm_strike']:,}` ± `{oc['atm_straddle']:.0f}`)")
        if m_idx.get("high") and m_idx.get("low"):
            range_parts.append(f"Session/Ref High (PDH): **`{float(m_idx['high']):,.2f}`** | Low (PDL): **`{float(m_idx['low']):,.2f}`**")
        if range_parts:
            st.info("  •  ".join(range_parts))

        # Top Support & Resistance walls
        w1, w2 = st.columns(2)
        with w1:
            st.markdown("#### 🔴 Top 3 Resistance (Highest CE OI)")
            st.dataframe(oc["top_resistance"], width="stretch", hide_index=True)
        with w2:
            st.markdown("#### 🟢 Top 3 Support (Highest PE OI)")
            st.dataframe(oc["top_support"], width="stretch", hide_index=True)

        # --- SENSIBULL-STYLE OI CHANGE & TOTAL OI BAR CHARTS (±5 or ±8 strikes around ATM) ---
        import altair as alt

        st.markdown(f"#### 📊 Call vs Put OI Change Bar Chart (Around ATM `{oc['atm_strike']}`)")
        oc_b1, oc_b2 = st.columns([1.5, 2.5])
        with oc_b1:
            strike_span = st.radio("Strikes Around ATM", ["±5 Strikes", "±8 Strikes"], horizontal=True, index=1, key="oc_bar_span")
        with oc_b2:
            bar_mode = st.radio("Bar View", ["Both (OI Change + Total OI)", "OI Change Only", "Total OI Only"], horizontal=True, index=0, key="oc_bar_mode")

        n_span = 5 if "5" in strike_span else 8
        df_src_oc = oc.get("df_all", oc["df_atm"]).sort_values("Strike").reset_index(drop=True)
        if oc.get("atm_strike") is not None and not df_src_oc.empty:
            c_idx = (df_src_oc["Strike"] - oc["atm_strike"]).abs().idxmin()
            df_slice = df_src_oc.iloc[max(0, c_idx - n_span):min(len(df_src_oc), c_idx + n_span + 1)].copy()
        else:
            df_slice = oc["df_atm"].copy()

        df_slice["Strike_Label"] = df_slice["Strike"].astype(int).astype(str)
        strike_order = df_slice["Strike_Label"].tolist()
        atm_lbl = str(int(oc["atm_strike"])) if oc.get("atm_strike") is not None else None

        def _make_oi_bar_chart(df_in: pd.DataFrame, pe_col: str, ce_col: str, title: str, y_title: str):
            melted = pd.concat([
                pd.DataFrame({
                    "Strike": df_in["Strike_Label"],
                    "Type": "Put (PE)",
                    "Value": df_in[pe_col],
                    "PE Chg OI": df_in["PE Chg OI"],
                    "CE Chg OI": df_in["CE Chg OI"],
                    "PE OI": df_in["PE OI"],
                    "CE OI": df_in["CE OI"],
                }),
                pd.DataFrame({
                    "Strike": df_in["Strike_Label"],
                    "Type": "Call (CE)",
                    "Value": df_in[ce_col],
                    "PE Chg OI": df_in["PE Chg OI"],
                    "CE Chg OI": df_in["CE Chg OI"],
                    "PE OI": df_in["PE OI"],
                    "CE OI": df_in["CE OI"],
                }),
            ], ignore_index=True)

            color_scale = alt.Scale(domain=["Put (PE)", "Call (CE)"], range=["#22C55E", "#EF4444"])
            bars = (
                alt.Chart(melted)
                .mark_bar(cornerRadiusTopLeft=2, cornerRadiusTopRight=2)
                .encode(
                    x=alt.X("Strike:N", sort=strike_order, title="Strike", axis=alt.Axis(labelAngle=-35)),
                    xOffset=alt.XOffset("Type:N", sort=["Put (PE)", "Call (CE)"]),
                    y=alt.Y("Value:Q", title=y_title, axis=alt.Axis(format="~s")),
                    color=alt.Color("Type:N", scale=color_scale, legend=alt.Legend(orient="top", title=None)),
                    tooltip=[
                        alt.Tooltip("Strike:N"),
                        alt.Tooltip("Type:N"),
                        alt.Tooltip("Value:Q", format=",.0f", title=y_title),
                        alt.Tooltip("PE Chg OI:Q", format="+,.0f"),
                        alt.Tooltip("CE Chg OI:Q", format="+,.0f"),
                        alt.Tooltip("PE OI:Q", format=",.0f"),
                        alt.Tooltip("CE OI:Q", format=",.0f"),
                    ],
                )
            )
            zero_line = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(strokeDash=[3, 3], opacity=0.5).encode(y="y:Q")
            layers = [bars, zero_line]
            if atm_lbl and atm_lbl in strike_order:
                atm_rule = alt.Chart(pd.DataFrame({"Strike": [atm_lbl]})).mark_rule(
                    strokeDash=[5, 4], strokeWidth=1.5, color="#3B82F6"
                ).encode(x=alt.X("Strike:N", sort=strike_order))
                layers.append(atm_rule)
            return alt.layer(*layers).properties(title=title, height=300)

        if bar_mode == "Both (OI Change + Total OI)":
            ch_l, ch_r = st.columns(2)
            with ch_l:
                st.altair_chart(
                    _make_oi_bar_chart(df_slice, "PE Chg OI", "CE Chg OI", f"Intraday OI Change ({strike_span})", "OI Change"),
                    width="stretch",
                )
            with ch_r:
                st.altair_chart(
                    _make_oi_bar_chart(df_slice, "PE OI", "CE OI", f"Total Open Interest ({strike_span})", "Total OI"),
                    width="stretch",
                )
        elif bar_mode == "OI Change Only":
            st.altair_chart(
                _make_oi_bar_chart(df_slice, "PE Chg OI", "CE Chg OI", f"Intraday OI Change ({strike_span})", "OI Change"),
                width="stretch",
            )
        else:
            st.altair_chart(
                _make_oi_bar_chart(df_slice, "PE OI", "CE OI", f"Total Open Interest ({strike_span})", "Total OI"),
                width="stretch",
            )

        # Quick OI Change summary strip (matching Sensibull bottom bar)
        slice_ce_chg = int(df_slice["CE Chg OI"].sum())
        slice_pe_chg = int(df_slice["PE Chg OI"].sum())
        net_slice = slice_pe_chg - slice_ce_chg
        s1, s2, s3, s4 = st.columns(4)
        s1.metric(f"Call OI Chg ({strike_span})", f"{slice_ce_chg:+,}")
        s2.metric(f"Put OI Chg ({strike_span})", f"{slice_pe_chg:+,}")
        s3.metric("Net (Put - Call)", f"{net_slice:+,}", delta="Bullish" if net_slice > 0 else "Bearish")
        s4.metric(f"Total Market Chg (PE vs CE)", f"{oc['total_pe_chg']:+,} vs {oc['total_ce_chg']:+,}")

        # ATM Option Chain Battleground (±5 / ±8 strikes)
        st.markdown(f"#### ⚔️ ATM Option Chain Battleground ({strike_span} around `{oc['atm_strike']}`)")
        def _highlight_oc(row):
            z = str(row.get("Zone Hint", ""))
            if z.startswith("🟢"):
                return ["background-color: rgba(34, 197, 94, 0.18);" for _ in row]
            if z.startswith("🔴"):
                return ["background-color: rgba(239, 68, 68, 0.18);" for _ in row]
            return ["" for _ in row]

        st.dataframe(
            df_slice.style.apply(_highlight_oc, axis=1).format({
                "CE OI": "{:,.0f}",
                "CE Chg OI": "{:+,.0f}",
                "CE LTP": "{:.2f}",
                "Strike": "{:,.0f}",
                "PE LTP": "{:.2f}",
                "PE Chg OI": "{:+,.0f}",
                "PE OI": "{:,.0f}",
            }),
            width="stretch",
            hide_index=True,
        )

        # Pre-Open + Sector Strength side by side
        pcol, scol = st.columns(2)
        with pcol:
            st.markdown("#### 🌅 Pre-Open Gap Hint (9:00–9:08 AM)")
            if pre.get("available"):
                st.caption(f"Advances: **{pre['advances']}** | Declines: **{pre['declines']}** | Unchanged: **{pre['unchanged']}**")
                st.dataframe(pre["df"].head(10), width="stretch", hide_index=True)
            else:
                st.info("Pre-open data is currently empty. Check between **9:00 AM and 9:15 AM** on trading days for gap & heavyweight hints.")
        with scol:
            st.markdown("#### 🏭 Sectoral Strength")
            if not idx_info["sectors_df"].empty:
                def _color_sector(val):
                    if pd.isna(val):
                        return ""
                    return "color: #16A34A; font-weight: bold;" if val > 0 else ("color: #DC2626; font-weight: bold;" if val < 0 else "")
                st.dataframe(
                    idx_info["sectors_df"].style.map(_color_sector, subset=["Change %"]).format({"Last": "{:,.2f}", "Change %": "{:+.2f}%"}),
                    width="stretch",
                    hide_index=True,
                )

        # Intraday PCR & Spot trend tracker
        snap_df = load_live_snapshots(symbol=symbol)
        if len(snap_df) >= 2:
            st.markdown("#### 📈 Intraday Snapshot Trend (PCR & Bias Shift)")
            chart_df = snap_df.set_index("time")[["pcr", "chg_pcr"]].dropna(how="all")
            if not chart_df.empty:
                st.line_chart(chart_df)
            st.dataframe(snap_df.tail(10), width="stretch", hide_index=True)
        else:
            st.caption("Intraday PCR/Spot trend chart will appear after 2+ snapshots are recorded today (saved in `nse_data/live_snapshots_DDMMYYYY.csv`).")

    if auto_refresh and market_open:
        @st.fragment(run_every=120)
        def _auto_live():
            still_open, _ = is_market_hours()
            if still_open:
                _render_live_panel(live_symbol, do_fetch=True)
            else:
                st.warning("⏸️ Market closed — auto-polling stopped.")
                _render_live_panel(live_symbol, do_fetch=False)
        _auto_live()
    else:
        _render_live_panel(live_symbol, do_fetch=fetch_clicked)

# --- TAB 8: Intraday Buying Setup (Levels, Risk Sizing, Checklist) ---
elif active_page == "intraday_buy":
    st.subheader(f"⚡ Intraday Buying Setup Plan — For Next Session (Based on {selected_date.strftime('%d-%b-%Y')})")

    # Market bias context banner from Participant OI + NIFTY close
    bias_notes = []
    if os.path.exists(part_oi_path):
        try:
            df_boi = pd.read_csv(part_oi_path, skiprows=1)
            df_boi.columns = df_boi.columns.str.strip()
            for col in ("Future Index Long", "Future Index Short"):
                df_boi[col] = pd.to_numeric(df_boi[col], errors="coerce").fillna(0)
            fii_r = df_boi[df_boi["Client Type"].astype(str).str.strip() == "FII"]
            pro_r = df_boi[df_boi["Client Type"].astype(str).str.strip() == "Pro"]
            if not fii_r.empty:
                fii_net = int(fii_r["Future Index Long"].iloc[0] - fii_r["Future Index Short"].iloc[0])
                tag = "🟢 Bullish" if fii_net > 10000 else ("🔴 Bearish" if fii_net < -10000 else "🟡 Neutral")
                bias_notes.append(f"FII Net Index Fut: **`{fii_net:,}`** ({tag})")
            if not pro_r.empty:
                pro_net = int(pro_r["Future Index Long"].iloc[0] - pro_r["Future Index Short"].iloc[0])
                bias_notes.append(f"Pro Net Index Fut: **`{pro_net:,}`**")
        except Exception:
            pass
    if os.path.exists(indices_path):
        try:
            df_bi = pd.read_csv(indices_path)
            df_bi.columns = df_bi.columns.str.strip()
            n_row = df_bi[df_bi["index"] == "NIFTY 50"]
            if not n_row.empty:
                n_last = float(n_row["last"].iloc[0])
                n_chg = float(n_row["percentChange"].iloc[0])
                n_pdh = float(n_row["high"].iloc[0]) if "high" in n_row.columns else None
                n_pdl = float(n_row["low"].iloc[0]) if "low" in n_row.columns else None
                bias_notes.append(f"NIFTY Close: **`{n_last:,.2f}`** (`{n_chg:+.2f}%`)" + (f" | PDH `{n_pdh:,.2f}` / PDL `{n_pdl:,.2f}`" if n_pdh and n_pdl else ""))
        except Exception:
            pass
    if bias_notes:
        st.info(" • ".join(bias_notes))

    if df_sp is None or not os.path.exists(bhavdata_path):
        st.warning("Need both **Spurts in OI** and **NSE Bhavdata** (`sec_bhavdata_full`) for the selected date. Click **Download & Load Data** in the sidebar.")
    else:
        # Controls row
        bc1, bc2, bc3, bc4 = st.columns(4)
        with bc1:
            setup_type = st.selectbox(
                "Setup Type",
                ["All Bullish (Long Build-up + Short Covering)", "Long Build-up Only", "Short Covering Only"],
                key="buy_setup_type",
            )
        with bc2:
            min_buy_oi = st.number_input("Min |OI % Chg|", min_value=0.0, value=3.0, step=0.5, key="buy_min_oi")
        with bc3:
            min_buy_deliv = st.number_input("Min Delivery %", min_value=0.0, max_value=100.0, value=25.0, step=5.0, key="buy_min_deliv")
        with bc4:
            max_risk_pct = st.number_input("Max SL Risk %", min_value=0.3, max_value=5.0, value=1.2, step=0.1, key="buy_max_risk")

        rc1, rc2, rc3, rc4 = st.columns(4)
        with rc1:
            capital = st.number_input("Capital (₹)", min_value=5000, value=100000, step=10000, key="buy_capital")
        with rc2:
            risk_per_trade_pct = st.number_input("Risk per Trade (%)", min_value=0.25, max_value=5.0, value=1.0, step=0.25, key="buy_risk_pct")
        with rc3:
            min_close_str = st.slider("Min Close Strength %", 0, 100, 50, 5, key="buy_close_str")
        with rc4:
            buy_top_n = st.radio("Top Setups", [5, 10, 15], horizontal=True, key="buy_top_n")

        max_loss_rs = capital * (risk_per_trade_pct / 100.0)
        st.caption(f"Risk Budget per trade: **₹{max_loss_rs:,.0f}** ({risk_per_trade_pct:.2f}% of ₹{capital:,.0f}) | Trigger: **Above PDH + VWAP** | Targets: **T1 = 1:1.5**, **T2 = 1:2.5**")

        # Build bullish setups dataframe
        df_buy = enrich_with_prices(df_sp)
        sym_col = next((c for c in df_buy.columns if c.lower() == "symbol"), None)
        oi_col = next((c for c in df_buy.columns if ("chng" in c.lower() and "oi" in c.lower() and "%" in c) or c.lower() == "avginoi"), None)

        if sym_col and oi_col and "Price % Chg" in df_buy.columns:
            # Pure F&O EQ stocks only
            df_buy[sym_col] = df_buy[sym_col].astype(str).str.strip().str.upper()
            df_buy = df_buy[~df_buy[sym_col].isin(INDEX_SYMBOLS)].copy()

            for c in (oi_col, "Price % Chg", "Close", "Prev Close", "PDH", "PDL", "Delivery %"):
                if c in df_buy.columns:
                    df_buy[c] = pd.to_numeric(df_buy[c], errors="coerce")

            df_buy = df_buy.dropna(subset=[oi_col, "Price % Chg", "Close", "PDH", "PDL"]).copy()

            # Keep bullish price movers only (Price % Chg > 0)
            df_buy = df_buy[df_buy["Price % Chg"] > 0].copy()

            def _buy_kind(row):
                if row[oi_col] > 0:
                    return "Long Build-up"
                elif row[oi_col] < 0:
                    return "Short Covering"
                return "Neutral"

            df_buy["Setup"] = df_buy.apply(_buy_kind, axis=1)
            if setup_type == "Long Build-up Only":
                df_buy = df_buy[df_buy["Setup"] == "Long Build-up"]
            elif setup_type == "Short Covering Only":
                df_buy = df_buy[df_buy["Setup"] == "Short Covering"]
            else:
                df_buy = df_buy[df_buy["Setup"].isin(["Long Build-up", "Short Covering"])]

            # Close Strength % = where close finished in day's High-Low range (100% = closed at high)
            day_range = (df_buy["PDH"] - df_buy["PDL"]).replace(0, float("nan"))
            df_buy["Close Str %"] = (((df_buy["Close"] - df_buy["PDL"]) / day_range) * 100).clip(0, 100).round(1)
            df_buy["Delivery %"] = df_buy["Delivery %"].fillna(0)

            # Apply user filters
            df_buy = df_buy[
                (df_buy[oi_col].abs() >= min_buy_oi) &
                (df_buy["Delivery %"] >= min_buy_deliv) &
                (df_buy["Close Str %"] >= min_close_str)
            ].copy()

            if df_buy.empty:
                st.info("No F&O BUY setups matched these filters. Try lowering **Min |OI % Chg|**, **Min Delivery %**, or **Min Close Strength %**.")
            else:
                # Setup Quality Score (0–100)
                oi_pts = (df_buy[oi_col].abs().clip(0, 20) / 20.0) * 35.0
                prc_pts = (df_buy["Price % Chg"].clip(0, 5) / 5.0) * 25.0
                cls_pts = (df_buy["Close Str %"].fillna(0) / 100.0) * 25.0
                del_pts = (df_buy["Delivery %"].clip(0, 60) / 60.0) * 15.0
                df_buy["Buy Score"] = (oi_pts + prc_pts + cls_pts + del_pts).round(1)
                nifty_chg_t8 = _nifty_day_change(ddmmyyyy)
                df_buy["Prob %"] = df_buy.apply(
                    lambda r: compute_setup_probability(
                        r["Buy Score"], r["Price % Chg"], r["Close Str %"], r["Delivery %"], nifty_chg=nifty_chg_t8, is_sell=False
                    ),
                    axis=1,
                )

                def _grade(prob_val):
                    if prob_val >= 68:
                        return "🔥 A+ Setup"
                    if prob_val >= 58:
                        return "✅ Strong"
                    return "🟡 Watchlist"

                df_buy["Grade"] = df_buy["Prob %"].apply(_grade)

                # Trade levels: Trigger just above PDH; SL capped at max_risk_pct below Trigger (or tighter day low/mid)
                df_buy["Trigger (PDH+)"] = (df_buy["PDH"] * 1.0005).round(2)
                raw_sl_dist = (df_buy["Trigger (PDH+)"] - df_buy["PDL"]) * 0.5
                max_sl_dist = df_buy["Trigger (PDH+)"] * (max_risk_pct / 100.0)
                sl_dist = raw_sl_dist.combine(max_sl_dist, min).clip(lower=0.05)

                df_buy["SL"] = (df_buy["Trigger (PDH+)"] - sl_dist).round(2)
                df_buy["Risk/Sh"] = (df_buy["Trigger (PDH+)"] - df_buy["SL"]).round(2)
                df_buy["T1 (1:1.5)"] = (df_buy["Trigger (PDH+)"] + df_buy["Risk/Sh"] * 1.5).round(2)
                df_buy["T2 (1:2.5)"] = (df_buy["Trigger (PDH+)"] + df_buy["Risk/Sh"] * 2.5).round(2)
                df_buy["SL %"] = (df_buy["Risk/Sh"] / df_buy["Trigger (PDH+)"] * 100).round(2)
                df_buy["Qty (Risk)"] = (max_loss_rs / df_buy["Risk/Sh"]).fillna(0).astype(int)
                df_buy["Note"] = df_buy["Price % Chg"].apply(
                    lambda p: "⚠️ Extended (+5%+), wait pullback" if p >= 5.0 else "Breakout/VWAP ready"
                )

                df_buy = df_buy.sort_values(by=["Prob %", "Buy Score", oi_col], ascending=False).head(buy_top_n).copy()

                out_cols = [
                    "Grade", "Prob %", "Buy Score", sym_col, "Setup", oi_col, "Price % Chg",
                    "Close", "Close Str %", "Delivery %",
                    "Trigger (PDH+)", "SL", "SL %", "T1 (1:1.5)", "T2 (1:2.5)",
                    "Qty (Risk)", "Note"
                ]
                df_out = df_buy[out_cols].rename(columns={sym_col: "Symbol", oi_col: "OI % Chg"})

                # Summary KPIs
                k1, k2, k3, k4 = st.columns(4)
                k1.metric("BUY Setups Found", len(df_out))
                k2.metric("🔥 A+ Setups (≥68%)", int((df_out["Prob %"] >= 68).sum()))
                k3.metric("Top Pick", f"{df_out.iloc[0]['Symbol']} ({int(df_out.iloc[0]['Prob %'])}%)")
                k4.metric("Max Risk / Trade", f"₹{max_loss_rs:,.0f}")

                def _style_buy(row):
                    g = str(row["Grade"])
                    if g.startswith("🔥"):
                        return ["background-color: rgba(34, 197, 94, 0.24); font-weight: bold;" for _ in row]
                    if g.startswith("✅"):
                        return ["background-color: rgba(0, 150, 0, 0.14);" for _ in row]
                    return ["" for _ in row]

                st.dataframe(
                    df_out.style.apply(_style_buy, axis=1).format({
                        "Prob %": "{:.0f}%",
                        "Buy Score": "{:.1f}",
                        "OI % Chg": "{:+.2f}",
                        "Price % Chg": "{:+.2f}",
                        "Close": "{:,.2f}",
                        "Close Str %": "{:.1f}%",
                        "Delivery %": "{:.2f}%",
                        "Trigger (PDH+)": "{:,.2f}",
                        "SL": "{:,.2f}",
                        "SL %": "{:.2f}%",
                        "T1 (1:1.5)": "{:,.2f}",
                        "T2 (1:2.5)": "{:,.2f}",
                        "Qty (Risk)": "{:,}",
                    }),
                    width="stretch",
                    hide_index=True,
                )
                st.caption("ℹ️ **`Prob %`** is a confluence-based estimate (`35%–82%`) from `Buy Score`, `Delivery %`, `Close Strength`, overextension penalty (`≥5%` move), and `NIFTY` day trend — not a guaranteed win rate.")

                # TradingView watchlist string + CSV download + Telegram + Google Sheet
                tv_list = ",".join(f"NSE:{s}" for s in df_out["Symbol"].tolist())
                dl_col, tg_col, gs_col, tv_col = st.columns([1, 1, 1, 2])
                with dl_col:
                    st.download_button(
                        "📥 Download BUY Setups (CSV)",
                        df_out.to_csv(index=False).encode("utf-8"),
                        f"Intraday_BUY_Setups_{ddmmyyyy}.csv",
                        "text/csv",
                    )
                with tg_col:
                    if st.button("📲 Send BUY Setups to Telegram", key="buy_send_tg"):
                        msg = format_buy_setups_telegram(df_out, ddmmyyyy, max_loss_rs=max_loss_rs)
                        tg_status = send_telegram_message(msg)
                        if "મોકલાઈ ગયો" in tg_status:
                            st.success(f"✅ {tg_status}")
                        else:
                            st.error(tg_status)
                with gs_col:
                    if st.button("📊 Sync to Google Sheet", key="buy_sync_gs"):
                        try:
                            res_gs = sync_intraday_buy_to_gsheet(df_out, date_label=selected_date.strftime("%d-%m-%Y"))
                            if "Synced" in res_gs:
                                st.success(res_gs)
                            else:
                                st.warning(res_gs)
                        except Exception as ge:
                            st.error(f"Google Sheet error: {ge}")
                with tv_col:
                    st.caption("TradingView Watchlist (click copy icon)")
                    st.code(tv_list, language=None)

                # Live Breakout / VWAP Trigger Status (Market Hours Only)
                st.markdown("#### 📡 Live Trigger Status (VWAP + PDH Breakout Alerts)")
                live_open_b, live_msg_b = is_market_hours()
                lt1, lt2 = st.columns([2, 2])
                with lt1:
                    tg_auto_buy = st.checkbox(
                        "Send Telegram once per new setup",
                        value=True,
                        key="buy_tg_auto",
                    )
                with lt2:
                    check_triggers_btn = st.button(
                        "🔄 Check Live Triggers & VWAP",
                        key="buy_check_triggers",
                        disabled=not live_open_b,
                    )
                if not live_open_b:
                    st.caption(f"⏸️ {live_msg_b} — live trigger polling is paused outside market hours. For continuous 2-min alerts, run: `python nse_live_monitor.py --telegram`")
                elif check_triggers_btn:
                    with st.spinner("Checking live 5m prices & VWAP..."):
                        df_trig, trig_events = check_live_buy_triggers(
                            df_out,
                            send_telegram=tg_auto_buy,
                            only_market_hours=True,
                        )
                        if not df_trig.empty:
                            st.dataframe(df_trig, width="stretch", hide_index=True)
                        for ev in trig_events:
                            st.success(ev)

                # Quick Index BUY levels card
                if os.path.exists(indices_path):
                    df_idx_b = pd.read_csv(indices_path)
                    df_idx_b.columns = df_idx_b.columns.str.strip()
                    idx_rows = []
                    for disp, short in [("NIFTY 50", "NIFTY"), ("NIFTY BANK", "BANKNIFTY"), ("NIFTY MIDCAP SELECT", "MIDCPNIFTY")]:
                        rr = df_idx_b[df_idx_b["index"] == disp]
                        if not rr.empty and {"high", "low", "last"}.issubset(rr.columns):
                            hi = float(rr["high"].iloc[0])
                            lo = float(rr["low"].iloc[0])
                            lt = float(rr["last"].iloc[0])
                            pc = float(rr["percentChange"].iloc[0])
                            idx_rows.append({
                                "Index": short,
                                "Close": round(lt, 2),
                                "Chg %": round(pc, 2),
                                "Breakout BUY Above (PDH)": round(hi, 2),
                                "Reversal BUY Watch (PDL)": round(lo, 2),
                            })
                    if idx_rows:
                        st.markdown("#### 📊 Index Intraday BUY Zones (Breakout vs Reversal)")
                        st.dataframe(pd.DataFrame(idx_rows), width="stretch", hide_index=True)

                # Execution checklist
                with st.expander("📋 Intraday Buying Execution Rules (9:15 AM – 3:15 PM)", expanded=True):
                    st.markdown(
                        """
1. **9:15 – 9:30 AM — Do NOT chase the opening spike.** Wait for the first 15m candle to settle.
2. **Confirm Market & Sector:** Check **Tab 7 (Live Market Monitor)**. Take full size only when NIFTY Bias is **Bullish/Neutral** and the stock's sector is green; cut size in half if counter-trend.
3. **Breakout Entry:** Enter **ONLY** when a **5m candle closes above `Trigger (PDH+)`** **AND** price holds **above VWAP**.
4. **Gap-Up Rule:** If the stock opens **> 1.5% above PDH**, do **not** buy at the high — wait for a pullback to **PDH / VWAP** with a bullish rejection wick.
5. **Profit Booking & Flip Guard:**
   - Hard stop loss strictly at **`SL`** (exact `Qty (Risk)` caps max loss to your ₹ budget).
   - Book **50%** at **`T1 (1:1.5)`**, shift SL to **entry (cost)**, trail the rest below each **5m higher-low** toward **`T2 (1:2.5)`**.
   - Avoid fresh intraday entries after **2:15 PM**; square off before **3:15 PM**.
                        """
                    )
        else:
            st.error("Missing required columns (`symbol`, `avgInOI`, or `Price % Chg`).")

# --- TAB 9: BTST / STBT (3:15 PM Options Scanner) ---
elif active_page == "btst":
    st.subheader("🌙 BTST / STBT Options Scanner — 3:15 PM Pre-Close Strategy")
    open_bt, status_bt = is_market_hours()
    c_bt1, c_bt2, c_bt3 = st.columns([2, 2, 2])
    with c_bt1:
        bt_min_oi = st.number_input("Min |OI % Chg|", min_value=0.0, value=4.0, step=0.5, key="bt_min_oi")
    with c_bt2:
        bt_top_n = st.radio("Top Setups Each Side", [5, 10], horizontal=True, key="bt_top_n")
    with c_bt3:
        live_bt_btn = st.button("🔄 Run Live 3:15 PM Scan (5m + VWAP)", disabled=not open_bt, key="bt_live_btn")

    if not open_bt:
        st.caption(f"⏸️ {status_bt} — showing zero-API-call EOD preview for **`{ddmmyyyy}`**. Live 3:15 PM scan runs automatically Mon–Fri **15:12–15:25 IST** via `run_live_alerts.bat`.")

    if live_bt_btn and open_bt:
        with st.spinner("Scanning top F&O OI-spurt stocks with live 5m VWAP..."):
            df_btst, df_stbt, meta = build_btst_stbt_live(top_n=bt_top_n)
            bt_label = f"Live {meta.get('time', '15:15')}"
            bt_vix = meta.get("vix")
            bt_nchg = meta.get("nifty_chg")
            st.session_state["btst_cache"] = (df_btst, df_stbt, bt_label, bt_vix, bt_nchg)
    else:
        df_btst, df_stbt, bt_src, bt_vix = build_btst_stbt_eod(date_str=ddmmyyyy, min_oi_pct=bt_min_oi, top_n=bt_top_n)
        bt_label = f"EOD {bt_src or ddmmyyyy}"
        bt_nchg = _nifty_day_change(ddmmyyyy)

    if live_bt_btn is False and "btst_cache" in st.session_state and open_bt:
        df_btst, df_stbt, bt_label, bt_vix, bt_nchg = st.session_state["btst_cache"]

    # Market & VIX Regime strip
    mk1, mk2, mk3, mk4 = st.columns(4)
    mk1.metric("Scan Mode", bt_label)
    mk2.metric("India VIX", f"{bt_vix:.2f}" if bt_vix is not None else "-")
    mk3.metric("NIFTY Chg %", f"{bt_nchg:+.2f}%" if bt_nchg is not None else "-")
    vix_regime = "Low/Normal (Buy or Spread)" if (bt_vix is not None and bt_vix < 18) else ("High VIX (Prefer Spread!)" if bt_vix is not None else "Check VIX")
    mk4.metric("Option Regime", vix_regime)

    col_bt, col_st = st.columns(2)
    bt_cols_order = ["Prob %", "Symbol", "Setup", "OI % Chg", "Price % Chg", "Close", "VWAP (Avg)", "Close Str %", "Option Play", "Risk Note"]

    def _style_btst(row):
        return ["background-color: rgba(0, 180, 0, 0.20);" for _ in row]

    def _style_stbt(row):
        return ["background-color: rgba(220, 0, 0, 0.20);" for _ in row]

    fmt_bt = {
        "Prob %": "{:.0f}%",
        "OI % Chg": "{:+.2f}",
        "Price % Chg": "{:+.2f}",
        "Close": "{:,.2f}",
        "VWAP (Avg)": "{:,.2f}",
        "Close Str %": "{:.1f}%",
    }

    with col_bt:
        st.markdown("### 🟢 Top BTST Setups (Bullish Overnight)")
        if not df_btst.empty:
            show_b = df_btst[[c for c in bt_cols_order if c in df_btst.columns]]
            st.dataframe(show_b.style.apply(_style_btst, axis=1).format(fmt_bt), width="stretch", hide_index=True)
        else:
            st.info("No strong BTST setups matched (need ≥75% close near high, above VWAP/Avg, positive move).")

    with col_st:
        st.markdown("### 🔴 Top STBT Setups (Bearish Overnight)")
        if not df_stbt.empty:
            show_s = df_stbt[[c for c in bt_cols_order if c in df_stbt.columns]]
            st.dataframe(show_s.style.apply(_style_stbt, axis=1).format(fmt_bt), width="stretch", hide_index=True)
        else:
            st.info("No strong STBT setups matched (need ≤25% close near low, below VWAP/Avg, negative move).")

    b_tg_col, b_gs_col = st.columns(2)
    with b_tg_col:
        if st.button("📲 Send BTST / STBT Plan to Telegram", key="bt_send_tg"):
            bt_msg = format_btst_stbt_telegram(df_btst, df_stbt, label=bt_label, vix=bt_vix, nifty_chg=bt_nchg)
            res = send_telegram_message(bt_msg)
            if "મોકલાઈ ગયો" in res:
                st.success(f"✅ {res}")
            else:
                st.error(res)
    with b_gs_col:
        if st.button("📊 Sync BTST / STBT to Google Sheet", key="bt_sync_gs"):
            try:
                res_gs = sync_btst_stbt_to_gsheet(
                    df_btst, df_stbt,
                    date_label=selected_date.strftime("%d-%m-%Y"),
                    mode_label=bt_label,
                    vix=bt_vix,
                    nifty_chg=bt_nchg,
                )
                if "Synced" in res_gs:
                    st.success(res_gs)
                else:
                    st.warning(res_gs)
            except Exception as ge:
                st.error(f"Google Sheet error: {ge}")

    with st.expander("📘 Option Buying vs Selling & BTST/STBT Risk Rules", expanded=True):
        st.markdown(
            """
| Feature | Option Buying (BTST / STBT) | Option Selling / Credit Spread |
| :--- | :--- | :--- |
| **Best When** | **Low/Normal VIX (< 18)** + strong close near high/low + breakout momentum | **High VIX (≥ 18)** or sideways/range-bound market near OI wall |
| **Strike Choice** | **ATM or 1-strike ITM** (`0.55–0.70` Delta) — avoid cheap far OTM lottery strikes! | **Credit Spread** (sell ATM/near OTM + buy protective hedge) — caps overnight gap loss! |
| **Overnight Enemy** | **Theta decay** + flat open + IV crush | **Sudden gap against you** (NEVER sell naked options overnight!) |
| **Exit Window** | **09:15 – 09:45 AM** next morning (book gap move fast; don't turn BTST into hope!) | Trail or close at **50–70% of max credit** or if spot breaches short strike |

**Golden 3:15 PM Entry Checklist:**
1. Enter only between **3:12 – 3:25 PM IST** when day trend & close strength are confirmed (`≥ 75%` for BTST, `≤ 25%` for STBT).
2. Confirm **price is above VWAP** (BTST) or **below VWAP** (STBT) and **matches NIFTY bias** (check Tab 7).
3. Avoid BTST/STBT right before **major events** (RBI policy, earnings, Fed/CPI) or if **India VIX spikes sharply**.
4. Keep **overnight position size smaller** (max **0.5%–1% risk**) — spreads dramatically reduce gap & theta pain compared to naked options.
            """
        )

# --- TAB 10: Historical Backtest & Overbought/Oversold (RSI-14) Validator ---
elif active_page == "backtest":
    st.subheader("📈 Historical Backtest & Overbought / Oversold Check (Official NSE Archives)")
    st.caption("Uses cached official NSE `sec_bhavdata_full` + F&O `BhavCopy` (`STF` Futures OI) — zero lookahead bias, pessimistic SL-first intraday fill.")

    bt_c1, bt_c2, bt_c3, bt_c4 = st.columns([2, 1, 1, 1])
    with bt_c1:
        sync_days = st.slider("History trading days to sync", 20, 90, 35, 5, key="hist_sync_days")
    with bt_c2:
        bt_oi = st.number_input("Min |OI %|", 1.0, 20.0, 4.0, 0.5, key="bt_oi")
    with bt_c3:
        bt_ob = st.number_input("Overbought RSI ≥", 60, 85, 70, 1, key="bt_ob")
    with bt_c4:
        bt_os = st.number_input("Oversold RSI ≤", 15, 40, 30, 1, key="bt_os")

    if st.button("🔄 Sync Latest History From NSE Archives", key="bt_sync_btn"):
        with st.spinner(f"Caching last {sync_days} trading days from NSE archives..."):
            synced = sync_nse_history(days_back_trading=sync_days, verbose=False)
        st.success(f"Cached {len(synced)} trading days.")

    panel_bt = load_cached_panel()
    if panel_bt.empty:
        st.info("No cached NSE history found yet. Click **Sync Latest History From NSE Archives** above.")
    else:
        bt_res = run_backtests(
            panel_bt,
            min_oi_pct=bt_oi,
            rsi_overbought=float(bt_ob),
            rsi_oversold=float(bt_os),
        )
        st.info(f"Backtest Window: **`{bt_res['date_from']}` → `{bt_res['date_to']}`** (`{bt_res['sessions']}` trading sessions, latest RSI date: **`{bt_res['latest_date']}`**)")

        def _style_pf(row):
            pf = float(row.get("Profit Factor", 0))
            wr = float(row.get("Win %", 0))
            if pf >= 1.3 and wr >= 50:
                return ["background-color: rgba(34, 197, 94, 0.22);" for _ in row]
            if pf > 0 and pf < 1.0:
                return ["background-color: rgba(239, 68, 68, 0.20);" for _ in row]
            return ["" for _ in row]

        st.markdown("#### 🧪 Backtest Summary (All vs RSI-Filtered vs Overbought/Oversold)")
        st.dataframe(
            bt_res["summary_df"].style.apply(_style_pf, axis=1).format({
                "Trades": "{:,}",
                "Win %": "{:.1f}%",
                "Avg %": "{:+.3f}%",
                "Profit Factor": "{:.2f}",
                "Sum %": "{:+.2f}%",
            }),
            width="stretch",
            hide_index=True,
        )

        # RSI Overbought / Oversold health check for latest date
        st.markdown(f"#### 🩺 Latest Overbought / Oversold Health Check (`{bt_res['latest_date']}`)")
        health_filter = st.radio(
            "Filter Health",
            ["All F&O Stocks", "⚠️ OVERBOUGHT", "⚠️ OVERSOLD", "✅ HEALTHY"],
            horizontal=True,
            key="bt_health_filter",
        )
        lh = bt_res["latest_health"].copy()
        if health_filter != "All F&O Stocks":
            lh = lh[lh["Health"] == health_filter]
        lh = lh.sort_values("RSI14", ascending=False)
        st.dataframe(
            lh.style.format({
                "CLOSE_PRICE": "{:,.2f}",
                "Price_Chg_Pct": "{:+.2f}%",
                "OI_Chg_Pct": "{:+.2f}%",
                "DELIV_PER": "{:.2f}%",
                "Close_Str_Pct": "{:.1f}%",
                "RSI14": "{:.1f}",
                "EMA20": "{:,.2f}",
                "vs_EMA20_Pct": "{:+.2f}%",
                "Ret_5d_Pct": "{:+.2f}%",
            }, na_rep="-"),
            width="stretch",
            hide_index=True,
        )

        # Raw recent trade logs
        with st.expander("📄 Recent Backtest Trades (BTST / STBT / Intraday BUY)"):
            t_pick = st.selectbox("Strategy Log", ["BTST", "STBT", "Intraday BUY PDH+"], key="bt_log_pick")
            if t_pick == "BTST":
                st.dataframe(bt_res["btst_trades"][["Date", "SYMBOL", "CLOSE_PRICE", "Price_Chg_Pct", "OI_Chg_Pct", "RSI14", "Next_Open_Ret_%", "Next_Close_Ret_%"]].head(50), width="stretch", hide_index=True)
            elif t_pick == "STBT":
                st.dataframe(bt_res["stbt_trades"][["Date", "SYMBOL", "CLOSE_PRICE", "Price_Chg_Pct", "OI_Chg_Pct", "RSI14", "Next_Open_Ret_%", "Next_Close_Ret_%"]].head(50), width="stretch", hide_index=True)
            else:
                if not bt_res["buy_trades"].empty:
                    st.dataframe(bt_res["buy_trades"].head(50), width="stretch", hide_index=True)
                else:
                    st.info("No intraday BUY trades in window.")

# --- PAPER TRADE & GENERAL REPORT ---
elif active_page == "paper_trades":
    st.subheader("📝 Automated Paper Trading & General Report (BTST/STBT • Intraday • Positional)")
    st.caption("Automatically logs trade suggestions across BTST/STBT, Intraday BUY, and Positional (Swing) setups with SL, Targets, Trade Time, and Comments, and tracks P&L.")

    c_ctrl1, c_ctrl2, c_ctrl3, c_ctrl4 = st.columns([2, 1.5, 1.5, 2])
    pt_cats = c_ctrl1.multiselect(
        "Auto-Log Categories",
        ["BTST/STBT", "Intraday", "Positional"],
        default=["BTST/STBT", "Intraday", "Positional"],
        key="pt_cats",
    )
    pt_top_n = c_ctrl2.number_input("Top N per Category", min_value=1, max_value=15, value=5, step=1, key="pt_topn")
    pt_live_eval = c_ctrl3.checkbox("Use Live Quotes", value=False, key="pt_live_eval")
    pt_note = c_ctrl4.text_input("Optional Trade Comment", placeholder="e.g. Nifty bullish day", key="pt_note")

    # Auto-log & evaluate once per selected_date automatically
    auto_key = f"pt_auto_{ddmmyyyy}"
    if not st.session_state.get(auto_key):
        st.session_state[auto_key] = True
        try:
            auto_log_paper_trades(date_str=ddmmyyyy, categories=tuple(pt_cats or ("BTST/STBT", "Intraday", "Positional")), top_n=int(pt_top_n), custom_comment=pt_note)
            evaluate_paper_trades(use_live_quotes=False)
        except Exception:
            pass

    if st.button("🔄 Auto-Log Setups & Evaluate P&L Now", type="primary", key="pt_run_btn"):
        with st.spinner("Logging new setups & evaluating open trades..."):
            _, added_cnt = auto_log_paper_trades(
                date_str=ddmmyyyy,
                categories=tuple(pt_cats or ("BTST/STBT", "Intraday", "Positional")),
                top_n=int(pt_top_n),
                custom_comment=pt_note,
            )
            _, eval_cnt = evaluate_paper_trades(use_live_quotes=pt_live_eval)
        st.success(f"Auto-logged {added_cnt} new trade(s) and updated {eval_cnt} closed trade(s).")

    df_pt = load_paper_trades()
    df_rep = build_general_report(df_pt)

    if not df_rep.empty:
        ov = df_rep.iloc[0]
        k1, k2, k3, k4, k5 = st.columns(5)
        k1.metric("Total Trades", int(ov["Total Trades"]), f"{int(ov['Open'])} Open / {int(ov['Closed'])} Closed")
        k2.metric("Win Rate", f"{ov['Win Rate %']}%", f"{int(ov['Wins'])}W / {int(ov['Losses'])}L")
        k3.metric("Total P&L", f"₹{ov['Total P&L (Rs)']:+,.2f}", f"Avg {ov['Avg Return %']:+.2f}%")
        k4.metric("Profit Factor", f"{ov['Profit Factor']}")
        k5.metric("Best Trade", str(ov["Best Trade"]), f"Worst: {ov['Worst Trade']}")

        st.markdown("### 📊 General Report (By Strategy)")
        st.dataframe(
            df_rep.style.format({
                "Win Rate %": "{:.1f}%",
                "Total P&L (Rs)": "{:+,.2f}",
                "Avg Return %": "{:+.2f}%",
                "Profit Factor": "{:.2f}",
            }, na_rep="-"),
            width="stretch",
            hide_index=True,
        )
    else:
        st.info("No paper trades logged yet. Make sure EOD data is loaded for the selected date and click 'Auto-Log Setups & Evaluate P&L Now'.")

    if not df_pt.empty:
        st.markdown("### 📋 Paper Trade Ledger (Editable SL / Target / Comment)")
        f1, f2 = st.columns(2)
        cat_filter = f1.multiselect("Filter Category", ["BTST/STBT", "Intraday", "Positional"], default=["BTST/STBT", "Intraday", "Positional"], key="pt_f_cat")
        stat_filter = f2.multiselect("Filter Status", sorted(df_pt["Status"].unique().tolist()), default=sorted(df_pt["Status"].unique().tolist()), key="pt_f_stat")

        view_df = df_pt[df_pt["Category"].isin(cat_filter) & df_pt["Status"].isin(stat_filter)].copy()
        edited_df = st.data_editor(
            view_df,
            width="stretch",
            hide_index=True,
            disabled=["Trade ID", "Signal Date", "Entry Time", "Category", "Side", "Symbol", "Setup", "Prob %", "Entry Price", "Qty", "P&L (Rs)", "P&L (%)"],
            key="pt_editor",
        )

        b_save, b_rep_csv, b_log_csv, b_tg, b_gs = st.columns(5)
        if b_save.button("💾 Save Edits / Comments", key="pt_save_edits"):
            full_df = load_paper_trades()
            edited_map = edited_df.set_index("Trade ID")
            for idx, r in full_df.iterrows():
                tid = r["Trade ID"]
                if tid in edited_map.index:
                    er = edited_map.loc[tid]
                    for col in ("SL", "Target 1", "Target 2", "Status", "Exit Date", "Exit Time", "Exit Price", "Comment"):
                        full_df.at[idx, col] = er[col]
                    entry = float(full_df.at[idx, "Entry Price"]) if pd.notna(full_df.at[idx, "Entry Price"]) else 0.0
                    exit_p = float(full_df.at[idx, "Exit Price"]) if pd.notna(full_df.at[idx, "Exit Price"]) else entry
                    qty = float(full_df.at[idx, "Qty"]) if pd.notna(full_df.at[idx, "Qty"]) else 1.0
                    is_short = str(full_df.at[idx, "Side"]).upper() in ("SELL", "STBT")
                    if entry > 0:
                        pnl_pct = ((entry - exit_p) / entry * 100.0) if is_short else ((exit_p - entry) / entry * 100.0)
                        pnl_rs = ((entry - exit_p) * qty) if is_short else ((exit_p - entry) * qty)
                        full_df.at[idx, "P&L (Rs)"] = round(pnl_rs, 2)
                        full_df.at[idx, "P&L (%)"] = round(pnl_pct, 2)
            save_paper_trades(full_df)
            st.success("Saved SL / Target / Comment updates!")
            st.rerun()

        b_rep_csv.download_button(
            "📥 General Report (CSV)",
            df_rep.to_csv(index=False).encode("utf-8"),
            f"Paper_General_Report_{ddmmyyyy}.csv",
            "text/csv",
            key="pt_dl_rep",
        )
        b_log_csv.download_button(
            "📥 All Trades (CSV)",
            df_pt.to_csv(index=False).encode("utf-8"),
            f"Paper_Trades_Ledger_{ddmmyyyy}.csv",
            "text/csv",
            key="pt_dl_log",
        )
        if b_tg.button("📱 Send Report to Telegram", key="pt_tg_btn"):
            msg = format_general_report_telegram(df_pt, df_rep)
            res = send_telegram_message(msg)
            st.success(res) if "મોકલાઈ" in res else st.error(res)
        if b_gs.button("📊 Sync to Google Sheet", key="pt_gs_btn"):
            res = sync_paper_trades_to_gsheet(df_pt, df_rep)
            st.success(res) if "Synced" in res else st.warning(res)