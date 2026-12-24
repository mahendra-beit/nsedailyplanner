import io
import os
import zipfile
import requests
import pandas as pd
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "nse_data")
os.makedirs(DATA_DIR, exist_ok=True)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/market-data/oi-spurts",
    "Connection": "keep-alive"
}

def get_nse_session():
    session = requests.Session()
    session.headers.update(HEADERS)
    try:
        session.get("https://www.nseindia.com", timeout=10)
        session.get("https://www.nseindia.com/market-data/oi-spurts", timeout=10)
    except Exception:
        pass
    return session

def download_file(session, url, save_path):
    try:
        resp = session.get(url, timeout=15)
        if resp.status_code == 200 and len(resp.content) > 100:
            with open(save_path, "wb") as f:
                f.write(resp.content)
            print(f"✅ Downloaded: {save_path}")
            return True
        else:
            print(f"❌ Failed ({resp.status_code}): {url}")
            return False
    except Exception as e:
        print(f"⚠️ Error downloading {url}: {e}")
        return False

def _parse_api_date(raw_date):
    if not raw_date:
        return None
    text = str(raw_date).strip()
    for fmt in ("%d-%b-%Y", "%d-%b-%Y %H:%M:%S", "%d-%B-%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None

def _build_spurts_from_fo_bhavcopy(session, ddmmyyyy):
    """Build Spurts-in-OI-auto-{ddmmyyyy}.csv from official NSE F&O BhavCopy archive."""
    try:
        yyyymmdd = datetime.strptime(ddmmyyyy, "%d%m%Y").strftime("%Y%m%d")
    except ValueError:
        return False
    url = f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{yyyymmdd}_F_0000.csv.zip"
    try:
        resp = session.get(url, timeout=25)
        if resp.status_code != 200 or not resp.content:
            return False
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            df = pd.read_csv(
                zf.open(zf.namelist()[0]),
                usecols=["TckrSymb", "OpnIntrst", "ChngInOpnIntrst", "TtlTradgVol", "TtlTrfVal", "UndrlygPric"],
            )
        for col in ("OpnIntrst", "ChngInOpnIntrst", "TtlTradgVol", "TtlTrfVal", "UndrlygPric"):
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
        df["TckrSymb"] = df["TckrSymb"].astype(str).str.strip().str.upper()
        agg = df.groupby("TckrSymb", as_index=False).agg(
            latestOI=("OpnIntrst", "sum"),
            changeInOI=("ChngInOpnIntrst", "sum"),
            volume=("TtlTradgVol", "sum"),
            total=("TtlTrfVal", "sum"),
            underlyingValue=("UndrlygPric", "max"),
        )
        agg = agg.rename(columns={"TckrSymb": "symbol"})
        agg["prevOI"] = agg["latestOI"] - agg["changeInOI"]
        agg["avgInOI"] = ((agg["changeInOI"] / agg["prevOI"].replace(0, float("nan"))) * 100.0).fillna(0).round(2)
        agg["futValue"] = 0
        agg["optValue"] = 0
        agg["premValue"] = 0
        agg = agg[
            ["symbol", "latestOI", "prevOI", "changeInOI", "avgInOI", "volume", "futValue", "optValue", "total", "premValue", "underlyingValue"]
        ].sort_values("avgInOI", key=lambda s: s.abs(), ascending=False)
        save_path = os.path.join(DATA_DIR, f"Spurts-in-OI-auto-{ddmmyyyy}.csv")
        agg.to_csv(save_path, index=False)
        print(f"✅ Built Spurts in OI from F&O BhavCopy: {save_path} ({len(agg)} symbols)")
        return True
    except Exception as e:
        print(f"⚠️ F&O BhavCopy Spurts fallback error: {e}")
        return False

def download_spurts_in_oi(session, ddmmyyyy):
    api_urls = [
        "https://www.nseindia.com/api/live-analysis-oi-spurts-underlyings",
        "https://www.nseindia.com/api/live-analysis-oi-spurts-contracts"
    ]
    date_mismatch = False
    for api_url in api_urls:
        try:
            resp = session.get(api_url, timeout=15)
            if resp.status_code == 200:
                payload = resp.json()
                data = payload.get("data", [])
                if data:
                    api_dt = _parse_api_date(payload.get("currTradingDate")) or _parse_api_date(payload.get("timestamp"))
                    if api_dt is not None:
                        api_ddmmyyyy = api_dt.strftime("%d%m%Y")
                        if api_ddmmyyyy != ddmmyyyy:
                            print(
                                f"⚠️ Spurts in OI API returned live data for {api_dt.strftime('%d-%b-%Y')} "
                                f"({api_ddmmyyyy}), not requested date {ddmmyyyy}. Trying F&O BhavCopy archive..."
                            )
                            date_mismatch = True
                            break
                    df = pd.DataFrame(data)
                    save_path = os.path.join(DATA_DIR, f"Spurts-in-OI-auto-{ddmmyyyy}.csv")
                    df.to_csv(save_path, index=False)
                    print(f"✅ Auto-Downloaded Spurts in OI: {save_path}")
                    return True
        except Exception as e:
            print(f"⚠️ Spurts in OI API error: {e}")
    if _build_spurts_from_fo_bhavcopy(session, ddmmyyyy):
        return True
    if not date_mismatch:
        print("⚠️ Spurts in OI auto-download block thayu che (NSE Cloudflare). Manual CSV upload option ready che.")
    return False

def download_indices_snapshot(session, ddmmyyyy):
    try:
        resp = session.get("https://www.nseindia.com/api/allIndices", timeout=15)
        if resp.status_code == 200:
            payload = resp.json()
            data = payload.get("data", [])
            if data:
                api_dt = _parse_api_date(payload.get("timestamp"))
                if api_dt is None and payload.get("timestamp"):
                    try:
                        api_dt = datetime.strptime(str(payload["timestamp"]).strip(), "%d-%b-%Y %H:%M")
                    except ValueError:
                        api_dt = None
                if api_dt is not None and api_dt.strftime("%d%m%Y") != ddmmyyyy:
                    print(
                        f"⚠️ allIndices API returned {api_dt.strftime('%d-%b-%Y')}, "
                        f"not requested date {ddmmyyyy}. Skipping."
                    )
                    return False
                df = pd.DataFrame(data)
                save_path = os.path.join(DATA_DIR, f"indices_{ddmmyyyy}.csv")
                df.to_csv(save_path, index=False)
                print(f"✅ Auto-Downloaded Indices Snapshot: {save_path}")
                return True
    except Exception as e:
        print(f"⚠️ allIndices API error: {e}")
    return False

def download_nse_eod(date_obj=None):
    if date_obj is None:
        date_obj = datetime.now()

    ddmmyyyy = date_obj.strftime("%d%m%Y")
    print(f"\n📅 {date_obj.strftime('%d-%b-%Y')} mate NSE files download thai rahi che...\n")

    session = get_nse_session()

    results = {
        "date": ddmmyyyy,
        "participant_oi": download_file(
            session,
            f"https://nsearchives.nseindia.com/content/nsccl/fao_participant_oi_{ddmmyyyy}.csv",
            os.path.join(DATA_DIR, f"fao_participant_oi_{ddmmyyyy}.csv")
        ),
        "participant_vol": download_file(
            session,
            f"https://nsearchives.nseindia.com/content/nsccl/fao_participant_vol_{ddmmyyyy}.csv",
            os.path.join(DATA_DIR, f"fao_participant_vol_{ddmmyyyy}.csv")
        ),
        "mto": download_file(
            session,
            f"https://nsearchives.nseindia.com/archives/equities/mto/MTO_{ddmmyyyy}.DAT",
            os.path.join(DATA_DIR, f"MTO_{ddmmyyyy}.DAT")
        ),
        "bhavdata": download_file(
            session,
            f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{ddmmyyyy}.csv",
            os.path.join(DATA_DIR, f"sec_bhavdata_full_{ddmmyyyy}.csv")
        ),
        "spurts_oi": download_spurts_in_oi(session, ddmmyyyy),
        "indices": download_indices_snapshot(session, ddmmyyyy),
    }
    return results