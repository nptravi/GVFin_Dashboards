import io
import os
import time
from datetime import datetime, timedelta
import pandas as pd
import streamlit as st
from curl_cffi import requests as cffi_requests

st.set_page_config(page_title="Promoter Accumulation — GVFin_Dashboards", layout="wide")
st.title("BSE SEBI PIT (Rate-Guarded Cache)")

CACHE_CSV_PATH = "/tmp/bse_pit_90d.csv"
LOCK_FILE_PATH = "/tmp/bse_pit_last_fetch.ts"
MIN_COOLDOWN_SEC = 6 * 3600  # Never hit BSE more than once every 6 hours


def can_fetch_from_bse() -> tuple[bool, int]:
    """Return (allowed, minutes_remaining) to prevent IP shadow-bans."""
    if not os.path.exists(LOCK_FILE_PATH):
        return True, 0
    try:
        with open(LOCK_FILE_PATH, "r") as f:
            last_ts = float(f.read().strip())
        elapsed = time.time() - last_ts
        if elapsed < MIN_COOLDOWN_SEC:
            return False, int((MIN_COOLDOWN_SEC - elapsed) / 60)
    except Exception:
        pass
    return True, 0


@st.cache_data(ttl=86400, show_spinner="Loading SEBI PIT data...")
def get_bse_pit_safe(days_back: int = 90) -> tuple[pd.DataFrame, str]:
    # 1. Serve from /tmp disk cache if less than 20 hours old
    if os.path.exists(CACHE_CSV_PATH):
        age_sec = time.time() - os.path.getmtime(CACHE_CSV_PATH)
        if age_sec < 20 * 3600:
            df = pd.read_csv(CACHE_CSV_PATH)
            return df, f"Served from local /tmp cache ({int(age_sec // 60)}m old — 0 BSE requests made)"

    # 2. Enforce strict cooldown before touching BSE
    allowed, mins_left = can_fetch_from_bse()
    if not allowed:
        if os.path.exists(CACHE_CSV_PATH):
            return pd.read_csv(CACHE_CSV_PATH), f"Cooldown active ({mins_left}m left) — served stale /tmp cache"
        return pd.DataFrame(), f"Cooldown active ({mins_left}m remaining) to protect IP from Akamai blocks."

    # Record attempt timestamp BEFORE firing outbound request
    with open(LOCK_FILE_PATH, "w") as f:
        f.write(str(time.time()))

    sess = cffi_requests.Session(impersonate="chrome")
    sess.headers.update({
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    sess.get("https://www.bseindia.com/", timeout=20)
    time.sleep(0.8)
    sess.get("https://www.bseindia.com/corporates/insider_trading_new.aspx", timeout=20)
    time.sleep(0.8)

    end_dt = datetime.now()
    start_dt = end_dt - timedelta(days=days_back)

    resp = sess.get(
        "https://api.bseindia.com/BseIndiaAPI/api/Corp_Regulation_DownloadCSV_ng/w",
        params={
            "scripCode": "",
            "Regulation": "",
            "fromDT": start_dt.strftime("%Y%m%d"),
            "ToDate": end_dt.strftime("%Y%m%d"),
            "Isdefault": "2",
        },
        headers={
            "Accept": "text/csv,text/plain,*/*",
            "Origin": "https://www.bseindia.com",
            "Referer": "https://www.bseindia.com/corporates/regulation_7.html",
        },
        timeout=30,
    )
    resp.raise_for_status()
    txt = resp.content.decode("utf-8-sig", errors="replace").strip()
    df = pd.read_csv(io.StringIO(txt))
    df.columns = [" ".join(c.split()) for c in df.columns]
    for col in df.select_dtypes(include="object").columns:
        df[col] = df[col].fillna("").astype(str).str.strip()

    if not df.empty:
        df.to_csv(CACHE_CSV_PATH, index=False)

    return df, f"Fetched fresh from BSE at {datetime.now().strftime('%H:%M:%S')} (locked for next 6h)"


df, status_msg = get_bse_pit_safe(90)
st.info(status_msg)

if df.empty:
    st.stop()

txn_col = "Transaction Type ( Buy/Sale/Pledge/Revoke/Invoke)"
mode_col = "Mode of Acquisition"

prom_all = df[df["Category of person"].astype(str).str.contains("promoter", case=False, na=False)]
st.subheader(f"Promoter Rows Breakdown ({len(prom_all):,} rows)")
combo = (
    prom_all.groupby([txn_col, mode_col], dropna=False)
    .size()
    .reset_index(name="Count")
    .sort_values("Count", ascending=False)
)
st.dataframe(combo, use_container_width=True)