import argparse
import io
import os
import time
import zipfile
from datetime import datetime, timedelta
import pandas as pd

from nse_downloader import DATA_DIR, get_nse_session

HIST_DIR = os.path.join(DATA_DIR, "history")
os.makedirs(HIST_DIR, exist_ok=True)


def _calc_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0).ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = gain / loss.replace(0, float("nan"))
    return 100.0 - (100.0 / (1.0 + rs))


def sync_nse_history(days_back_trading: int = 40, end_date: datetime | None = None, verbose: bool = True) -> list[str]:
    """Download & cache compact daily EQ Bhavdata + F&O STF OI summaries from NSE archives."""
    end_dt = end_date or datetime.now()
    session = get_nse_session()

    synced_dates = []
    cur = end_dt
    attempts = 0
    max_calendar_days = int(days_back_trading * 1.8) + 10

    while len(synced_dates) < days_back_trading and attempts < max_calendar_days:
        attempts += 1
        if cur.weekday() >= 5:
            cur -= timedelta(days=1)
            continue

        ddmmyyyy = cur.strftime("%d%m%Y")
        yyyymmdd = cur.strftime("%Y%m%d")
        bh_cache = os.path.join(HIST_DIR, f"eq_{yyyymmdd}.csv")
        fo_cache = os.path.join(HIST_DIR, f"fo_oi_{yyyymmdd}.csv")

        # Skip today if before 18:00 IST
        if cur.date() == datetime.now().date() and datetime.now().hour < 18:
            cur -= timedelta(days=1)
            continue

        if os.path.exists(bh_cache) and os.path.exists(fo_cache):
            synced_dates.append(yyyymmdd)
            cur -= timedelta(days=1)
            continue

        ok_bh = os.path.exists(bh_cache)
        ok_fo = os.path.exists(fo_cache)

        # Reuse already-downloaded sec_bhavdata_full in DATA_DIR if present
        local_bh = os.path.join(DATA_DIR, f"sec_bhavdata_full_{ddmmyyyy}.csv")
        if not ok_bh:
            raw_text = None
            if os.path.exists(local_bh):
                with open(local_bh, "r", encoding="utf-8", errors="ignore") as f:
                    raw_text = f.read()
            else:
                try:
                    r = session.get(
                        f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{ddmmyyyy}.csv",
                        timeout=15,
                    )
                    if r.status_code == 200 and len(r.content) > 5000:
                        raw_text = r.text
                    time.sleep(0.12)
                except Exception:
                    pass
            if raw_text:
                df_b = pd.read_csv(io.StringIO(raw_text))
                df_b.columns = df_b.columns.str.strip()
                df_b["SYMBOL"] = df_b["SYMBOL"].astype(str).str.strip().str.upper()
                df_b["SERIES"] = df_b["SERIES"].astype(str).str.strip().str.upper()
                df_b = df_b[df_b["SERIES"] == "EQ"].copy()
                keep = ["SYMBOL", "PREV_CLOSE", "OPEN_PRICE", "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE", "AVG_PRICE", "TTL_TRD_QNTY", "DELIV_PER"]
                df_b = df_b[[c for c in keep if c in df_b.columns]].copy()
                for c in keep[1:]:
                    if c in df_b.columns:
                        df_b[c] = pd.to_numeric(df_b[c], errors="coerce")
                df_b.to_csv(bh_cache, index=False)
                ok_bh = True

        if not ok_fo:
            try:
                r = session.get(
                    f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{yyyymmdd}_F_0000.csv.zip",
                    timeout=20,
                )
                if r.status_code == 200 and len(r.content) > 10000:
                    zf = zipfile.ZipFile(io.BytesIO(r.content))
                    df_f = pd.read_csv(zf.open(zf.namelist()[0]), usecols=["FinInstrmTp", "TckrSymb", "OpnIntrst", "ChngInOpnIntrst"])
                    df_f = df_f[df_f["FinInstrmTp"] == "STF"].copy()
                    df_f["TckrSymb"] = df_f["TckrSymb"].astype(str).str.strip().str.upper()
                    df_f["OpnIntrst"] = pd.to_numeric(df_f["OpnIntrst"], errors="coerce").fillna(0)
                    df_f["ChngInOpnIntrst"] = pd.to_numeric(df_f["ChngInOpnIntrst"], errors="coerce").fillna(0)
                    agg = df_f.groupby("TckrSymb", as_index=False)[["OpnIntrst", "ChngInOpnIntrst"]].sum()
                    agg["PrevOI"] = agg["OpnIntrst"] - agg["ChngInOpnIntrst"]
                    agg["OI_Chg_Pct"] = ((agg["ChngInOpnIntrst"] / agg["PrevOI"].replace(0, float("nan"))) * 100.0).round(2)
                    agg = agg.rename(columns={"TckrSymb": "SYMBOL"})
                    agg.to_csv(fo_cache, index=False)
                    ok_fo = True
                time.sleep(0.15)
            except Exception:
                pass

        if ok_bh and ok_fo:
            synced_dates.append(yyyymmdd)
            if verbose:
                print(f"✅ Cached {yyyymmdd} ({len(synced_dates)}/{days_back_trading})")
        elif verbose:
            print(f"⏭️ Skipped {yyyymmdd} (bh={ok_bh}, fo={ok_fo})")

        cur -= timedelta(days=1)

    synced_dates.sort()
    return synced_dates


def load_cached_panel() -> pd.DataFrame:
    """Load all cached daily EQ + F&O STF OI snapshots and compute zero-lookahead indicators."""
    dates = []
    for name in os.listdir(HIST_DIR):
        if name.startswith("eq_") and name.endswith(".csv"):
            d = name[3:-4]
            if os.path.exists(os.path.join(HIST_DIR, f"fo_oi_{d}.csv")):
                dates.append(d)
    dates.sort()
    if not dates:
        return pd.DataFrame()

    frames = []
    for d in dates:
        df_b = pd.read_csv(os.path.join(HIST_DIR, f"eq_{d}.csv"))
        df_f = pd.read_csv(os.path.join(HIST_DIR, f"fo_oi_{d}.csv"))
        m = pd.merge(df_f[["SYMBOL", "OpnIntrst", "ChngInOpnIntrst", "OI_Chg_Pct"]], df_b, on="SYMBOL", how="inner")
        m["Date"] = pd.to_datetime(d, format="%Y%m%d")
        frames.append(m)

    panel = pd.concat(frames, ignore_index=True).sort_values(["SYMBOL", "Date"]).reset_index(drop=True)
    panel["Price_Chg_Pct"] = ((panel["CLOSE_PRICE"] - panel["PREV_CLOSE"]) / panel["PREV_CLOSE"] * 100.0).round(2)
    rng = (panel["HIGH_PRICE"] - panel["LOW_PRICE"]).replace(0, float("nan"))
    panel["Close_Str_Pct"] = (((panel["CLOSE_PRICE"] - panel["LOW_PRICE"]) / rng) * 100.0).clip(0, 100).round(1)
    panel["DELIV_PER"] = panel["DELIV_PER"].fillna(0)
    panel["AVG_PRICE"] = panel["AVG_PRICE"].fillna(panel["CLOSE_PRICE"])

    # Per-symbol historical indicators (strictly using <= T data)
    panel["RSI14"] = panel.groupby("SYMBOL")["CLOSE_PRICE"].transform(lambda s: _calc_rsi(s, 14)).round(1)
    panel["EMA20"] = panel.groupby("SYMBOL")["CLOSE_PRICE"].transform(lambda s: s.ewm(span=20, min_periods=10, adjust=False).mean()).round(2)
    panel["vs_EMA20_Pct"] = ((panel["CLOSE_PRICE"] - panel["EMA20"]) / panel["EMA20"] * 100.0).round(2)
    panel["Ret_5d_Pct"] = panel.groupby("SYMBOL")["CLOSE_PRICE"].transform(lambda s: (s / s.shift(5) - 1.0) * 100.0).round(2)

    # Next-day (T+1) outcome columns for backtesting
    panel["Next_Date"] = panel.groupby("SYMBOL")["Date"].shift(-1)
    panel["Next_Open"] = panel.groupby("SYMBOL")["OPEN_PRICE"].shift(-1)
    panel["Next_High"] = panel.groupby("SYMBOL")["HIGH_PRICE"].shift(-1)
    panel["Next_Low"] = panel.groupby("SYMBOL")["LOW_PRICE"].shift(-1)
    panel["Next_Close"] = panel.groupby("SYMBOL")["CLOSE_PRICE"].shift(-1)

    panel["Next_Open_Ret_%"] = ((panel["Next_Open"] - panel["CLOSE_PRICE"]) / panel["CLOSE_PRICE"] * 100.0).round(3)
    panel["Next_Close_Ret_%"] = ((panel["Next_Close"] - panel["CLOSE_PRICE"]) / panel["CLOSE_PRICE"] * 100.0).round(3)
    panel["Next_High_Ret_%"] = ((panel["Next_High"] - panel["CLOSE_PRICE"]) / panel["CLOSE_PRICE"] * 100.0).round(3)
    panel["Next_Low_Ret_%"] = ((panel["Next_Low"] - panel["CLOSE_PRICE"]) / panel["CLOSE_PRICE"] * 100.0).round(3)
    return panel


def _stats_summary(returns: pd.Series, label: str) -> dict:
    r = returns.dropna()
    n = len(r)
    if n == 0:
        return {"Label": label, "Trades": 0, "Win %": 0.0, "Avg %": 0.0, "Profit Factor": 0.0, "Sum %": 0.0}
    wins = r[r > 0]
    losses = r[r < 0]
    pf = (wins.sum() / abs(losses.sum())) if len(losses) > 0 and losses.sum() != 0 else (99.0 if len(wins) > 0 else 0.0)
    return {
        "Label": label,
        "Trades": int(n),
        "Win %": round(len(wins) / n * 100.0, 1),
        "Avg %": round(float(r.mean()), 3),
        "Profit Factor": round(float(pf), 2),
        "Sum %": round(float(r.sum()), 2),
    }


def run_backtests(
    panel: pd.DataFrame | None = None,
    min_oi_pct: float = 4.0,
    min_deliv_pct: float = 25.0,
    rsi_overbought: float = 70.0,
    rsi_oversold: float = 30.0,
    sl_pct: float = 1.2,
    t1_rr: float = 1.5,
) -> dict:
    if panel is None:
        panel = load_cached_panel()
    if panel.empty:
        return {}

    valid = panel.dropna(subset=["Next_Open", "Next_Close", "OI_Chg_Pct"]).copy()
    btst_days = sorted(valid["Date"].unique())

    # 1. BTST (Day T close -> Day T+1 open / close)
    btst_all = valid[
        (valid["OI_Chg_Pct"].abs() >= min_oi_pct)
        & (valid["Price_Chg_Pct"] >= 0.4)
        & (valid["Close_Str_Pct"] >= 75.0)
        & (valid["CLOSE_PRICE"] >= valid["AVG_PRICE"])
    ].copy()
    btst_healthy = btst_all[btst_all["RSI14"].isna() | (btst_all["RSI14"] < rsi_overbought)]
    btst_ob = btst_all[btst_all["RSI14"] >= rsi_overbought]

    # 2. STBT (Short Day T close -> Cover Day T+1 open / close; negate return so + = profit)
    stbt_all = valid[
        (valid["OI_Chg_Pct"].abs() >= min_oi_pct)
        & (valid["Price_Chg_Pct"] <= -0.4)
        & (valid["Close_Str_Pct"] <= 25.0)
        & (valid["CLOSE_PRICE"] <= valid["AVG_PRICE"])
    ].copy()
    stbt_healthy = stbt_all[stbt_all["RSI14"].isna() | (stbt_all["RSI14"] > rsi_oversold)]
    stbt_os = stbt_all[stbt_all["RSI14"] <= rsi_oversold]

    # 3. Intraday BUY PDH+ Breakout (pessimistic daily-bar simulation: SL checked before T1)
    buy_cand = valid[
        (valid["OI_Chg_Pct"].abs() >= 3.0)
        & (valid["Price_Chg_Pct"] > 0)
        & (valid["Close_Str_Pct"] >= 50.0)
        & (valid["DELIV_PER"] >= min_deliv_pct)
    ].copy()

    def _sim_intraday_buy(df_c: pd.DataFrame) -> pd.DataFrame:
        trades = []
        for _, r in df_c.iterrows():
            trig = float(r["HIGH_PRICE"]) * 1.0005
            # Skip extreme gap-up > 1.5% above PDH (matches execution rule)
            if float(r["Next_Open"]) > trig * 1.015:
                continue
            if float(r["Next_High"]) < trig:
                continue
            entry = max(trig, float(r["Next_Open"]))
            sl = entry * (1.0 - sl_pct / 100.0)
            t1 = entry * (1.0 + sl_pct * t1_rr / 100.0)
            # Pessimistic order: if SL touched same day, count SL first
            if float(r["Next_Low"]) <= sl:
                ret = -sl_pct
                outcome = "SL"
            elif float(r["Next_High"]) >= t1:
                ret = sl_pct * t1_rr
                outcome = "T1"
            else:
                ret = (float(r["Next_Close"]) - entry) / entry * 100.0
                outcome = "EOD"
            trades.append({
                "Date": r["Date"],
                "Symbol": r["SYMBOL"],
                "RSI14": r["RSI14"],
                "Entry": round(entry, 2),
                "Outcome": outcome,
                "Ret_%": round(ret, 3),
            })
        return pd.DataFrame(trades)

    buy_trades_all = _sim_intraday_buy(buy_cand)
    buy_trades_healthy = _sim_intraday_buy(buy_cand[buy_cand["RSI14"].isna() | (buy_cand["RSI14"] < rsi_overbought)])
    buy_trades_ob = _sim_intraday_buy(buy_cand[buy_cand["RSI14"] >= rsi_overbought])

    summary_rows = [
        _stats_summary(btst_all["Next_Open_Ret_%"], "BTST -> Next Open (All)"),
        _stats_summary(btst_healthy["Next_Open_Ret_%"], f"BTST -> Next Open (RSI < {int(rsi_overbought)})"),
        _stats_summary(btst_ob["Next_Open_Ret_%"], f"BTST -> Next Open (OVERBOUGHT ≥ {int(rsi_overbought)})"),
        _stats_summary(btst_all["Next_Close_Ret_%"], "BTST -> Next Close (All)"),
        _stats_summary(-stbt_all["Next_Open_Ret_%"], "STBT -> Next Open (All)"),
        _stats_summary(-stbt_healthy["Next_Open_Ret_%"], f"STBT -> Next Open (RSI > {int(rsi_oversold)})"),
        _stats_summary(-stbt_os["Next_Open_Ret_%"], f"STBT -> Next Open (OVERSOLD ≤ {int(rsi_oversold)})"),
        _stats_summary(-stbt_all["Next_Close_Ret_%"], "STBT -> Next Close (All)"),
        _stats_summary(buy_trades_all["Ret_%"] if not buy_trades_all.empty else pd.Series(dtype=float), "Intraday BUY PDH+ (All)"),
        _stats_summary(buy_trades_healthy["Ret_%"] if not buy_trades_healthy.empty else pd.Series(dtype=float), f"Intraday BUY PDH+ (RSI < {int(rsi_overbought)})"),
        _stats_summary(buy_trades_ob["Ret_%"] if not buy_trades_ob.empty else pd.Series(dtype=float), f"Intraday BUY PDH+ (OVERBOUGHT ≥ {int(rsi_overbought)})"),
    ]

    # Latest day RSI health table for all F&O stocks
    latest_dt = panel["Date"].max()
    latest_health = panel[panel["Date"] == latest_dt][
        ["SYMBOL", "CLOSE_PRICE", "Price_Chg_Pct", "OI_Chg_Pct", "DELIV_PER", "Close_Str_Pct", "RSI14", "EMA20", "vs_EMA20_Pct", "Ret_5d_Pct"]
    ].copy()
    def _tag(r):
        if pd.isna(r):
            return "N/A"
        if r >= rsi_overbought:
            return "⚠️ OVERBOUGHT"
        if r <= rsi_oversold:
            return "⚠️ OVERSOLD"
        return "✅ HEALTHY"
    latest_health["Health"] = latest_health["RSI14"].apply(_tag)

    return {
        "sessions": len(btst_days),
        "date_from": pd.Timestamp(btst_days[0]).strftime("%d-%b-%Y") if btst_days else "-",
        "date_to": pd.Timestamp(btst_days[-1]).strftime("%d-%b-%Y") if btst_days else "-",
        "summary_df": pd.DataFrame(summary_rows),
        "btst_trades": btst_all.sort_values("Date", ascending=False),
        "stbt_trades": stbt_all.sort_values("Date", ascending=False),
        "buy_trades": buy_trades_all.sort_values("Date", ascending=False) if not buy_trades_all.empty else pd.DataFrame(),
        "latest_health": latest_health,
        "latest_date": pd.Timestamp(latest_dt).strftime("%d-%b-%Y"),
    }


def get_health_lookup(symbols: list[str] | None = None) -> pd.DataFrame:
    panel = load_cached_panel()
    if panel.empty:
        return pd.DataFrame()
    latest_dt = panel["Date"].max()
    df = panel[panel["Date"] == latest_dt][["SYMBOL", "RSI14", "vs_EMA20_Pct", "Ret_5d_Pct"]].copy()
    if symbols:
        s_set = {s.upper() for s in symbols}
        df = df[df["SYMBOL"].isin(s_set)].copy()
    df["Health"] = df["RSI14"].apply(
        lambda r: "N/A" if pd.isna(r) else ("⚠️ OVERBOUGHT" if r >= 70 else ("⚠️ OVERSOLD" if r <= 30 else "✅ HEALTHY"))
    )
    return df.rename(columns={"SYMBOL": "Symbol", "vs_EMA20_Pct": "vs EMA20 %", "Ret_5d_Pct": "5d %"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NSE Historical F&O + Bhavdata Backtester")
    parser.add_argument("--days", type=int, default=35, help="Trading days to cache from NSE archives")
    parser.add_argument("--skip-sync", action="store_true", help="Use only locally cached files")
    args = parser.parse_args()

    if not args.skip_sync:
        print(f"Syncing last {args.days} trading days from NSE archives...")
        sync_nse_history(days_back_trading=args.days, verbose=True)

    panel = load_cached_panel()
    res = run_backtests(panel)
    if not res:
        print("No cached history found.")
    else:
        print(f"\n=== BACKTEST RESULTS ({res['sessions']} sessions: {res['date_from']} to {res['date_to']}) ===")
        print(res["summary_df"].to_string(index=False))
        print(f"\n=== TODAY'S RSI CHECK ({res['latest_date']}) ===")
        check_syms = ["DIVISLAB", "PETRONET", "CONCOR", "BANKBARODA", "TITAN", "LAURUSLABS", "SBILIFE", "ASIANPAINT", "ADANIGREEN", "LICHSGFIN", "SBICARD"]
        lh = res["latest_health"]
        print(lh[lh["SYMBOL"].isin(check_syms)][["SYMBOL", "CLOSE_PRICE", "RSI14", "vs_EMA20_Pct", "Ret_5d_Pct", "Health"]].to_string(index=False))
