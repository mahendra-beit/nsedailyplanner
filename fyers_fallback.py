import argparse
import base64
import http.server
import json
import os
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime

import pandas as pd
import pyotp
import requests
from dotenv import load_dotenv
from fyers_apiv3 import fyersModel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, ".env")
TOKEN_PATH = os.path.join(BASE_DIR, "fyers_token.json")
COOLDOWN_PATH = os.path.join(BASE_DIR, ".fyers_cooldown.json")
TOTP_COOLDOWN_SEC = 600  # 10 min backoff after rate-limit/failure so polls never spam Fyers

load_dotenv(ENV_PATH)

FYERS_INDEX_MAP = {
    "NIFTY": "NSE:NIFTY50-INDEX",
    "BANKNIFTY": "NSE:NIFTYBANK-INDEX",
    "FINNIFTY": "NSE:FINNIFTY-INDEX",
    "MIDCPNIFTY": "NSE:MIDCPNIFTY-INDEX",
}

FYERS_SECTOR_MAP = {
    "NIFTY BANK": "NSE:NIFTYBANK-INDEX",
    "NIFTY IT": "NSE:NIFTYIT-INDEX",
    "NIFTY AUTO": "NSE:NIFTYAUTO-INDEX",
    "NIFTY PHARMA": "NSE:NIFTYPHARMA-INDEX",
    "NIFTY FMCG": "NSE:NIFTYFMCG-INDEX",
    "NIFTY METAL": "NSE:NIFTYMETAL-INDEX",
    "NIFTY ENERGY": "NSE:NIFTYENERGY-INDEX",
    "NIFTY REALTY": "NSE:NIFTYREALTY-INDEX",
    "NIFTY PSU BANK": "NSE:NIFTYPSUBANK-INDEX",
    "NIFTY FIN SERVICE": "NSE:FINNIFTY-INDEX",
}

FYERS_NAME_TO_DISPLAY = {
    "NSE:NIFTY50-INDEX": "NIFTY 50",
    "NSE:NIFTYBANK-INDEX": "NIFTY BANK",
    "NSE:FINNIFTY-INDEX": "NIFTY FIN SERVICE",
    "NSE:MIDCPNIFTY-INDEX": "NIFTY MIDCAP SELECT",
    "NSE:INDIAVIX-INDEX": "INDIA VIX",
}


def _get_env_or_secret(key: str, default: str = "") -> str:
    val = os.getenv(key, "").strip()
    if val:
        return val
    try:
        import streamlit as st
        sv = st.secrets.get(key, "")
        if sv:
            return str(sv).strip()
    except Exception:
        pass
    return default


def _cfg() -> dict:
    load_dotenv(ENV_PATH, override=True)
    return {
        "app_id": _get_env_or_secret("FYERS_APP_ID"),
        "secret_key": _get_env_or_secret("FYERS_SECRET_KEY"),
        "redirect_uri": _get_env_or_secret("FYERS_REDIRECT_URI", "http://127.0.0.1:8787/fyers/callback"),
        "totp_key": _get_env_or_secret("TOTP_KEY"),
        "client_id": _get_env_or_secret("FYERS_CLIENT_ID"),
        "pin": _get_env_or_secret("FYERS_PIN"),
    }


def _b64(val: str) -> str:
    return base64.b64encode(str(val).encode("utf-8")).decode("utf-8")


def _load_cached_token() -> dict | None:
    if not os.path.exists(TOKEN_PATH):
        return None
    try:
        with open(TOKEN_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("date") == datetime.now().strftime("%Y-%m-%d") and data.get("access_token"):
            return data
    except Exception:
        return None
    return None


def _save_token(access_token: str, method: str) -> None:
    payload = {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "saved_at": datetime.now().strftime("%H:%M:%S"),
        "method": method,
        "access_token": access_token,
    }
    with open(TOKEN_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)


def _exchange_auth_code(auth_code: str, cfg: dict) -> str:
    session = fyersModel.SessionModel(
        client_id=cfg["app_id"],
        secret_key=cfg["secret_key"],
        redirect_uri=cfg["redirect_uri"],
        response_type="code",
        grant_type="authorization_code",
    )
    session.set_token(auth_code)
    resp = session.generate_token()
    if resp.get("s") != "ok" or not resp.get("access_token"):
        raise RuntimeError(f"Token exchange failed: {resp.get('message', resp)}")
    return resp["access_token"]


def _in_totp_cooldown() -> tuple[bool, int]:
    if not os.path.exists(COOLDOWN_PATH):
        return False, 0
    try:
        with open(COOLDOWN_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        rem = int(d.get("retry_after", 0) - time.time())
        return (rem > 0), max(0, rem)
    except Exception:
        return False, 0


def _set_totp_cooldown(reason: str, seconds: int = TOTP_COOLDOWN_SEC) -> None:
    try:
        with open(COOLDOWN_PATH, "w", encoding="utf-8") as f:
            json.dump({"retry_after": time.time() + seconds, "reason": reason, "set_at": datetime.now().strftime("%H:%M:%S")}, f)
    except Exception:
        pass


def _clear_totp_cooldown() -> None:
    try:
        if os.path.exists(COOLDOWN_PATH):
            os.remove(COOLDOWN_PATH)
    except Exception:
        pass


def login_with_totp() -> str:
    """Automated Fyers v3 TOTP login using local .env credentials (never logs secrets)."""
    cfg = _cfg()
    missing = [k for k in ("app_id", "secret_key", "redirect_uri", "totp_key", "client_id", "pin") if not cfg[k]]
    if missing:
        raise ValueError(
            f"Missing in .env for TOTP login: {', '.join(k.upper() for k in missing)}. "
            "Fill FYERS_CLIENT_ID and FYERS_PIN locally in c:\\NSC\\.env, or use --login-browser."
        )

    app_base = cfg["app_id"].split("-")[0]
    app_type = cfg["app_id"].split("-")[1] if "-" in cfg["app_id"] else "100"

    sess = requests.Session()
    sess.headers.update({"Content-Type": "application/json", "Accept": "application/json"})

    # 1. Send login OTP request
    r1 = sess.post(
        "https://api-t2.fyers.in/vagator/v2/send_login_otp_v2",
        json={"fy_id": _b64(cfg["client_id"]), "app_id": "2"},
        timeout=15,
    )
    j1 = r1.json()
    if j1.get("s") != "ok" or "request_key" not in j1:
        msg = j1.get("message", str(r1.status_code))
        if "too many" in str(msg).lower() or r1.status_code == 429:
            _set_totp_cooldown(str(msg), seconds=900)
        raise RuntimeError(f"send_login_otp_v2 failed: {msg}")
    req_key = j1["request_key"]

    # 2. Verify TOTP (avoid edge of 30s window)
    if (30 - (int(time.time()) % 30)) < 3:
        time.sleep(4)
    totp_code = pyotp.TOTP(cfg["totp_key"]).now()
    r2 = sess.post(
        "https://api-t2.fyers.in/vagator/v2/verify_otp",
        json={"request_key": req_key, "otp": totp_code},
        timeout=15,
    )
    j2 = r2.json()
    if j2.get("s") != "ok" or "request_key" not in j2:
        raise RuntimeError(f"verify_otp failed: {j2.get('message', r2.status_code)}")
    req_key2 = j2["request_key"]

    # 3. Verify 4-digit PIN
    r3 = sess.post(
        "https://api-t2.fyers.in/vagator/v2/verify_pin_v2",
        json={"request_key": req_key2, "identity_type": "pin", "identifier": _b64(cfg["pin"])},
        timeout=15,
    )
    j3 = r3.json()
    if j3.get("s") != "ok" or not j3.get("data", {}).get("access_token"):
        raise RuntimeError(f"verify_pin_v2 failed: {j3.get('message', r3.status_code)}")
    trade_token = j3["data"]["access_token"]

    # 4. Request OAuth auth_code using trade bearer token
    r4 = sess.post(
        "https://api-t1.fyers.in/api/v3/token",
        headers={"Authorization": f"Bearer {trade_token}"},
        json={
            "fyers_id": cfg["client_id"],
            "app_id": app_base,
            "redirect_uri": cfg["redirect_uri"],
            "appType": app_type,
            "code_challenge": "",
            "state": "nsc_fallback",
            "scope": "",
            "nonce": "",
            "response_type": "code",
            "create_cookie": True,
        },
        timeout=15,
    )
    j4 = r4.json()
    auth_url = j4.get("Url") or j4.get("url")
    if not auth_url:
        raise RuntimeError(f"Fyers token endpoint did not return auth URL: {j4.get('message', r4.status_code)}")

    parsed = urllib.parse.urlparse(auth_url)
    qs = urllib.parse.parse_qs(parsed.query)
    auth_code = qs.get("auth_code", [None])[0]
    if not auth_code:
        raise RuntimeError("Could not extract auth_code from Fyers redirect URL.")

    access_token = _exchange_auth_code(auth_code, cfg)
    _save_token(access_token, method="totp")
    _clear_totp_cooldown()
    return access_token


def login_with_browser(timeout_sec: int = 180) -> str:
    """Official OAuth2 browser login catching callback at http://127.0.0.1:8787/fyers/callback."""
    cfg = _cfg()
    if not cfg["app_id"] or not cfg["secret_key"] or not cfg["redirect_uri"]:
        raise ValueError("Missing FYERS_APP_ID / FYERS_SECRET_KEY / FYERS_REDIRECT_URI in .env")

    parsed_redir = urllib.parse.urlparse(cfg["redirect_uri"])
    host = parsed_redir.hostname or "127.0.0.1"
    port = parsed_redir.port or 8787
    path_expected = parsed_redir.path or "/fyers/callback"

    result = {"auth_code": None, "error": None}
    done = threading.Event()

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            p = urllib.parse.urlparse(self.path)
            if p.path != path_expected:
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(p.query)
            code = qs.get("auth_code", [None])[0]
            if code:
                result["auth_code"] = code
                body = b"<h2>Fyers login complete! You can close this tab.</h2>"
                self.send_response(200)
            else:
                result["error"] = qs.get("message", ["Missing auth_code"])[0]
                body = b"<h2>Fyers login failed. Check terminal output.</h2>"
                self.send_response(400)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)
            done.set()

        def log_message(self, format, *args):
            return

    server = http.server.HTTPServer((host, port), CallbackHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    session = fyersModel.SessionModel(
        client_id=cfg["app_id"],
        secret_key=cfg["secret_key"],
        redirect_uri=cfg["redirect_uri"],
        response_type="code",
        state="nsc_browser",
    )
    auth_url = session.generate_authcode()
    print(f"Open this URL to log in to Fyers:\n{auth_url}\n")
    try:
        webbrowser.open(auth_url)
    except Exception:
        pass

    print(f"Waiting up to {timeout_sec}s on {cfg['redirect_uri']} ...")
    got = done.wait(timeout=timeout_sec)
    server.shutdown()
    server.server_close()

    if not got or not result["auth_code"]:
        raise RuntimeError(result["error"] or "Timed out waiting for Fyers OAuth callback.")

    access_token = _exchange_auth_code(result["auth_code"], cfg)
    _save_token(access_token, method="browser")
    _clear_totp_cooldown()
    return access_token


def get_fyers_client(auto_totp: bool = True):
    cfg = _cfg()
    if not cfg["app_id"] or not cfg["secret_key"]:
        return None

    cached = _load_cached_token()
    token = cached["access_token"] if cached else None

    if not token and auto_totp and cfg["totp_key"] and cfg["client_id"] and cfg["pin"]:
        in_cd, rem = _in_totp_cooldown()
        if in_cd:
            print(f"⏸️ Fyers auto-TOTP in cooldown ({rem}s remaining). Use --login-browser if needed right now.")
            return None
        try:
            token = login_with_totp()
        except Exception as e:
            _set_totp_cooldown(str(e), seconds=TOTP_COOLDOWN_SEC)
            print(f"⚠️ Fyers auto-TOTP login failed: {e}")
            return None

    if not token:
        return None

    return fyersModel.FyersModel(
        client_id=cfg["app_id"],
        is_async=False,
        token=token,
        log_path=BASE_DIR,
    )


def get_fyers_status() -> dict:
    cfg = _cfg()
    cached = _load_cached_token()
    in_cd, rem = _in_totp_cooldown()
    return {
        "configured": bool(cfg["app_id"] and cfg["secret_key"]),
        "totp_secret_set": bool(cfg["totp_key"]),
        "totp_ready": bool(cfg["app_id"] and cfg["secret_key"] and cfg["totp_key"] and cfg["client_id"] and cfg["pin"]),
        "client_id_set": bool(cfg["client_id"]),
        "pin_set": bool(cfg["pin"]),
        "token_valid": cached is not None,
        "token_date": cached.get("date") if cached else None,
        "token_saved_at": cached.get("saved_at") if cached else None,
        "token_method": cached.get("method") if cached else None,
        "totp_cooldown_sec": rem if in_cd else 0,
    }


def fetch_fyers_indices_and_vix(fyers=None) -> dict:
    """Drop-in fallback matching nse_live_monitor.fetch_indices_and_vix() schema."""
    client = fyers or get_fyers_client()
    if client is None:
        raise RuntimeError("Fyers client not authenticated. Run --login-browser or complete FYERS_CLIENT_ID & FYERS_PIN in .env.")

    all_syms = sorted(set(list(FYERS_NAME_TO_DISPLAY.keys()) + list(FYERS_SECTOR_MAP.values())))
    resp = client.quotes({"symbols": ",".join(all_syms)})
    if resp.get("s") != "ok":
        raise RuntimeError(f"Fyers quotes error: {resp.get('message', resp)}")

    by_sym = {}
    for item in resp.get("d", []):
        sym = item.get("n")
        v = item.get("v", {})
        if sym:
            by_sym[sym] = v

    vix_v = by_sym.get("NSE:INDIAVIX-INDEX", {})
    vix = round(float(vix_v["lp"]), 2) if vix_v.get("lp") is not None else None
    vix_chg = round(float(vix_v["chp"]), 2) if vix_v.get("chp") is not None else None

    main_indices = {}
    for f_sym, disp in FYERS_NAME_TO_DISPLAY.items():
        if disp == "INDIA VIX":
            continue
        v = by_sym.get(f_sym, {})
        if not v:
            continue
        main_indices[disp] = {
            "last": round(float(v["lp"]), 2) if v.get("lp") is not None else None,
            "pChange": round(float(v["chp"]), 2) if v.get("chp") is not None else None,
            "open": v.get("open_price"),
            "high": v.get("high_price"),
            "low": v.get("low_price"),
            "prevClose": v.get("prev_close_price"),
        }

    sectors = []
    for name, f_sym in FYERS_SECTOR_MAP.items():
        v = by_sym.get(f_sym, {})
        if not v:
            continue
        sectors.append({
            "Sector": name,
            "Last": round(float(v["lp"]), 2) if v.get("lp") is not None else None,
            "Change %": round(float(v["chp"]), 2) if v.get("chp") is not None else None,
        })
    sectors_df = pd.DataFrame(sectors)
    if not sectors_df.empty:
        sectors_df = sectors_df.sort_values("Change %", ascending=False).reset_index(drop=True)

    return {
        "timestamp": datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
        "vix": vix,
        "vix_chg": vix_chg,
        "main_indices": main_indices,
        "sectors_df": sectors_df,
        "source": "FYERS API v3 (Fallback)",
    }


def _compute_max_pain(strikes_data: list[dict]) -> float | None:
    if not strikes_data:
        return None
    strikes = [r["Strike"] for r in strikes_data]
    best = None
    best_strike = None
    for s_exp in strikes:
        pain = 0.0
        for r in strikes_data:
            k = r["Strike"]
            if s_exp > k:
                pain += (s_exp - k) * r["CE OI"]
            elif s_exp < k:
                pain += (k - s_exp) * r["PE OI"]
        if best is None or pain < best:
            best = pain
            best_strike = s_exp
    return best_strike


def fetch_fyers_option_chain(symbol: str = "NIFTY", strikecount: int = 12, fyers=None) -> dict:
    """Drop-in fallback matching nse_live_monitor.fetch_option_chain_summary() schema."""
    client = fyers or get_fyers_client()
    if client is None:
        raise RuntimeError("Fyers client not authenticated. Run --login-browser or complete FYERS_CLIENT_ID & FYERS_PIN in .env.")

    sym = symbol.upper()
    f_sym = FYERS_INDEX_MAP.get(sym, f"NSE:{sym}-EQ")
    resp = client.optionchain({"symbol": f_sym, "strikecount": strikecount, "timestamp": ""})
    if resp.get("s") != "ok":
        raise RuntimeError(f"Fyers optionchain error: {resp.get('message', resp)}")

    data = resp.get("data", {})
    chain = data.get("optionsChain", [])
    expiry_list = [e.get("date", "") for e in data.get("expiryData", []) if e.get("date")]
    selected_expiry = expiry_list[0] if expiry_list else "Current"

    spot = None
    by_strike = {}
    for row in chain:
        ot = row.get("option_type", "")
        if ot == "":
            if row.get("ltp") is not None:
                spot = round(float(row["ltp"]), 2)
            continue
        k = row.get("strike_price")
        if k is None or float(k) <= 0:
            continue
        k_int = int(round(float(k)))
        entry = by_strike.setdefault(k_int, {"CE": {}, "PE": {}})
        if ot in ("CE", "PE"):
            entry[ot] = row

    parsed_rows = []
    total_ce_oi = total_pe_oi = total_ce_chg = total_pe_chg = 0.0
    for strike in sorted(by_strike.keys()):
        ce = by_strike[strike]["CE"]
        pe = by_strike[strike]["PE"]
        ce_oi = float(ce.get("oi") or 0)
        pe_oi = float(pe.get("oi") or 0)
        ce_chg = float(ce.get("oich") or 0)
        pe_chg = float(pe.get("oich") or 0)
        ce_ltp = float(ce.get("ltp") or 0)
        pe_ltp = float(pe.get("ltp") or 0)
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
            "Strike": strike,
            "PE LTP": round(pe_ltp, 2),
            "PE Chg OI": int(round(pe_chg)),
            "PE OI": int(round(pe_oi)),
            "Zone Hint": zone,
        })

    if not parsed_rows:
        raise RuntimeError(f"Empty Fyers option chain for {f_sym}")

    df_all = pd.DataFrame(parsed_rows).sort_values("Strike").reset_index(drop=True)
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
    chg_pcr = round(total_pe_chg / total_ce_chg, 2) if (total_ce_chg > 0 and total_pe_chg > 0) else None
    top_res = df_all.sort_values("CE OI", ascending=False).head(3)[["Strike", "CE OI", "CE Chg OI", "CE LTP"]].reset_index(drop=True)
    top_sup = df_all.sort_values("PE OI", ascending=False).head(3)[["Strike", "PE OI", "PE Chg OI", "PE LTP"]].reset_index(drop=True)

    return {
        "symbol": sym,
        "expiry": selected_expiry,
        "expiries": expiry_list,
        "timestamp": datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
        "spot": spot,
        "pcr": pcr,
        "chg_pcr": chg_pcr,
        "total_ce_oi": int(round(total_ce_oi)),
        "total_pe_oi": int(round(total_pe_oi)),
        "total_ce_chg": int(round(total_ce_chg)),
        "total_pe_chg": int(round(total_pe_chg)),
        "atm_strike": atm_strike,
        "atm_straddle": atm_straddle,
        "max_pain": _compute_max_pain(parsed_rows),
        "top_resistance": top_res,
        "top_support": top_sup,
        "df_atm": df_atm,
        "df_all": df_all,
        "source": "FYERS API v3 (Fallback)",
    }


def fetch_fyers_quote_vwap(symbol: str, fyers=None) -> dict | None:
    """Real-time 5m candle LTP + exact VWAP from Fyers API v3 (uses latest available trading day)."""
    from datetime import timedelta
    client = fyers or get_fyers_client()
    if client is None:
        return None
    today_dt = datetime.now()
    range_from = (today_dt - timedelta(days=5)).strftime("%Y-%m-%d")
    range_to = today_dt.strftime("%Y-%m-%d")
    resp = client.history({
        "symbol": f"NSE:{symbol.upper()}-EQ",
        "resolution": "5",
        "date_format": "1",
        "range_from": range_from,
        "range_to": range_to,
        "cont_flag": "1",
    })
    candles = resp.get("candles", []) if resp.get("s") == "ok" else []
    if not candles:
        return None
    df = pd.DataFrame(candles, columns=["ts", "Open", "High", "Low", "Close", "Volume"])
    df["dt"] = df["ts"].apply(lambda t: datetime.fromtimestamp(float(t)))
    latest_date = df["dt"].dt.date.max()
    df = df[df["dt"].dt.date == latest_date].copy()
    if df.empty:
        return None
    ltp = float(df["Close"].iloc[-1])
    day_high = float(df["High"].max())
    day_low = float(df["Low"].min())
    tp = (df["High"] + df["Low"] + df["Close"]) / 3.0
    vol_sum = float(df["Volume"].sum())
    vwap = float((tp * df["Volume"]).sum() / vol_sum) if vol_sum > 0 else ltp
    candle_time = df["dt"].iloc[-1].strftime("%d-%b %H:%M")
    return {
        "symbol": symbol.upper(),
        "ltp": round(ltp, 2),
        "vwap": round(vwap, 2),
        "day_high": round(day_high, 2),
        "day_low": round(day_low, 2),
        "candle_time": candle_time,
        "source": "FYERS API v3",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fyers API v3 Backup/Fallback Helper (TOTP + OAuth2)")
    parser.add_argument("--status", action="store_true", help="Show config & token status (no secrets printed)")
    parser.add_argument("--login-totp", action="store_true", help="Authenticate via TOTP using .env credentials")
    parser.add_argument("--login-browser", action="store_true", help="Authenticate via official OAuth2 browser callback")
    parser.add_argument("--test", action="store_true", help="Test live indices, option chain, and 5m VWAP fetch")
    args = parser.parse_args()

    if args.status or not (args.login_totp or args.login_browser or args.test):
        st = get_fyers_status()
        print("Fyers Fallback Status:")
        for k, v in st.items():
            print(f"  {k}: {v}")
        if not st["totp_ready"] and not st["token_valid"]:
            print("\nNext step: Either fill FYERS_CLIENT_ID & FYERS_PIN in c:\\NSC\\.env and run --login-totp,")
            print("           OR run --login-browser to authenticate via official Fyers OAuth2 callback.")

    if args.login_totp:
        login_with_totp()
        client = get_fyers_client(auto_totp=False)
        prof = client.get_profile() if client else {}
        print("✅ TOTP login succeeded! Profile:", prof.get("data", {}).get("name", "OK"))

    if args.login_browser:
        login_with_browser()
        client = get_fyers_client(auto_totp=False)
        prof = client.get_profile() if client else {}
        print("✅ Browser OAuth2 login succeeded! Profile:", prof.get("data", {}).get("name", "OK"))

    if args.test:
        client = get_fyers_client()
        if client is None:
            raise SystemExit("Not authenticated yet. Run --login-totp or --login-browser first.")
        idx = fetch_fyers_indices_and_vix(client)
        print("Indices OK:", idx["source"], "VIX:", idx["vix"], "NIFTY:", idx["main_indices"].get("NIFTY 50", {}).get("last"))
        oc = fetch_fyers_option_chain("NIFTY", fyers=client)
        print("Option Chain OK:", oc["expiry"], "Spot:", oc["spot"], "PCR:", oc["pcr"], "Max Pain:", oc["max_pain"])
        q = fetch_fyers_quote_vwap("DIVISLAB", fyers=client)
        print("5m Quote/VWAP OK:", q)
