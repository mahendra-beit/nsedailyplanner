import argparse
import json
import os
import time
from datetime import datetime, timedelta, timezone
import pandas as pd

from nse_downloader import DATA_DIR, get_nse_session

IST = timezone(timedelta(hours=5, minutes=30))


def now_ist() -> datetime:
    """Return current IST wall-clock datetime (safe on UTC cloud servers)."""
    return datetime.now(IST).replace(tzinfo=None)

INDEX_SYMBOLS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "NIFTYFPI"]

INDEX_DISPLAY_MAP = {
    "NIFTY": "NIFTY 50",
    "BANKNIFTY": "NIFTY BANK",
    "FINNIFTY": "NIFTY FIN SERVICE",
    "MIDCPNIFTY": "NIFTY MIDCAP SELECT",
}

SECTOR_INDICES = [
    "NIFTY BANK",
    "NIFTY IT",
    "NIFTY AUTO",
    "NIFTY PHARMA",
    "NIFTY FMCG",
    "NIFTY METAL",
    "NIFTY ENERGY",
    "NIFTY REALTY",
    "NIFTY PSU BANK",
    "NIFTY FIN SERVICE",
]


def is_market_hours(now: datetime | None = None) -> tuple[bool, str]:
    """Check whether current time (IST) is within NSE session (Mon-Fri 09:00-15:40)."""
    dt = now or now_ist()
    if dt.weekday() >= 5:
        return False, f"Weekend ({dt.strftime('%A')}) — market closed"
    hm = (dt.hour, dt.minute)
    if (9, 0) <= hm < (9, 15):
        return True, "Pre-Open (09:00–09:15 IST)"
    if (9, 15) <= hm <= (15, 30):
        return True, "Live Market (09:15–15:30 IST)"
    if (15, 30) < hm <= (15, 40):
        return True, "Closing Session (15:30–15:40 IST)"
    return False, f"Outside market hours ({dt.strftime('%H:%M')} IST; NSE runs Mon–Fri 09:00–15:40)"


def _pick_active_expiry(expiry_dates: list[str], now: datetime | None = None) -> str | None:
    if not expiry_dates:
        return None
    if now is None:
        now = now_ist()
    today = now.date()
    after_close = (now.hour, now.minute) >= (15, 30)

    parsed = []
    for exp in expiry_dates:
        try:
            dt = datetime.strptime(exp.strip(), "%d-%b-%Y").date()
            parsed.append((dt, exp.strip()))
        except ValueError:
            continue
    parsed.sort(key=lambda x: x[0])

    for dt, exp in parsed:
        if dt > today or (dt == today and not after_close):
            return exp
    return parsed[-1][1] if parsed else expiry_dates[0]


def fetch_indices_and_vix(session=None) -> dict:
    s = session or get_nse_session()
    resp = s.get("https://www.nseindia.com/api/allIndices", timeout=12)
    resp.raise_for_status()
    payload = resp.json()
    items = payload.get("data", [])

    vix = None
    vix_chg = None
    main_indices = {}
    sectors = []

    for x in items:
        name = str(x.get("index", "")).strip()
        last = pd.to_numeric(x.get("last"), errors="coerce")
        pchg = pd.to_numeric(x.get("percentChange"), errors="coerce")
        if name == "INDIA VIX":
            vix = None if pd.isna(last) else round(float(last), 2)
            vix_chg = None if pd.isna(pchg) else round(float(pchg), 2)
        if name in INDEX_DISPLAY_MAP.values():
            main_indices[name] = {
                "last": None if pd.isna(last) else round(float(last), 2),
                "pChange": None if pd.isna(pchg) else round(float(pchg), 2),
                "open": pd.to_numeric(x.get("open"), errors="coerce"),
                "high": pd.to_numeric(x.get("high"), errors="coerce"),
                "low": pd.to_numeric(x.get("low"), errors="coerce"),
                "prevClose": pd.to_numeric(x.get("previousClose"), errors="coerce"),
            }
        if name in SECTOR_INDICES:
            sectors.append({
                "Sector": name,
                "Last": None if pd.isna(last) else round(float(last), 2),
                "Change %": None if pd.isna(pchg) else round(float(pchg), 2),
            })

    sectors_df = pd.DataFrame(sectors)
    if not sectors_df.empty:
        sectors_df = sectors_df.sort_values(by="Change %", ascending=False).reset_index(drop=True)

    return {
        "timestamp": payload.get("timestamp", ""),
        "vix": vix,
        "vix_chg": vix_chg,
        "main_indices": main_indices,
        "sectors_df": sectors_df,
        "source": "NSE Live",
    }


def fetch_pre_open(symbol: str = "NIFTY", session=None) -> dict:
    s = session or get_nse_session()
    key = "BANKNIFTY" if symbol.upper() == "BANKNIFTY" else "NIFTY"
    resp = s.get(f"https://www.nseindia.com/api/market-data-pre-open?key={key}", timeout=12)
    resp.raise_for_status()
    payload = resp.json()
    raw = payload.get("data", [])
    adv = payload.get("advances", 0)
    dec = payload.get("declines", 0)
    unch = payload.get("unchanged", 0)

    rows = []
    for item in raw:
        meta = item.get("metadata", {})
        if not meta:
            continue
        rows.append({
            "Symbol": meta.get("symbol"),
            "IEP (Open)": pd.to_numeric(meta.get("iep"), errors="coerce"),
            "Prev Close": pd.to_numeric(meta.get("previousClose"), errors="coerce"),
            "Gap %": pd.to_numeric(meta.get("pChange"), errors="coerce"),
            "Final Qty": pd.to_numeric(meta.get("finalQuantity"), errors="coerce"),
        })
    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.sort_values(by="Gap %", ascending=False).reset_index(drop=True)

    return {
        "available": not df.empty,
        "timestamp": payload.get("timestamp", ""),
        "advances": adv,
        "declines": dec,
        "unchanged": unch,
        "df": df,
    }


def _compute_max_pain(strikes_data: list[dict]) -> float | None:
    if not strikes_data:
        return None
    strikes = [r["Strike"] for r in strikes_data]
    min_pain = None
    max_pain_strike = None
    for s_exp in strikes:
        pain = 0.0
        for r in strikes_data:
            k = r["Strike"]
            if s_exp > k:
                pain += (s_exp - k) * r["CE OI"]
            elif s_exp < k:
                pain += (k - s_exp) * r["PE OI"]
        if min_pain is None or pain < min_pain:
            min_pain = pain
            max_pain_strike = s_exp
    return max_pain_strike


def fetch_option_chain_summary(symbol: str = "NIFTY", expiry: str | None = None, session=None) -> dict:
    s = session or get_nse_session()
    sym = symbol.upper()

    ci_resp = s.get(f"https://www.nseindia.com/api/option-chain-contract-info?symbol={sym}", timeout=12)
    ci_resp.raise_for_status()
    expiries = ci_resp.json().get("expiryDates", [])
    selected_expiry = expiry if (expiry and expiry in expiries) else _pick_active_expiry(expiries)
    if not selected_expiry:
        raise ValueError(f"No expiry dates found for {sym}")

    oc_resp = s.get(
        f"https://www.nseindia.com/api/option-chain-v3?type=Indices&symbol={sym}&expiry={selected_expiry}",
        timeout=15,
    )
    oc_resp.raise_for_status()
    payload = oc_resp.json()
    records = payload.get("records", {})
    raw_rows = records.get("data", [])
    spot = pd.to_numeric(records.get("underlyingValue"), errors="coerce")
    spot = None if pd.isna(spot) else round(float(spot), 2)
    ts = records.get("timestamp", "")

    parsed_rows = []
    total_ce_oi = 0.0
    total_pe_oi = 0.0
    total_ce_chg = 0.0
    total_pe_chg = 0.0

    for row in raw_rows:
        strike = row.get("strikePrice")
        if strike is None:
            continue
        ce = row.get("CE") or {}
        pe = row.get("PE") or {}
        ce_oi = float(ce.get("openInterest") or 0)
        pe_oi = float(pe.get("openInterest") or 0)
        ce_chg = float(ce.get("changeinOpenInterest") or 0)
        pe_chg = float(pe.get("changeinOpenInterest") or 0)
        ce_ltp = float(ce.get("lastPrice") or 0)
        pe_ltp = float(pe.get("lastPrice") or 0)

        total_ce_oi += ce_oi
        total_pe_oi += pe_oi
        total_ce_chg += ce_chg
        total_pe_chg += pe_chg

        diff = pe_chg - ce_chg
        if pe_chg > 0 and diff > max(500, abs(ce_chg) * 0.25):
            zone = "🟢 Support (PE Writing)"
        elif ce_chg > 0 and (-diff) > max(500, abs(pe_chg) * 0.25):
            zone = "🔴 Resist (CE Writing)"
        elif ce_chg < -500 and pe_chg >= 0:
            zone = "🟢 Short Covering (CE Exit)"
        elif pe_chg < -500 and ce_chg >= 0:
            zone = "🔴 Long Unwind (PE Exit)"
        else:
            zone = "⚔️ Tug-of-War"

        parsed_rows.append({
            "CE OI": int(round(ce_oi)),
            "CE Chg OI": int(round(ce_chg)),
            "CE LTP": round(ce_ltp, 2),
            "Strike": int(round(float(strike))),
            "PE LTP": round(pe_ltp, 2),
            "PE Chg OI": int(round(pe_chg)),
            "PE OI": int(round(pe_oi)),
            "Zone Hint": zone,
        })

    if not parsed_rows:
        raise ValueError(f"Empty option chain data for {sym} ({selected_expiry})")

    df_all = pd.DataFrame(parsed_rows).sort_values("Strike").reset_index(drop=True)

    # ATM strike & straddle
    if spot is not None:
        atm_idx = (df_all["Strike"] - spot).abs().idxmin()
        atm_row = df_all.loc[atm_idx]
        atm_strike = int(atm_row["Strike"])
        atm_straddle = round(float(atm_row["CE LTP"] + atm_row["PE LTP"]), 2)
        lo = max(0, atm_idx - 8)
        hi = min(len(df_all), atm_idx + 9)
        df_atm = df_all.iloc[lo:hi].copy().reset_index(drop=True)
    else:
        atm_strike = None
        atm_straddle = None
        df_atm = df_all.head(17).copy()

    pcr = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi > 0 else None
    chg_pcr = None
    if total_ce_chg > 0 and total_pe_chg > 0:
        chg_pcr = round(total_pe_chg / total_ce_chg, 2)

    max_pain = _compute_max_pain(parsed_rows)
    top_res = df_all.sort_values("CE OI", ascending=False).head(3)[["Strike", "CE OI", "CE Chg OI", "CE LTP"]].reset_index(drop=True)
    top_sup = df_all.sort_values("PE OI", ascending=False).head(3)[["Strike", "PE OI", "PE Chg OI", "PE LTP"]].reset_index(drop=True)

    return {
        "symbol": sym,
        "expiry": selected_expiry,
        "expiries": expiries,
        "timestamp": ts,
        "spot": spot,
        "pcr": pcr,
        "chg_pcr": chg_pcr,
        "total_ce_oi": int(round(total_ce_oi)),
        "total_pe_oi": int(round(total_pe_oi)),
        "total_ce_chg": int(round(total_ce_chg)),
        "total_pe_chg": int(round(total_pe_chg)),
        "atm_strike": atm_strike,
        "atm_straddle": atm_straddle,
        "max_pain": max_pain,
        "top_resistance": top_res,
        "top_support": top_sup,
        "df_atm": df_atm,
        "df_all": df_all,
        "source": "NSE Live",
    }


def fetch_indices_and_vix_with_fallback(session=None) -> dict:
    """Try NSE allIndices first; automatically fall back to Fyers API v3 on failure."""
    try:
        return fetch_indices_and_vix(session)
    except Exception as nse_err:
        try:
            from fyers_fallback import fetch_fyers_indices_and_vix
            data = fetch_fyers_indices_and_vix()
            data["fallback_reason"] = str(nse_err)
            return data
        except Exception as fy_err:
            raise RuntimeError(f"NSE failed ({nse_err}) | Fyers fallback failed ({fy_err})")


def fetch_option_chain_with_fallback(symbol: str = "NIFTY", expiry: str | None = None, session=None) -> dict:
    """Try NSE option-chain-v3 first; automatically fall back to Fyers API v3 on failure."""
    try:
        return fetch_option_chain_summary(symbol=symbol, expiry=expiry, session=session)
    except Exception as nse_err:
        try:
            from fyers_fallback import fetch_fyers_option_chain
            data = fetch_fyers_option_chain(symbol=symbol)
            data["fallback_reason"] = str(nse_err)
            return data
        except Exception as fy_err:
            raise RuntimeError(f"NSE failed ({nse_err}) | Fyers fallback failed ({fy_err})")


def evaluate_live_bias(oc: dict, idx_info: dict | None = None) -> dict:
    score = 0
    reasons = []

    pcr = oc.get("pcr")
    if pcr is not None:
        if pcr >= 1.2:
            score += 2
            reasons.append(f"Overall PCR `{pcr}` is bullish (heavy Put OI support).")
        elif pcr >= 1.0:
            score += 1
            reasons.append(f"Overall PCR `{pcr}` leans mildly bullish.")
        elif pcr <= 0.75:
            score -= 2
            reasons.append(f"Overall PCR `{pcr}` is bearish (heavy Call OI overhead).")
        elif pcr <= 0.9:
            score -= 1
            reasons.append(f"Overall PCR `{pcr}` leans mildly bearish.")
        else:
            reasons.append(f"Overall PCR `{pcr}` is neutral.")

    pe_chg = oc.get("total_pe_chg", 0)
    ce_chg = oc.get("total_ce_chg", 0)
    if pe_chg > ce_chg * 1.25 and pe_chg > 0:
        score += 2
        reasons.append(f"Intraday Put writing (`{pe_chg:+,}`) dominates Call writing (`{ce_chg:+,}`).")
    elif ce_chg > pe_chg * 1.25 and ce_chg > 0:
        score -= 2
        reasons.append(f"Intraday Call writing (`{ce_chg:+,}`) dominates Put writing (`{pe_chg:+,}`).")
    elif ce_chg < 0 and pe_chg > 0:
        score += 2
        reasons.append(f"Call unwinding (`{ce_chg:+,}`) + Put writing (`{pe_chg:+,}`) signals bullish shift.")
    elif pe_chg < 0 and ce_chg > 0:
        score -= 2
        reasons.append(f"Put unwinding (`{pe_chg:+,}`) + Call writing (`{ce_chg:+,}`) signals bearish shift.")

    # ATM strike battleground check
    atm = oc.get("atm_strike")
    df_atm = oc.get("df_atm")
    if atm is not None and df_atm is not None and not df_atm.empty:
        row = df_atm[df_atm["Strike"] == atm]
        if not row.empty:
            r = row.iloc[0]
            if r["PE Chg OI"] > r["CE Chg OI"] * 1.3 and r["PE Chg OI"] > 0:
                score += 1
                reasons.append(f"ATM `{atm}` favors Put writers (`PE +{r['PE Chg OI']:,}` vs `CE +{r['CE Chg OI']:,}`).")
            elif r["CE Chg OI"] > r["PE Chg OI"] * 1.3 and r["CE Chg OI"] > 0:
                score -= 1
                reasons.append(f"ATM `{atm}` favors Call writers (`CE +{r['CE Chg OI']:,}` vs `PE +{r['PE Chg OI']:,}`).")
            else:
                reasons.append(f"ATM `{atm}` is a two-sided battleground (`CE {r['CE Chg OI']:+,}` vs `PE {r['PE Chg OI']:+,}`).")

    # Spot % move check
    if idx_info:
        disp = INDEX_DISPLAY_MAP.get(oc.get("symbol", "NIFTY"), "NIFTY 50")
        m = idx_info.get("main_indices", {}).get(disp)
        if m and m.get("pChange") is not None:
            pchg = m["pChange"]
            if pchg >= 0.4:
                score += 1
                reasons.append(f"Spot is up `{pchg:+.2f}%` today.")
            elif pchg <= -0.4:
                score -= 1
                reasons.append(f"Spot is down `{pchg:+.2f}%` today.")

    if score >= 2:
        verdict = "🟢 BULLISH BIAS"
        color = "success"
    elif score <= -2:
        verdict = "🔴 BEARISH BIAS"
        color = "error"
    else:
        verdict = "🟡 SIDEWAYS / WAIT FOR BREAKOUT"
        color = "warning"

    return {"verdict": verdict, "score": score, "color": color, "reasons": reasons}


def save_live_snapshot(oc: dict, vix: float | None = None, bias: dict | None = None, only_market_hours: bool = True) -> str | None:
    now = now_ist()
    if only_market_hours:
        open_now, _ = is_market_hours(now)
        if not open_now:
            return None
    path = os.path.join(DATA_DIR, f"live_snapshots_{now.strftime('%d%m%Y')}.csv")
    row = {
        "time": now.strftime("%H:%M:%S"),
        "symbol": oc["symbol"],
        "expiry": oc["expiry"],
        "spot": oc["spot"],
        "pcr": oc["pcr"],
        "chg_pcr": oc["chg_pcr"],
        "total_ce_chg": oc["total_ce_chg"],
        "total_pe_chg": oc["total_pe_chg"],
        "atm_strike": oc["atm_strike"],
        "atm_straddle": oc["atm_straddle"],
        "max_pain": oc["max_pain"],
        "vix": vix,
        "bias_score": bias["score"] if bias else None,
        "verdict": bias["verdict"] if bias else None,
    }
    df_new = pd.DataFrame([row])
    if os.path.exists(path):
        df_old = pd.read_csv(path)
        df_all = pd.concat([df_old, df_new], ignore_index=True)
    else:
        df_all = df_new
    df_all.to_csv(path, index=False)
    return path


def load_live_snapshots(date_obj: datetime | None = None, symbol: str | None = None) -> pd.DataFrame:
    dt = date_obj or now_ist()
    path = os.path.join(DATA_DIR, f"live_snapshots_{dt.strftime('%d%m%Y')}.csv")
    if not os.path.exists(path):
        return pd.DataFrame()
    df = pd.read_csv(path)
    if symbol and "symbol" in df.columns:
        df = df[df["symbol"].astype(str).str.upper() == symbol.upper()].copy()
    return df.reset_index(drop=True)


def _alert_state_path(date_obj: datetime | None = None) -> str:
    dt = date_obj or now_ist()
    return os.path.join(DATA_DIR, f"alerted_setups_{dt.strftime('%d%m%Y')}.json")


def load_alert_state(date_obj: datetime | None = None) -> dict:
    path = _alert_state_path(date_obj)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_alert_state(state: dict, date_obj: datetime | None = None) -> str:
    path = _alert_state_path(date_obj)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    return path


def _find_latest_date_str(prefix: str, suffix: str) -> str | None:
    files = []
    for name in os.listdir(DATA_DIR):
        if name.startswith(prefix) and name.endswith(suffix):
            d = name[len(prefix):-len(suffix)]
            try:
                dt = datetime.strptime(d, "%d%m%Y")
                files.append((dt, d))
            except ValueError:
                continue
    if not files:
        return None
    files.sort(key=lambda x: x[0], reverse=True)
    return files[0][1]


def _nifty_day_change(date_str: str) -> float | None:
    idx_path = os.path.join(DATA_DIR, f"indices_{date_str}.csv")
    if not os.path.exists(idx_path):
        return None
    try:
        df_i = pd.read_csv(idx_path)
        df_i.columns = df_i.columns.str.strip()
        row = df_i[df_i["index"] == "NIFTY 50"]
        if not row.empty:
            val = pd.to_numeric(row["percentChange"].iloc[0], errors="coerce")
            return None if pd.isna(val) else float(val)
    except Exception:
        return None
    return None


def compute_setup_probability(
    buy_score: float,
    price_chg: float,
    close_str: float | None = None,
    delivery_pct: float = 0.0,
    nifty_chg: float | None = None,
    is_sell: bool = False,
) -> int:
    """Confluence-based probability estimate (35%–82%), not a guaranteed win rate."""
    prob = 32.0 + (float(buy_score) * 0.52)
    # Overextension penalty (>5% move in one day lowers next-day breakout odds)
    if abs(float(price_chg)) >= 5.0:
        prob -= 8.0
    elif abs(float(price_chg)) >= 3.5:
        prob -= 3.0
    # Institutional delivery conviction bonus
    if float(delivery_pct) >= 45.0:
        prob += 4.0
    # Close near extreme bonus
    if close_str is not None and not pd.isna(close_str):
        if (not is_sell and float(close_str) >= 85.0) or (is_sell and float(close_str) <= 15.0):
            prob += 3.0
    # Market trend alignment bonus/penalty
    if nifty_chg is not None:
        aligned = (nifty_chg > 0.3 and not is_sell) or (nifty_chg < -0.3 and is_sell)
        against = (nifty_chg < -0.3 and not is_sell) or (nifty_chg > 0.3 and is_sell)
        if aligned:
            prob += 3.0
        elif against:
            prob -= 4.0
    return int(round(max(35.0, min(82.0, prob))))


def build_buy_watchlist(
    date_str: str | None = None,
    min_oi_pct: float = 3.0,
    min_delivery_pct: float = 25.0,
    min_close_str: float = 50.0,
    max_risk_pct: float = 1.2,
    capital: float = 100000.0,
    risk_per_trade_pct: float = 1.0,
    top_n: int = 10,
    setup_type: str = "all",
) -> tuple[pd.DataFrame, str | None]:
    d = date_str or _find_latest_date_str("sec_bhavdata_full_", ".csv")
    if not d:
        return pd.DataFrame(), None

    sp_path = os.path.join(DATA_DIR, f"Spurts-in-OI-auto-{d}.csv")
    bh_path = os.path.join(DATA_DIR, f"sec_bhavdata_full_{d}.csv")
    if not os.path.exists(sp_path) or not os.path.exists(bh_path):
        return pd.DataFrame(), d

    df_sp = pd.read_csv(sp_path)
    df_sp.columns = df_sp.columns.str.strip()
    sym_col = next((c for c in df_sp.columns if c.lower() == "symbol"), None)
    oi_col = next((c for c in df_sp.columns if ("chng" in c.lower() and "oi" in c.lower() and "%" in c) or c.lower() == "avginoi"), None)
    if not sym_col or not oi_col:
        return pd.DataFrame(), d

    df_sp[sym_col] = df_sp[sym_col].astype(str).str.strip().str.upper()
    df_sp = df_sp[~df_sp[sym_col].isin(INDEX_SYMBOLS)].copy()
    df_sp[oi_col] = pd.to_numeric(df_sp[oi_col], errors="coerce")

    df_b = pd.read_csv(bh_path)
    df_b.columns = df_b.columns.str.strip()
    df_b["SYMBOL"] = df_b["SYMBOL"].astype(str).str.strip().str.upper()
    df_b["SERIES"] = df_b["SERIES"].astype(str).str.strip().str.upper()
    df_b = df_b[df_b["SERIES"] == "EQ"].copy()
    for col in ("PREV_CLOSE", "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE", "DELIV_PER"):
        df_b[col] = pd.to_numeric(df_b[col], errors="coerce")
    df_b["Price % Chg"] = ((df_b["CLOSE_PRICE"] - df_b["PREV_CLOSE"]) / df_b["PREV_CLOSE"] * 100).round(2)

    df = pd.merge(
        df_sp[[sym_col, oi_col]],
        df_b[["SYMBOL", "CLOSE_PRICE", "PREV_CLOSE", "HIGH_PRICE", "LOW_PRICE", "Price % Chg", "DELIV_PER"]],
        left_on=sym_col,
        right_on="SYMBOL",
        how="inner",
    ).rename(columns={
        sym_col: "Symbol",
        oi_col: "OI % Chg",
        "CLOSE_PRICE": "Close",
        "PREV_CLOSE": "Prev Close",
        "HIGH_PRICE": "PDH",
        "LOW_PRICE": "PDL",
        "DELIV_PER": "Delivery %",
    }).drop(columns=["SYMBOL"])

    df = df.dropna(subset=["OI % Chg", "Price % Chg", "Close", "PDH", "PDL"]).copy()
    df = df[(df["Price % Chg"] > 0) & (df["OI % Chg"] != 0)].copy()
    df["Setup"] = df["OI % Chg"].apply(lambda v: "Long Build-up" if v > 0 else "Short Covering")
    if setup_type == "long_buildup":
        df = df[df["Setup"] == "Long Build-up"].copy()
    elif setup_type == "short_covering":
        df = df[df["Setup"] == "Short Covering"].copy()

    day_range = (df["PDH"] - df["PDL"]).replace(0, float("nan"))
    df["Close Str %"] = (((df["Close"] - df["PDL"]) / day_range) * 100).clip(0, 100).round(1)
    df["Delivery %"] = df["Delivery %"].fillna(0)
    df = df[
        (df["OI % Chg"].abs() >= min_oi_pct) &
        (df["Delivery %"] >= min_delivery_pct) &
        (df["Close Str %"] >= min_close_str)
    ].copy()

    if df.empty:
        return pd.DataFrame(), d

    oi_pts = (df["OI % Chg"].abs().clip(0, 20) / 20.0) * 35.0
    prc_pts = (df["Price % Chg"].clip(0, 5) / 5.0) * 25.0
    cls_pts = (df["Close Str %"] / 100.0) * 25.0
    del_pts = (df["Delivery %"].clip(0, 60) / 60.0) * 15.0
    df["Buy Score"] = (oi_pts + prc_pts + cls_pts + del_pts).round(1)

    nifty_chg = _nifty_day_change(d)
    df["Prob %"] = df.apply(
        lambda r: compute_setup_probability(
            r["Buy Score"], r["Price % Chg"], r["Close Str %"], r["Delivery %"], nifty_chg=nifty_chg, is_sell=False
        ),
        axis=1,
    )
    df["Grade"] = df["Prob %"].apply(lambda p: "🔥 A+ Setup" if p >= 68 else ("✅ Strong" if p >= 58 else "🟡 Watchlist"))

    max_loss_rs = capital * (risk_per_trade_pct / 100.0)
    df["Trigger (PDH+)"] = (df["PDH"] * 1.0005).round(2)
    raw_sl = (df["Trigger (PDH+)"] - df["PDL"]) * 0.5
    max_sl = df["Trigger (PDH+)"] * (max_risk_pct / 100.0)
    sl_dist = raw_sl.combine(max_sl, min).clip(lower=0.05)

    df["SL"] = (df["Trigger (PDH+)"] - sl_dist).round(2)
    df["Risk/Sh"] = (df["Trigger (PDH+)"] - df["SL"]).round(2)
    df["T1 (1:1.5)"] = (df["Trigger (PDH+)"] + df["Risk/Sh"] * 1.5).round(2)
    df["T2 (1:2.5)"] = (df["Trigger (PDH+)"] + df["Risk/Sh"] * 2.5).round(2)
    df["SL %"] = (df["Risk/Sh"] / df["Trigger (PDH+)"] * 100).round(2)
    df["Qty (Risk)"] = (max_loss_rs / df["Risk/Sh"]).fillna(0).astype(int)
    df["Note"] = df["Price % Chg"].apply(lambda p: "⚠️ Extended (+5%+), wait pullback" if p >= 5.0 else "Breakout/VWAP ready")

    df = df.sort_values(by=["Prob %", "Buy Score", "OI % Chg"], ascending=False).head(top_n).reset_index(drop=True)
    return df, d


def format_buy_setups_telegram(df_buy: pd.DataFrame, data_date_str: str, max_loss_rs: float = 1000.0) -> str:
    msg = f"⚡ *Intraday BUY Setup Watchlist*\n"
    msg += f"_(Based on `{data_date_str}` EOD | Risk/trade: ₹{max_loss_rs:,.0f})_\n\n"
    for _, r in df_buy.iterrows():
        ext = " ⚠️" if float(r.get("Price % Chg", 0)) >= 5.0 else ""
        prob_txt = f" | Prob `{int(r['Prob %'])}%`" if "Prob %" in r else ""
        msg += (
            f"• *{r['Symbol']}* ({r['Setup']}{prob_txt} | Score `{r['Buy Score']}`){ext}\n"
            f"  Trig: `{r['Trigger (PDH+)']}` | SL: `{r['SL']}` | T1: `{r['T1 (1:1.5)']}` | T2: `{r['T2 (1:2.5)']}` | Qty: `{int(r['Qty (Risk)'])}`\n"
        )
    msg += "\n_Enter only after 9:30 AM when 5m candle closes above Trigger + VWAP._"
    return msg


def fetch_live_quote_vwap(symbol: str) -> dict | None:
    """Fetch 5m candle LTP + exact VWAP (primary: yfinance; fallback: Fyers API v3)."""
    try:
        import yfinance as yf
        ticker = yf.Ticker(f"{symbol.upper()}.NS")
        hist = ticker.history(period="1d", interval="5m")
        if hist is not None and not hist.empty:
            ltp = float(hist["Close"].iloc[-1])
            day_high = float(hist["High"].max())
            day_low = float(hist["Low"].min())
            tp = (hist["High"] + hist["Low"] + hist["Close"]) / 3.0
            vol_sum = float(hist["Volume"].sum())
            vwap = float((tp * hist["Volume"]).sum() / vol_sum) if vol_sum > 0 else ltp
            candle_time = hist.index[-1].strftime("%H:%M")
            return {
                "symbol": symbol.upper(),
                "ltp": round(ltp, 2),
                "vwap": round(vwap, 2),
                "day_high": round(day_high, 2),
                "day_low": round(day_low, 2),
                "candle_time": candle_time,
                "source": "yfinance",
            }
    except Exception:
        pass
    try:
        from fyers_fallback import fetch_fyers_quote_vwap
        return fetch_fyers_quote_vwap(symbol)
    except Exception:
        return None


def check_live_buy_triggers(
    df_buy: pd.DataFrame,
    send_telegram: bool = True,
    only_market_hours: bool = True,
) -> tuple[pd.DataFrame, list[str]]:
    if df_buy is None or df_buy.empty:
        return pd.DataFrame(), []

    open_now, status_msg = is_market_hours()
    if only_market_hours and not open_now:
        return pd.DataFrame(), [f"Skipped live stock check: {status_msg}"]

    state = load_alert_state()
    state_changed = False
    events = []
    rows = []

    for _, r in df_buy.iterrows():
        sym = str(r["Symbol"]).upper()
        trig = float(r["Trigger (PDH+)"])
        sl = float(r["SL"])
        t1 = float(r["T1 (1:1.5)"])
        t2 = float(r["T2 (1:2.5)"])
        qty = int(r["Qty (Risk)"])

        try:
            q = fetch_live_quote_vwap(sym)
        except Exception as e:
            rows.append({"Symbol": sym, "LTP": None, "VWAP": None, "Trigger": trig, "SL": sl, "T1": t1, "T2": t2, "Status": f"Error: {e}", "Time": "-"})
            continue

        if not q:
            rows.append({"Symbol": sym, "LTP": None, "VWAP": None, "Trigger": trig, "SL": sl, "T1": t1, "T2": t2, "Status": "No intraday data", "Time": "-"})
            continue

        ltp = q["ltp"]
        vwap = q["vwap"]
        sym_state = state.setdefault("stocks", {}).setdefault(sym, {})

        # Determine live status & new alert transitions
        alert_msg = None
        if ltp >= t2 and sym_state.get("BREAKOUT") and not sym_state.get("T2_HIT"):
            sym_state["T2_HIT"] = datetime.now().strftime("%H:%M:%S")
            state_changed = True
            alert_msg = (
                f"🏆 *T2 HIT: {sym}*\n"
                f"LTP: `{ltp}` | T2: `{t2}` | Trigger: `{trig}`\n"
                f"_Consider booking full target / tight trailing SL._"
            )
            status = "🏆 T2 HIT"
        elif ltp >= t1 and sym_state.get("BREAKOUT") and not sym_state.get("T1_HIT"):
            sym_state["T1_HIT"] = datetime.now().strftime("%H:%M:%S")
            state_changed = True
            alert_msg = (
                f"🎯 *T1 HIT (1:1.5): {sym}*\n"
                f"LTP: `{ltp}` | T1: `{t1}` | Next T2: `{t2}`\n"
                f"_Book 50% profit & move SL to cost (`{trig}`)._"
            )
            status = "🎯 T1 HIT"
        elif ltp <= sl and sym_state.get("BREAKOUT") and not sym_state.get("SL_HIT"):
            sym_state["SL_HIT"] = datetime.now().strftime("%H:%M:%S")
            state_changed = True
            alert_msg = (
                f"🔴 *SL HIT: {sym}*\n"
                f"LTP: `{ltp}` | SL: `{sl}` | Trigger: `{trig}`\n"
                f"_Exit / setup invalidated._"
            )
            status = "🔴 SL HIT"
        elif ltp >= trig and ltp >= vwap and not sym_state.get("BREAKOUT"):
            sym_state["BREAKOUT"] = datetime.now().strftime("%H:%M:%S")
            state_changed = True
            prob_txt = f" | Prob: `{int(r['Prob %'])}%`" if "Prob %" in r and pd.notna(r["Prob %"]) else ""
            alert_msg = (
                f"🟢 *NEW BUY SETUP TRIGGERED: {sym}*\n"
                f"LTP: `{ltp}` | VWAP: `{vwap}` | Time: `{q['candle_time']}`{prob_txt}\n"
                f"Trigger (PDH+): `{trig}` | SL: `{sl}`\n"
                f"T1 (1:1.5): `{t1}` | T2 (1:2.5): `{t2}` | Qty: `{qty}`\n"
                f"_Confirm 5m candle close above Trigger + VWAP._"
            )
            status = "🟢 BREAKOUT TRIGGERED"
        elif sym_state.get("SL_HIT"):
            status = "🔴 SL HIT"
        elif sym_state.get("T2_HIT"):
            status = "🏆 T2 HIT"
        elif sym_state.get("T1_HIT"):
            status = "🎯 T1 HIT"
        elif sym_state.get("BREAKOUT"):
            status = "🟢 BREAKOUT ACTIVE"
        elif ltp >= trig and ltp < vwap:
            status = "🟡 Above PDH, Below VWAP"
        else:
            dist_pct = ((trig - ltp) / trig) * 100
            status = f"⏳ WAIT ({dist_pct:.2f}% below PDH)"

        if alert_msg:
            events.append(alert_msg)
            if send_telegram:
                from telegram_utils import send_telegram_message
                tg_res = send_telegram_message(alert_msg)
                events.append(f"Telegram ({sym}): {tg_res}")

        rows.append({
            "Symbol": sym,
            "LTP": ltp,
            "VWAP": vwap,
            "Trigger": trig,
            "SL": sl,
            "T1": t1,
            "T2": t2,
            "Status": status,
            "Time": q["candle_time"],
        })
        time.sleep(0.2)

    if state_changed:
        save_alert_state(state)

    return pd.DataFrame(rows), events


def _suggest_option_play(direction: str, vix: float | None = None, is_index: bool = False) -> str:
    """Suggest sensible option structure based on direction and India VIX."""
    high_vix = vix is not None and vix >= 18.0
    if direction == "BTST":
        if high_vix:
            return "Bull Call Spread / PE Credit Spread (High VIX)"
        return "ITM/ATM CE Buy (0.55–0.70Δ) or Bull Call Spread" if is_index else "ATM/1-ITM CE Buy (Next Expiry) or Bull Call Spread"
    else:
        if high_vix:
            return "Bear Put Spread / CE Credit Spread (High VIX)"
        return "ITM/ATM PE Buy (0.55–0.70Δ) or Bear Put Spread" if is_index else "ATM/1-ITM PE Buy (Next Expiry) or Bear Put Spread"


def _load_latest_vix(date_str: str | None = None) -> float | None:
    d = date_str or _find_latest_date_str("indices_", ".csv")
    if not d:
        return None
    p = os.path.join(DATA_DIR, f"indices_{d}.csv")
    if not os.path.exists(p):
        return None
    try:
        df_i = pd.read_csv(p)
        df_i.columns = df_i.columns.str.strip()
        row = df_i[df_i["index"] == "INDIA VIX"]
        if not row.empty:
            val = pd.to_numeric(row["last"].iloc[0], errors="coerce")
            return None if pd.isna(val) else float(val)
    except Exception:
        return None
    return None


def build_btst_stbt_eod(
    date_str: str | None = None,
    min_oi_pct: float = 4.0,
    top_n: int = 5,
    vix: float | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, str | None, float | None]:
    """Zero-API-call BTST/STBT scanner using saved EOD Spurts + Bhavdata + Indices."""
    d = date_str or _find_latest_date_str("sec_bhavdata_full_", ".csv")
    if not d:
        return pd.DataFrame(), pd.DataFrame(), None, vix

    sp_path = os.path.join(DATA_DIR, f"Spurts-in-OI-auto-{d}.csv")
    bh_path = os.path.join(DATA_DIR, f"sec_bhavdata_full_{d}.csv")
    if not os.path.exists(sp_path) or not os.path.exists(bh_path):
        return pd.DataFrame(), pd.DataFrame(), d, vix

    if vix is None:
        vix = _load_latest_vix(d)
    nifty_chg = _nifty_day_change(d)

    df_sp = pd.read_csv(sp_path)
    df_sp.columns = df_sp.columns.str.strip()
    sym_col = next((c for c in df_sp.columns if c.lower() == "symbol"), None)
    oi_col = next((c for c in df_sp.columns if ("chng" in c.lower() and "oi" in c.lower() and "%" in c) or c.lower() == "avginoi"), None)
    if not sym_col or not oi_col:
        return pd.DataFrame(), pd.DataFrame(), d, vix

    df_sp[sym_col] = df_sp[sym_col].astype(str).str.strip().str.upper()
    df_sp = df_sp[~df_sp[sym_col].isin(INDEX_SYMBOLS)].copy()
    df_sp[oi_col] = pd.to_numeric(df_sp[oi_col], errors="coerce")

    df_b = pd.read_csv(bh_path)
    df_b.columns = df_b.columns.str.strip()
    df_b["SYMBOL"] = df_b["SYMBOL"].astype(str).str.strip().str.upper()
    df_b["SERIES"] = df_b["SERIES"].astype(str).str.strip().str.upper()
    df_b = df_b[df_b["SERIES"] == "EQ"].copy()
    for col in ("PREV_CLOSE", "OPEN_PRICE", "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE", "AVG_PRICE", "DELIV_PER"):
        if col in df_b.columns:
            df_b[col] = pd.to_numeric(df_b[col], errors="coerce")
    df_b["Price % Chg"] = ((df_b["CLOSE_PRICE"] - df_b["PREV_CLOSE"]) / df_b["PREV_CLOSE"] * 100).round(2)

    df = pd.merge(
        df_sp[[sym_col, oi_col]],
        df_b[["SYMBOL", "CLOSE_PRICE", "AVG_PRICE", "HIGH_PRICE", "LOW_PRICE", "Price % Chg", "DELIV_PER"]],
        left_on=sym_col,
        right_on="SYMBOL",
        how="inner",
    ).rename(columns={
        sym_col: "Symbol",
        oi_col: "OI % Chg",
        "CLOSE_PRICE": "Close",
        "AVG_PRICE": "VWAP (Avg)",
        "HIGH_PRICE": "Day High",
        "LOW_PRICE": "Day Low",
        "DELIV_PER": "Delivery %",
    }).drop(columns=["SYMBOL"])

    df = df.dropna(subset=["OI % Chg", "Price % Chg", "Close", "Day High", "Day Low"]).copy()
    rng = (df["Day High"] - df["Day Low"]).replace(0, float("nan"))
    df["Close Str %"] = (((df["Close"] - df["Day Low"]) / rng) * 100).clip(0, 100).round(1)
    df["Delivery %"] = df["Delivery %"].fillna(0)
    df["VWAP (Avg)"] = df["VWAP (Avg)"].fillna(df["Close"])

    # BTST: Strong close near high (>=75%), above AVG/VWAP, positive move, OI spurt
    btst = df[
        (df["OI % Chg"].abs() >= min_oi_pct) &
        (df["Price % Chg"] >= 0.4) &
        (df["Close Str %"] >= 75.0) &
        (df["Close"] >= df["VWAP (Avg)"])
    ].copy()
    if not btst.empty:
        btst["Setup"] = btst["OI % Chg"].apply(lambda v: "Long Build-up" if v > 0 else "Short Covering")
        base_b = (
            (btst["OI % Chg"].abs().clip(0, 20) / 20.0) * 35.0
            + (btst["Price % Chg"].clip(0, 5) / 5.0) * 20.0
            + (btst["Close Str %"] / 100.0) * 30.0
            + (btst["Delivery %"].clip(0, 60) / 60.0) * 15.0
        )
        btst["Prob %"] = [
            compute_setup_probability(bs, pr, cs, dl, nifty_chg=nifty_chg, is_sell=False)
            for bs, pr, cs, dl in zip(base_b, btst["Price % Chg"], btst["Close Str %"], btst["Delivery %"])
        ]
        btst["Option Play"] = _suggest_option_play("BTST", vix=vix, is_index=False)
        btst["Risk Note"] = btst["Price % Chg"].apply(lambda p: "⚠️ Extended (+5%+)" if p >= 5.0 else "Clean close near high")
        btst = btst.sort_values(by=["Prob %", "Close Str %", "OI % Chg"], ascending=[False, False, False]).head(top_n).reset_index(drop=True)

    # STBT: Weak close near low (<=25%), below AVG/VWAP, negative move, OI spurt
    stbt = df[
        (df["OI % Chg"].abs() >= min_oi_pct) &
        (df["Price % Chg"] <= -0.4) &
        (df["Close Str %"] <= 25.0) &
        (df["Close"] <= df["VWAP (Avg)"])
    ].copy()
    if not stbt.empty:
        stbt["Setup"] = stbt["OI % Chg"].apply(lambda v: "Short Build-up" if v > 0 else "Long Unwinding")
        base_s = (
            (stbt["OI % Chg"].abs().clip(0, 20) / 20.0) * 35.0
            + (stbt["Price % Chg"].abs().clip(0, 5) / 5.0) * 20.0
            + ((100.0 - stbt["Close Str %"]) / 100.0) * 30.0
            + (stbt["Delivery %"].clip(0, 60) / 60.0) * 15.0
        )
        stbt["Prob %"] = [
            compute_setup_probability(bs, pr, cs, dl, nifty_chg=nifty_chg, is_sell=True)
            for bs, pr, cs, dl in zip(base_s, stbt["Price % Chg"], stbt["Close Str %"], stbt["Delivery %"])
        ]
        stbt["Option Play"] = _suggest_option_play("STBT", vix=vix, is_index=False)
        stbt["Risk Note"] = stbt["Price % Chg"].apply(lambda p: "⚠️ Extended (-5%-)" if p <= -5.0 else "Clean close near low")
        stbt = stbt.sort_values(by=["Prob %", "Close Str %", "OI % Chg"], ascending=[False, True, False]).head(top_n).reset_index(drop=True)

    return btst, stbt, d, vix


def build_btst_stbt_live(top_n: int = 5, session=None) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Live 3:15 PM scan using NSE OI Spurts + Option Chain VIX/PCR + yfinance 5m VWAP."""
    s = session or get_nse_session()
    idx_info = fetch_indices_and_vix_with_fallback(s)
    vix = idx_info.get("vix")
    nifty_info = idx_info.get("main_indices", {}).get("NIFTY 50", {})
    nifty_chg = nifty_info.get("pChange")

    oc_resp = s.get("https://www.nseindia.com/api/live-analysis-oi-spurts-underlyings", timeout=12)
    oc_resp.raise_for_status()
    sp_data = oc_resp.json().get("data", [])
    if not sp_data:
        return pd.DataFrame(), pd.DataFrame(), {"vix": vix, "nifty_chg": nifty_chg}

    df_sp = pd.DataFrame(sp_data)
    df_sp["symbol"] = df_sp["symbol"].astype(str).str.strip().str.upper()
    df_sp = df_sp[~df_sp["symbol"].isin(INDEX_SYMBOLS)].copy()
    df_sp["avgInOI"] = pd.to_numeric(df_sp["avgInOI"], errors="coerce")
    df_sp = df_sp.dropna(subset=["avgInOI"])
    candidates = df_sp.reindex(df_sp["avgInOI"].abs().sort_values(ascending=False).index).head(18)

    import yfinance as yf
    btst_rows = []
    stbt_rows = []
    for _, r in candidates.iterrows():
        sym = r["symbol"]
        oi_chg = float(r["avgInOI"])
        try:
            t = yf.Ticker(f"{sym}.NS")
            hist = t.history(period="2d", interval="5m")
            if hist is None or hist.empty:
                continue
            dates = sorted(set(hist.index.date))
            today_df = hist[hist.index.date == dates[-1]]
            prev_df = hist[hist.index.date == dates[-2]] if len(dates) >= 2 else pd.DataFrame()
            if today_df.empty:
                continue
            ltp = float(today_df["Close"].iloc[-1])
            prev_close = float(prev_df["Close"].iloc[-1]) if not prev_df.empty else float(today_df["Open"].iloc[0])
            day_high = float(today_df["High"].max())
            day_low = float(today_df["Low"].min())
            tp = (today_df["High"] + today_df["Low"] + today_df["Close"]) / 3.0
            vol_sum = float(today_df["Volume"].sum())
            vwap = float((tp * today_df["Volume"]).sum() / vol_sum) if vol_sum > 0 else ltp
            if day_high <= day_low or prev_close <= 0:
                continue
            prc_chg = round((ltp - prev_close) / prev_close * 100.0, 2)
            close_str = round(max(0.0, min(100.0, (ltp - day_low) / (day_high - day_low) * 100.0)), 1)

            row_base = {
                "Symbol": sym,
                "OI % Chg": round(oi_chg, 2),
                "Price % Chg": prc_chg,
                "Close": round(ltp, 2),
                "VWAP (Avg)": round(vwap, 2),
                "Day High": round(day_high, 2),
                "Day Low": round(day_low, 2),
                "Close Str %": close_str,
            }

            if prc_chg >= 0.4 and close_str >= 75.0 and ltp >= vwap:
                bs = (min(abs(oi_chg), 20.0) / 20.0) * 35.0 + (min(prc_chg, 5.0) / 5.0) * 25.0 + (close_str / 100.0) * 30.0 + 10.0
                row_base["Setup"] = "Long Build-up" if oi_chg > 0 else "Short Covering"
                row_base["Prob %"] = compute_setup_probability(bs, prc_chg, close_str, 40.0, nifty_chg=nifty_chg, is_sell=False)
                row_base["Option Play"] = _suggest_option_play("BTST", vix=vix, is_index=False)
                row_base["Risk Note"] = "⚠️ Extended (+5%+)" if prc_chg >= 5.0 else "Above VWAP near high"
                btst_rows.append(row_base)
            elif prc_chg <= -0.4 and close_str <= 25.0 and ltp <= vwap:
                bs = (min(abs(oi_chg), 20.0) / 20.0) * 35.0 + (min(abs(prc_chg), 5.0) / 5.0) * 25.0 + ((100.0 - close_str) / 100.0) * 30.0 + 10.0
                row_base["Setup"] = "Short Build-up" if oi_chg > 0 else "Long Unwinding"
                row_base["Prob %"] = compute_setup_probability(bs, prc_chg, close_str, 40.0, nifty_chg=nifty_chg, is_sell=True)
                row_base["Option Play"] = _suggest_option_play("STBT", vix=vix, is_index=False)
                row_base["Risk Note"] = "⚠️ Extended (-5%-)" if prc_chg <= -5.0 else "Below VWAP near low"
                stbt_rows.append(row_base)
            time.sleep(0.15)
        except Exception:
            continue

    df_btst = pd.DataFrame(btst_rows).sort_values("Prob %", ascending=False).head(top_n).reset_index(drop=True) if btst_rows else pd.DataFrame()
    df_stbt = pd.DataFrame(stbt_rows).sort_values("Prob %", ascending=False).head(top_n).reset_index(drop=True) if stbt_rows else pd.DataFrame()
    return df_btst, df_stbt, {"vix": vix, "nifty_chg": nifty_chg, "nifty_spot": nifty_info.get("last"), "time": datetime.now().strftime("%H:%M")}


def format_btst_stbt_telegram(df_btst: pd.DataFrame, df_stbt: pd.DataFrame, label: str, vix: float | None = None, nifty_chg: float | None = None) -> str:
    vix_txt = f"{vix:.2f}" if vix is not None else "-"
    n_txt = f"{nifty_chg:+.2f}%" if nifty_chg is not None else "-"
    msg = f"🌙 *BTST / STBT 3:15 PM Options Scan ({label})*\n"
    msg += f"_India VIX: `{vix_txt}` | NIFTY: `{n_txt}`_\n"

    msg += "\n🟢 *Top BTST (Bullish Overnight):*\n"
    if df_btst is not None and not df_btst.empty:
        for _, r in df_btst.iterrows():
            msg += f"• *{r['Symbol']}* | Prob `{int(r['Prob %'])}%` | `{r['Setup']}` | Close `{r['Close']}` (`{r['Price % Chg']:+.2f}%`) | Str `{r['Close Str %']}%`\n"
    else:
        msg += "_No strong BTST setups right now._\n"

    msg += "\n🔴 *Top STBT (Bearish Overnight):*\n"
    if df_stbt is not None and not df_stbt.empty:
        for _, r in df_stbt.iterrows():
            msg += f"• *{r['Symbol']}* | Prob `{int(r['Prob %'])}%` | `{r['Setup']}` | Close `{r['Close']}` (`{r['Price % Chg']:+.2f}%`) | Str `{r['Close Str %']}%`\n"
    else:
        msg += "_No strong STBT setups right now._\n"

    msg += "\n_Use defined-risk spreads if VIX > 18 or avoid huge overnight gap risk. Exit at 9:15–9:45 AM._"
    return msg


def run_cli_monitor(symbol: str = "NIFTY", poll_seconds: int = 120, send_telegram: bool = False, ignore_market_hours: bool = False, watch_buys: bool = True):
    poll_seconds = max(60, int(poll_seconds))
    last_verdict = None
    last_pcr = None
    waiting_logged = False

    print(f"📡 Free NSE Live Monitor started for {symbol} (poll every {poll_seconds}s during Mon–Fri 09:00–15:40 IST). Ctrl+C to stop.")
    while True:
        try:
            open_now, status_msg = is_market_hours()
            if not open_now and not ignore_market_hours:
                if not waiting_logged:
                    print(f"⏸️ [{datetime.now().strftime('%H:%M:%S')}] {status_msg}. No calls will be made until market opens.")
                    waiting_logged = True
                time.sleep(60)
                continue
            waiting_logged = False

            s = get_nse_session()
            idx_info = fetch_indices_and_vix_with_fallback(s)
            oc = fetch_option_chain_with_fallback(symbol=symbol, session=s)
            bias = evaluate_live_bias(oc, idx_info)
            save_live_snapshot(oc, vix=idx_info.get("vix"), bias=bias, only_market_hours=not ignore_market_hours)

            src_tag = oc.get("source", "NSE Live")
            msg = (
                f"[{datetime.now().strftime('%H:%M:%S')}] {status_msg} [{src_tag}] | {symbol} ({oc['expiry']}) | "
                f"Spot: {oc['spot']} | VIX: {idx_info.get('vix')} | "
                f"PCR: {oc['pcr']} (Chg: {oc['chg_pcr']}) | "
                f"MaxPain: {oc['max_pain']} | Straddle: {oc['atm_straddle']} | "
                f"{bias['verdict']} (Score {bias['score']:+d})"
            )
            print(msg)

            should_alert = False
            if send_telegram:
                if last_verdict is not None and bias["verdict"] != last_verdict:
                    should_alert = True
                elif last_pcr is not None and oc["pcr"] is not None and abs(oc["pcr"] - last_pcr) >= 0.12:
                    should_alert = True
                elif last_verdict is None:
                    should_alert = True

            if should_alert:
                from telegram_utils import send_telegram_message
                tg_text = (
                    f"📡 *{symbol} Live Hint ({datetime.now().strftime('%H:%M')})*\n"
                    f"Spot: `{oc['spot']}` | VIX: `{idx_info.get('vix')}`\n"
                    f"PCR: `{oc['pcr']}` | Chg-OI PCR: `{oc['chg_pcr']}`\n"
                    f"Max Pain: `{oc['max_pain']}` | ATM Straddle: `{oc['atm_straddle']}`\n"
                    f"Bias: *{bias['verdict']}* (score `{bias['score']:+d}`)\n"
                )
                for r in bias["reasons"][:3]:
                    tg_text += f"• {r}\n"
                print("Telegram:", send_telegram_message(tg_text))

            # Watch Intraday BUY setup stocks for new Breakout / T1 / T2 / SL alerts
            if watch_buys:
                df_buy, src_date = build_buy_watchlist(top_n=10)
                if not df_buy.empty:
                    df_status, evs = check_live_buy_triggers(
                        df_buy,
                        send_telegram=send_telegram,
                        only_market_hours=not ignore_market_hours,
                    )
                    for e in evs:
                        print("  ALERT:", e.replace("\n", " | "))
                    if not df_status.empty:
                        active = df_status[df_status["Status"].str.contains("BREAKOUT|T1|T2|SL", na=False)]
                        if not active.empty:
                            print(f"  Active setups ({src_date}): " + ", ".join(f"{r['Symbol']}={r['Status']}" for _, r in active.iterrows()))

            # Automatic 3:15 PM BTST / STBT scan (once per day between 15:12 and 15:25 IST)
            now_dt = datetime.now()
            hm = (now_dt.hour, now_dt.minute)
            if (15, 12) <= hm <= (15, 25):
                state_bt = load_alert_state(now_dt)
                bt_key = f"BTST_315PM_{now_dt.strftime('%d%m%Y')}"
                if not state_bt.get(bt_key):
                    print("🌙 Running 3:15 PM BTST/STBT Options Scan...")
                    df_btst, df_stbt, meta = build_btst_stbt_live(top_n=5, session=s)
                    bt_msg = format_btst_stbt_telegram(
                        df_btst, df_stbt, label=f"Live {meta.get('time', '15:15')}", vix=meta.get("vix"), nifty_chg=meta.get("nifty_chg")
                    )
                    print(bt_msg)
                    if send_telegram:
                        from telegram_utils import send_telegram_message
                        print("Telegram (BTST/STBT):", send_telegram_message(bt_msg))
                    try:
                        from gsheets_sync import sync_btst_stbt_to_gsheet
                        gs_res = sync_btst_stbt_to_gsheet(
                            df_btst, df_stbt,
                            date_label=now_dt.strftime("%d-%m-%Y"),
                            mode_label=f"Live {meta.get('time', '15:15')}",
                            vix=meta.get("vix"),
                            nifty_chg=meta.get("nifty_chg"),
                        )
                        print("Google Sheet (BTST/STBT):", gs_res)
                    except Exception as ge:
                        print("Google Sheet skip/err:", ge)
                    state_bt[bt_key] = now_dt.strftime("%H:%M:%S")
                    save_alert_state(state_bt, now_dt)

            last_verdict = bias["verdict"]
            last_pcr = oc["pcr"]
        except KeyboardInterrupt:
            print("\nStopped by user.")
            break
        except Exception as e:
            print(f"⚠️ Poll error: {e}")

        time.sleep(poll_seconds)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Free NSE Live Market Hint Monitor (polite polling)")
    parser.add_argument("--symbol", default="NIFTY", choices=list(INDEX_DISPLAY_MAP.keys()))
    parser.add_argument("--poll", type=int, default=120, help="Seconds between polls (min 60)")
    parser.add_argument("--once", action="store_true", help="Fetch once and exit")
    parser.add_argument("--force", action="store_true", help="Run even outside market hours (Mon-Fri 09:00-15:40 IST)")
    parser.add_argument("--telegram", action="store_true", help="Send Telegram alerts on bias/PCR shift and new BUY triggers")
    parser.add_argument("--no-buys", action="store_true", help="Disable watching Intraday BUY setup stocks")
    args = parser.parse_args()

    open_now, status_msg = is_market_hours()
    if args.once:
        if not open_now and not args.force:
            print(f"⏸️ {status_msg}. Skipping NSE call (use --force to fetch once anyway).")
        else:
            s = get_nse_session()
            idx_info = fetch_indices_and_vix_with_fallback(s)
            oc = fetch_option_chain_with_fallback(symbol=args.symbol, session=s)
            bias = evaluate_live_bias(oc, idx_info)
            save_live_snapshot(oc, vix=idx_info.get("vix"), bias=bias, only_market_hours=not args.force)
            print(f"Symbol: {oc['symbol']} | Expiry: {oc['expiry']} | Time: {oc['timestamp']}")
            print(f"Spot: {oc['spot']} | VIX: {idx_info.get('vix')} ({idx_info.get('vix_chg')}%)")
            print(f"PCR: {oc['pcr']} | Chg-OI PCR: {oc['chg_pcr']} | Max Pain: {oc['max_pain']} | ATM {oc['atm_strike']} Straddle: {oc['atm_straddle']}")
            print(f"Verdict: {bias['verdict']} (Score: {bias['score']:+d})")
            for r in bias["reasons"]:
                print(" -", r)
            if not args.no_buys:
                df_buy, src_date = build_buy_watchlist(top_n=10)
                if not df_buy.empty:
                    df_status, evs = check_live_buy_triggers(df_buy, send_telegram=args.telegram, only_market_hours=not args.force)
                    print(f"\nLive BUY Watchlist ({src_date}):")
                    if not df_status.empty:
                        print(df_status.to_string(index=False))
                    for e in evs:
                        print("ALERT:", e)
    else:
        run_cli_monitor(
            symbol=args.symbol,
            poll_seconds=args.poll,
            send_telegram=args.telegram,
            ignore_market_hours=args.force,
            watch_buys=not args.no_buys,
        )
