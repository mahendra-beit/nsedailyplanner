import os
from datetime import datetime, timedelta, timezone
import pandas as pd

from nse_downloader import DATA_DIR
from nse_live_monitor import build_btst_stbt_eod, build_buy_watchlist, fetch_live_quote_vwap
from gsheets_sync import format_dd_mm_yyyy

IST = timezone(timedelta(hours=5, minutes=30))
PAPER_TRADES_PATH = os.path.join(DATA_DIR, "paper_trades.csv")

TRADE_COLUMNS = [
    "Trade ID",
    "Signal Date",
    "Entry Time",
    "Category",
    "Side",
    "Symbol",
    "Setup",
    "Prob %",
    "Entry Price",
    "SL",
    "Target 1",
    "Target 2",
    "Qty",
    "Status",
    "Exit Date",
    "Exit Time",
    "Exit Price",
    "P&L (Rs)",
    "P&L (%)",
    "Comment",
]


def _now_ist() -> datetime:
    return datetime.now(IST)


def load_paper_trades() -> pd.DataFrame:
    if not os.path.exists(PAPER_TRADES_PATH):
        return pd.DataFrame(columns=TRADE_COLUMNS)
    try:
        df = pd.read_csv(PAPER_TRADES_PATH)
        for col in TRADE_COLUMNS:
            if col not in df.columns:
                df[col] = ""
        df = df[TRADE_COLUMNS].copy()
        for num_col in ("Prob %", "Entry Price", "SL", "Target 1", "Target 2", "Qty", "Exit Price", "P&L (Rs)", "P&L (%)"):
            df[num_col] = pd.to_numeric(df[num_col], errors="coerce")
        for str_col in ("Trade ID", "Signal Date", "Entry Time", "Category", "Side", "Symbol", "Setup", "Status", "Exit Date", "Exit Time", "Comment"):
            df[str_col] = df[str_col].fillna("").astype(str)
        return df
    except Exception:
        return pd.DataFrame(columns=TRADE_COLUMNS)


def save_paper_trades(df: pd.DataFrame) -> str:
    os.makedirs(DATA_DIR, exist_ok=True)
    out = df.copy()
    for col in TRADE_COLUMNS:
        if col not in out.columns:
            out[col] = ""
    out = out[TRADE_COLUMNS]
    out.to_csv(PAPER_TRADES_PATH, index=False)
    return PAPER_TRADES_PATH


def _build_positional_setups(date_str: str, top_n: int = 5, min_deliv: float = 50.0) -> pd.DataFrame:
    """Build Positional (Swing) setups from high-delivery + OI/price momentum."""
    bh_path = os.path.join(DATA_DIR, f"sec_bhavdata_full_{date_str}.csv")
    sp_path = os.path.join(DATA_DIR, f"Spurts-in-OI-auto-{date_str}.csv")
    if not os.path.exists(bh_path):
        return pd.DataFrame()

    df_b = pd.read_csv(bh_path)
    df_b.columns = df_b.columns.str.strip()
    df_b["SYMBOL"] = df_b["SYMBOL"].astype(str).str.strip().str.upper()
    df_b["SERIES"] = df_b["SERIES"].astype(str).str.strip().str.upper()
    df_b = df_b[df_b["SERIES"] == "EQ"].copy()
    for col in ("PREV_CLOSE", "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE", "TTL_TRD_QNTY", "DELIV_PER"):
        df_b[col] = pd.to_numeric(df_b[col], errors="coerce")

    df_b = df_b[
        (df_b["DELIV_PER"] >= min_deliv)
        & (df_b["TTL_TRD_QNTY"] >= 100000)
        & (df_b["CLOSE_PRICE"] > df_b["PREV_CLOSE"])
    ].copy()
    if df_b.empty:
        return pd.DataFrame()

    df_b["Price % Chg"] = ((df_b["CLOSE_PRICE"] - df_b["PREV_CLOSE"]) / df_b["PREV_CLOSE"] * 100).round(2)
    rng = (df_b["HIGH_PRICE"] - df_b["LOW_PRICE"]).replace(0, float("nan"))
    df_b["Close Str %"] = (((df_b["CLOSE_PRICE"] - df_b["LOW_PRICE"]) / rng) * 100).clip(0, 100).fillna(50).round(1)

    if os.path.exists(sp_path):
        df_sp = pd.read_csv(sp_path)
        df_sp.columns = df_sp.columns.str.strip()
        sym_col = "symbol" if "symbol" in df_sp.columns else "Symbol"
        oi_col = "avgInOI" if "avgInOI" in df_sp.columns else "%chng in OI"
        df_sp["SYMBOL"] = df_sp[sym_col].astype(str).str.strip().str.upper()
        df_sp["OI % Chg"] = pd.to_numeric(df_sp[oi_col], errors="coerce").fillna(0)
        df_b = pd.merge(df_b, df_sp[["SYMBOL", "OI % Chg"]].drop_duplicates("SYMBOL"), on="SYMBOL", how="left")
        df_b["OI % Chg"] = df_b["OI % Chg"].fillna(0)
    else:
        df_b["OI % Chg"] = 0.0

    # Score by delivery %, close strength, and positive price/OI alignment
    df_b["Pos Score"] = (
        df_b["DELIV_PER"] * 0.5
        + df_b["Close Str %"] * 0.3
        + df_b["Price % Chg"].clip(0, 10) * 2.0
        + df_b["OI % Chg"].clip(0, 20) * 0.5
    ).round(1)
    df_b = df_b[df_b["Close Str %"] >= 55].sort_values("Pos Score", ascending=False).head(top_n)

    rows = []
    for _, r in df_b.iterrows():
        entry = round(float(r["CLOSE_PRICE"]), 2)
        sl = round(entry * 0.97, 2)       # 3.0% positional SL
        t1 = round(entry * 1.05, 2)       # 5.0% Target 1
        t2 = round(entry * 1.08, 2)       # 8.0% Target 2
        prob = int(min(82, max(50, round(45 + float(r["DELIV_PER"]) * 0.35 + float(r["Close Str %"]) * 0.1))))
        rows.append({
            "Symbol": r["SYMBOL"],
            "Setup": f"Delivery {r['DELIV_PER']:.1f}% + Close Str {r['Close Str %']:.0f}%",
            "Prob %": prob,
            "Entry Price": entry,
            "SL": sl,
            "Target 1": t1,
            "Target 2": t2,
            "Qty": max(1, int(50000 // max(entry, 1))),
        })
    return pd.DataFrame(rows)


def auto_log_paper_trades(
    date_str: str,
    categories: tuple[str, ...] = ("BTST/STBT", "Intraday", "Positional"),
    top_n: int = 5,
    capital: float = 100000.0,
    risk_pct: float = 1.0,
    custom_comment: str = "",
) -> tuple[pd.DataFrame, int]:
    """Auto-log paper trades from BTST/STBT, Intraday BUY, and Positional setups (deduplicated)."""
    df_trades = load_paper_trades()
    sig_date = format_dd_mm_yyyy(date_str)
    now_t = _now_ist().strftime("%H:%M:%S")
    existing_keys = {
        (str(r["Signal Date"]), str(r["Category"]), str(r["Side"]), str(r["Symbol"]))
        for _, r in df_trades.iterrows()
    }

    new_rows = []

    def _add_row(cat: str, side: str, sym: str, setup: str, prob: int, entry: float, sl: float, t1: float, t2: float, qty: int, note: str):
        key = (sig_date, cat, side, sym)
        if key in existing_keys or entry <= 0:
            return
        existing_keys.add(key)
        trade_id = f"{date_str}-{cat[:3].upper()}-{side[:1].upper()}-{sym}"
        cmt = f"{note} | Trade Time: {now_t} IST"
        if custom_comment.strip():
            cmt = f"{custom_comment.strip()} | {cmt}"
        new_rows.append({
            "Trade ID": trade_id,
            "Signal Date": sig_date,
            "Entry Time": now_t,
            "Category": cat,
            "Side": side,
            "Symbol": sym,
            "Setup": setup,
            "Prob %": prob,
            "Entry Price": round(entry, 2),
            "SL": round(sl, 2),
            "Target 1": round(t1, 2),
            "Target 2": round(t2, 2),
            "Qty": max(1, int(qty)),
            "Status": "OPEN",
            "Exit Date": "",
            "Exit Time": "",
            "Exit Price": round(entry, 2),
            "P&L (Rs)": 0.0,
            "P&L (%)": 0.0,
            "Comment": cmt,
        })

    # 1. BTST / STBT
    if "BTST/STBT" in categories:
        try:
            df_btst, df_stbt, _, _ = build_btst_stbt_eod(date_str=date_str, top_n=top_n)
            for side, df_sub in (("BTST", df_btst), ("STBT", df_stbt)):
                if df_sub is None or df_sub.empty:
                    continue
                for _, r in df_sub.iterrows():
                    entry = float(r.get("Close", 0) or 0)
                    if entry <= 0:
                        continue
                    if side == "BTST":
                        sl = round(entry * 0.985, 2)
                        t1 = round(entry * 1.020, 2)
                        t2 = round(entry * 1.035, 2)
                    else:
                        sl = round(entry * 1.015, 2)
                        t1 = round(entry * 0.980, 2)
                        t2 = round(entry * 0.965, 2)
                    qty = max(1, int((capital * 0.5) // max(entry, 1)))
                    _add_row(
                        "BTST/STBT",
                        side,
                        str(r["Symbol"]),
                        str(r.get("Setup", side)),
                        int(r.get("Prob %", 60) or 60),
                        entry,
                        sl,
                        t1,
                        t2,
                        qty,
                        f"Auto {side} | SL: {sl} | T1: {t1} | T2: {t2} | {r.get('Option Play', '')}",
                    )
        except Exception:
            pass

    # 2. Intraday BUY
    if "Intraday" in categories:
        try:
            df_buy, _ = build_buy_watchlist(date_str=date_str, top_n=top_n, capital=capital, risk_per_trade_pct=risk_pct)
            if df_buy is not None and not df_buy.empty:
                for _, r in df_buy.iterrows():
                    entry = float(r.get("Trigger (PDH+)", 0) or r.get("Close", 0) or 0)
                    sl = float(r.get("SL", 0) or round(entry * 0.988, 2))
                    t1 = float(r.get("T1 (1:1.5)", 0) or round(entry * 1.018, 2))
                    t2 = float(r.get("T2 (1:2.5)", 0) or round(entry * 1.030, 2))
                    qty = int(r.get("Qty (Risk)", 0) or max(1, int((capital * 0.5) // max(entry, 1))))
                    _add_row(
                        "Intraday",
                        "BUY",
                        str(r["Symbol"]),
                        str(r.get("Setup", "Intraday BUY")),
                        int(r.get("Prob %", 60) or 60),
                        entry,
                        sl,
                        t1,
                        t2,
                        qty,
                        f"Auto Intraday | Trigger: {entry} | SL: {sl} | T1: {t1} | T2: {t2}",
                    )
        except Exception:
            pass

    # 3. Positional (Swing MTO / High Delivery)
    if "Positional" in categories:
        try:
            df_pos = _build_positional_setups(date_str=date_str, top_n=top_n)
            if not df_pos.empty:
                for _, r in df_pos.iterrows():
                    _add_row(
                        "Positional",
                        "BUY",
                        str(r["Symbol"]),
                        str(r["Setup"]),
                        int(r["Prob %"]),
                        float(r["Entry Price"]),
                        float(r["SL"]),
                        float(r["Target 1"]),
                        float(r["Target 2"]),
                        int(r["Qty"]),
                        f"Auto Positional | SL: {r['SL']} | T1: {r['Target 1']} | T2: {r['Target 2']}",
                    )
        except Exception:
            pass

    if new_rows:
        df_trades = pd.concat([df_trades, pd.DataFrame(new_rows)], ignore_index=True)
        save_paper_trades(df_trades)

    return df_trades, len(new_rows)


def _available_bhav_dates() -> list[tuple[datetime, str]]:
    out = []
    if not os.path.exists(DATA_DIR):
        return out
    for fn in os.listdir(DATA_DIR):
        if fn.startswith("sec_bhavdata_full_") and fn.endswith(".csv"):
            d_str = fn.replace("sec_bhavdata_full_", "").replace(".csv", "")
            try:
                dt = datetime.strptime(d_str, "%d%m%Y")
                out.append((dt, d_str))
            except ValueError:
                continue
    return sorted(out, key=lambda x: x[0])


def _load_bhav_lookup(date_str: str) -> dict[str, dict]:
    path = os.path.join(DATA_DIR, f"sec_bhavdata_full_{date_str}.csv")
    if not os.path.exists(path):
        return {}
    df = pd.read_csv(path)
    df.columns = df.columns.str.strip()
    df["SYMBOL"] = df["SYMBOL"].astype(str).str.strip().str.upper()
    df["SERIES"] = df["SERIES"].astype(str).str.strip().str.upper()
    df = df[df["SERIES"] == "EQ"]
    out = {}
    for _, r in df.iterrows():
        out[r["SYMBOL"]] = {
            "open": pd.to_numeric(r.get("OPEN_PRICE"), errors="coerce"),
            "high": pd.to_numeric(r.get("HIGH_PRICE"), errors="coerce"),
            "low": pd.to_numeric(r.get("LOW_PRICE"), errors="coerce"),
            "close": pd.to_numeric(r.get("CLOSE_PRICE"), errors="coerce"),
        }
    return out


def evaluate_paper_trades(use_live_quotes: bool = False) -> tuple[pd.DataFrame, int]:
    """Evaluate OPEN paper trades against subsequent Bhavdata files (and optional live quotes)."""
    df = load_paper_trades()
    if df.empty:
        return df, 0

    bhav_dates = _available_bhav_dates()
    bhav_cache: dict[str, dict[str, dict]] = {}
    live_cache: dict[str, dict | None] = {}
    updated_count = 0
    now_t = _now_ist().strftime("%H:%M:%S")
    today_ddmmyyyy = _now_ist().strftime("%d-%m-%Y")

    for idx, r in df.iterrows():
        if str(r["Status"]).upper() != "OPEN":
            continue
        sym = str(r["Symbol"]).strip().upper()
        cat = str(r["Category"]).strip()
        side = str(r["Side"]).strip().upper()
        entry = float(r["Entry Price"]) if pd.notna(r["Entry Price"]) else 0.0
        sl = float(r["SL"]) if pd.notna(r["SL"]) else 0.0
        t1 = float(r["Target 1"]) if pd.notna(r["Target 1"]) else 0.0
        qty = float(r["Qty"]) if pd.notna(r["Qty"]) else 1.0
        if entry <= 0:
            continue

        try:
            sig_dt = datetime.strptime(str(r["Signal Date"]), "%d-%m-%Y")
        except ValueError:
            continue

        is_short = side in ("SELL", "STBT")
        future_days = [(dt, d_str) for dt, d_str in bhav_dates if dt > sig_dt]
        closed = False

        for dt, d_str in future_days:
            if d_str not in bhav_cache:
                bhav_cache[d_str] = _load_bhav_lookup(d_str)
            bar = bhav_cache[d_str].get(sym)
            if not bar or pd.isna(bar["close"]):
                continue

            hi, lo, cl = float(bar["high"]), float(bar["low"]), float(bar["close"])
            dt_label = dt.strftime("%d-%m-%Y")

            if is_short:
                if sl > 0 and hi >= sl:
                    exit_p, status = sl, "SL_HIT"
                    closed = True
                elif t1 > 0 and lo <= t1:
                    exit_p, status = t1, "TARGET_HIT"
                    closed = True
                elif cat in ("BTST/STBT", "Intraday"):
                    exit_p, status = cl, "CLOSED_EOD"
                    closed = True
                else:
                    exit_p, status = cl, "OPEN"
            else:
                if sl > 0 and lo <= sl:
                    exit_p, status = sl, "SL_HIT"
                    closed = True
                elif t1 > 0 and hi >= t1:
                    exit_p, status = t1, "TARGET_HIT"
                    closed = True
                elif cat in ("BTST/STBT", "Intraday"):
                    exit_p, status = cl, "CLOSED_EOD"
                    closed = True
                else:
                    exit_p, status = cl, "OPEN"

            pnl_pct = ((entry - exit_p) / entry * 100.0) if is_short else ((exit_p - entry) / entry * 100.0)
            pnl_rs = ((entry - exit_p) * qty) if is_short else ((exit_p - entry) * qty)

            df.at[idx, "Exit Price"] = round(exit_p, 2)
            df.at[idx, "P&L (Rs)"] = round(pnl_rs, 2)
            df.at[idx, "P&L (%)"] = round(pnl_pct, 2)
            if closed:
                df.at[idx, "Status"] = status
                df.at[idx, "Exit Date"] = dt_label
                df.at[idx, "Exit Time"] = "15:30:00"
                updated_count += 1
                break

        # Optional live quote check if still OPEN
        if not closed and use_live_quotes:
            if sym not in live_cache:
                live_cache[sym] = fetch_live_quote_vwap(sym)
            lq = live_cache[sym]
            if lq and lq.get("ltp"):
                ltp = float(lq["ltp"])
                hi = float(lq.get("high") or ltp)
                lo = float(lq.get("low") or ltp)
                status = "OPEN"
                exit_p = ltp
                if is_short:
                    if sl > 0 and hi >= sl:
                        exit_p, status = sl, "SL_HIT"
                    elif t1 > 0 and lo <= t1:
                        exit_p, status = t1, "TARGET_HIT"
                else:
                    if sl > 0 and lo <= sl:
                        exit_p, status = sl, "SL_HIT"
                    elif t1 > 0 and hi >= t1:
                        exit_p, status = t1, "TARGET_HIT"

                pnl_pct = ((entry - exit_p) / entry * 100.0) if is_short else ((exit_p - entry) / entry * 100.0)
                pnl_rs = ((entry - exit_p) * qty) if is_short else ((exit_p - entry) * qty)
                df.at[idx, "Exit Price"] = round(exit_p, 2)
                df.at[idx, "P&L (Rs)"] = round(pnl_rs, 2)
                df.at[idx, "P&L (%)"] = round(pnl_pct, 2)
                if status != "OPEN":
                    df.at[idx, "Status"] = status
                    df.at[idx, "Exit Date"] = today_ddmmyyyy
                    df.at[idx, "Exit Time"] = now_t
                    updated_count += 1

    save_paper_trades(df)
    return df, updated_count


def build_general_report(df: pd.DataFrame) -> pd.DataFrame:
    """Build Overall + per-category (BTST/STBT, Intraday, Positional) General Report."""
    cols = [
        "Category", "Total Trades", "Open", "Closed", "Wins", "Losses",
        "Win Rate %", "Total P&L (Rs)", "Avg Return %", "Profit Factor", "Best Trade", "Worst Trade",
    ]
    if df is None or df.empty:
        return pd.DataFrame(columns=cols)

    def _summarize(sub: pd.DataFrame, label: str) -> dict:
        total = len(sub)
        open_cnt = int((sub["Status"].str.upper() == "OPEN").sum())
        closed_sub = sub[sub["Status"].str.upper() != "OPEN"]
        closed_cnt = len(closed_sub)

        pnl_series = pd.to_numeric(sub["P&L (Rs)"], errors="coerce").fillna(0.0)
        ret_series = pd.to_numeric(sub["P&L (%)"], errors="coerce").fillna(0.0)

        eval_sub = closed_sub if not closed_sub.empty else sub
        eval_pnl = pd.to_numeric(eval_sub["P&L (Rs)"], errors="coerce").fillna(0.0)
        wins = int((eval_pnl > 0).sum())
        losses = int((eval_pnl < 0).sum())
        decided = wins + losses
        win_rate = round((wins / decided) * 100.0, 1) if decided > 0 else 0.0

        gross_win = float(pnl_series[pnl_series > 0].sum())
        gross_loss = abs(float(pnl_series[pnl_series < 0].sum()))
        pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)

        best_idx = pnl_series.idxmax() if total > 0 else None
        worst_idx = pnl_series.idxmin() if total > 0 else None
        best_txt = f"{sub.at[best_idx, 'Symbol']} ({pnl_series[best_idx]:+.0f})" if best_idx is not None else "-"
        worst_txt = f"{sub.at[worst_idx, 'Symbol']} ({pnl_series[worst_idx]:+.0f})" if worst_idx is not None else "-"

        return {
            "Category": label,
            "Total Trades": total,
            "Open": open_cnt,
            "Closed": closed_cnt,
            "Wins": wins,
            "Losses": losses,
            "Win Rate %": win_rate,
            "Total P&L (Rs)": round(float(pnl_series.sum()), 2),
            "Avg Return %": round(float(ret_series.mean()), 2) if total > 0 else 0.0,
            "Profit Factor": pf,
            "Best Trade": best_txt,
            "Worst Trade": worst_txt,
        }

    rows = [_summarize(df, "ALL (Overall)")]
    for cat in ("BTST/STBT", "Intraday", "Positional"):
        sub = df[df["Category"] == cat]
        if not sub.empty:
            rows.append(_summarize(sub, cat))
    return pd.DataFrame(rows, columns=cols)


def format_general_report_telegram(df: pd.DataFrame, report_df: pd.DataFrame) -> str:
    if report_df is None or report_df.empty:
        return "📊 Paper Trade General Report: હજુ કોઈ ટ્રેડ લોગ નથી."
    ov = report_df.iloc[0]
    lines = [
        f"📊 *Paper Trade General Report* ({_now_ist().strftime('%d-%m-%Y %H:%M IST')})",
        f"• Total: `{int(ov['Total Trades'])}` | Open: `{int(ov['Open'])}` | Closed: `{int(ov['Closed'])}`",
        f"• Win Rate: `{ov['Win Rate %']}%` ({int(ov['Wins'])}W / {int(ov['Losses'])}L) | PF: `{ov['Profit Factor']}`",
        f"• Total P&L: `Rs {ov['Total P&L (Rs)']:+,.2f}` | Avg: `{ov['Avg Return %']:+.2f}%`",
        "",
        "*Category Breakdown:*",
    ]
    for _, r in report_df.iloc[1:].iterrows():
        lines.append(
            f"• *{r['Category']}*: `{int(r['Total Trades'])}` trades | Win `{r['Win Rate %']}%` | P&L `Rs {r['Total P&L (Rs)']:+,.0f}`"
        )
    return "\n".join(lines)
