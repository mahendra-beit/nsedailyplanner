import os
import requests
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))


def get_secret(key: str) -> str:
    """Read secret from environment/.env, falling back to Streamlit Cloud st.secrets (top-level or nested sections)."""
    val = os.getenv(key, "").strip()
    if val:
        return val
    try:
        import streamlit as st
        sv = st.secrets.get(key, "")
        if sv:
            return str(sv).strip()
        # Fallback: if user placed keys under a TOML [section] (e.g. [telegram] or after [gcp_service_account])
        key_lower = key.lower()
        for k, v in st.secrets.items():
            if str(k).lower() == key_lower and v:
                return str(v).strip()
            if hasattr(v, "items"):
                for sk, sv2 in v.items():
                    if str(sk).lower() == key_lower and sv2:
                        return str(sv2).strip()
    except Exception:
        pass
    return ""


def _send_single(url: str, chat_id: str, text: str) -> tuple[bool, str]:
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "Markdown"}
    try:
        r = requests.post(url, json=payload, timeout=10)
        if r.status_code == 200:
            return True, "OK"
        if r.status_code == 400 and "parse entities" in r.text.lower():
            r_plain = requests.post(url, json={"chat_id": chat_id, "text": text}, timeout=10)
            if r_plain.status_code == 200:
                return True, "OK (plain text)"
            return False, r_plain.text
        return False, r.text
    except Exception as e:
        return False, str(e)


def send_telegram_message(text: str) -> str:
    token = get_secret("TELEGRAM_BOT_TOKEN")
    primary_chat = get_secret("TELEGRAM_CHAT_ID")
    extra_raw = get_secret("TELEGRAM_FORWARD_CHAT_IDS")
    if not token or (not primary_chat and not extra_raw):
        return "Telegram Token/Chat ID સેટ કરેલા નથી."

    targets = []
    if primary_chat:
        targets.append(primary_chat)
    for cid in extra_raw.split(","):
        cid = cid.strip()
        if cid and cid not in targets:
            targets.append(cid)

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    ok_list, err_list = [], []
    for cid in targets:
        ok, info = _send_single(url, cid, text)
        if ok:
            ok_list.append(cid)
        else:
            err_list.append(f"{cid}: {info}")

    if ok_list and not err_list:
        extra_note = f" ({len(ok_list)} chats)" if len(ok_list) > 1 else ""
        return f"Telegram મેસેજ મોકલાઈ ગયો!{extra_note}"
    if ok_list and err_list:
        return f"Telegram મેસેજ મોકલાઈ ગયો! (partial; failed: {'; '.join(err_list)})"
    return f"Telegram ભૂલ: {'; '.join(err_list)}"
