import os
import requests
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))


def get_secret(key: str) -> str:
    """Read secret from environment/.env, falling back to Streamlit Cloud st.secrets."""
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
    return ""


def send_telegram_message(text: str) -> str:
    token = get_secret("TELEGRAM_BOT_TOKEN")
    chat_id = get_secret("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return "Telegram Token/Chat ID સેટ કરેલા નથી."
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "Markdown"}
    try:
        r = requests.post(url, json=payload, timeout=10)
        if r.status_code == 200:
            return "Telegram મેસેજ મોકલાઈ ગયો!"
        if r.status_code == 400 and "parse entities" in r.text.lower():
            r_plain = requests.post(url, json={"chat_id": chat_id, "text": text}, timeout=10)
            if r_plain.status_code == 200:
                return "Telegram મેસેજ મોકલાઈ ગયો (plain text)!"
            return f"Telegram ભૂલ: {r_plain.text}"
        return f"Telegram ભૂલ: {r.text}"
    except Exception as e:
        return f"Telegram કનેક્શન ભૂલ: {e}"
