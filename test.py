import io
import time
from datetime import datetime, timedelta
import pandas as pd
import streamlit as st
from curl_cffi import requests as cffi_requests

st.set_page_config(page_title="BSE curl_cffi Diagnostic — GVFin_Dashboards", layout="wide")
st.title("BSE SEBI PIT Diagnostic via curl_cffi (Chrome TLS Impersonation)")

col1, col2 = st.columns(2)
with col1:
    days_back = st.number_input("Lookback Days", min_value=7, max_value=120, value=90, step=15)
with col2:
    impersonate_target = st.selectbox("Browser TLS Profile", ["chrome", "chrome124", "edge101", "safari15_5"])


def create_bse_session(profile: str) -> tuple[cffi_requests.Session, list[tuple[str, int, str]]]:
    s = cffi_requests.Session(impersonate=profile)
    s.headers.update({
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Upgrade-Insecure-Requests": "1",
    })
    handshake_log = []
    for url in [
        "https://www.bseindia.com/",
        "https://www.bseindia.com/corporates/insider_trading_new.aspx",
    ]:
        try:
            r = s.get(url, timeout=20)
            handshake_log.append((url, r.status_code, f"Cookies: {list(s.cookies.keys())}"))
            time.sleep(0.6)
        except Exception as e:
            handshake_log.append((url, 0, str(e)))
    return s, handshake_log


if st.button("Run BSE curl_cffi Test", type="primary"):
    with st.spinner("1. Priming BSE session with Chrome TLS fingerprint..."):
        sess, hs_logs = create_bse_session(impersonate_target)

    st.subheader("1. Session Handshake")
    st.dataframe(pd.DataFrame(hs_logs, columns=["URL", "HTTP Status", "Details"]), use_container_width=True)

    end_dt = datetime.now()
    start_dt = end_dt - timedelta(days=int(days_back))
    f_str = start_dt.strftime("%Y%m%d")
    t_str = end_dt.strftime("%Y%m%d")

    # Test 2A: Standard PIT JSON API (InsiderTrading/w)
    st.subheader("2A. Test BSE PIT JSON API (InsiderTrading/w)")
    api_headers = {
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://www.bseindia.com",
        "Referer": "https://www.bseindia.com/corporates/insider_trading_new.aspx",
    }
    try:
        t0 = time.perf_counter()
        r_json = sess.get(
            "https://api.bseindia.com/BseIndiaAPI/api/InsiderTrading/w",
            params={"fromdt": f_str, "todt": t_str, "scripcode": "", "segment": "0"},
            headers=api_headers,
            timeout=25,
        )
        elapsed = round(time.perf_counter() - t0, 2)
        st.write(f"**Status:** `{r_json.status_code}` | **Latency:** `{elapsed}s`")
        if r_json.status_code == 200:
            payload = r_json.json()
            rows = payload.get("Table") or payload.get("Table1") or (payload if isinstance(payload, list) else [])
            st.success(f"JSON API succeeded! Rows returned: {len(rows):,}")
            if rows:
                df_json = pd.DataFrame(rows)
                st.write("**Exact Columns:**", list(df_json.columns))
                st.dataframe(df_json.head(10), use_container_width=True)
        else:
            st.error(f"Blocked/Failed: {r_json.text[:300]}")
    except Exception as e:
        st.error(f"JSON API exception: {e}")

    time.sleep(0.6)

    # Test 2B: BSE CSV Download Endpoint (Corp_Regulation_DownloadCSV_ng/w)
    st.subheader("2B. Test BSE CSV Endpoint (Corp_Regulation_DownloadCSV_ng/w)")
    csv_headers = {
        "Accept": "text/csv,application/json,text/plain,*/*",
        "Origin": "https://www.bseindia.com",
        "Referer": "https://www.bseindia.com/corporates/regulation_7.html",
    }
    try:
        t0 = time.perf_counter()
        r_csv = sess.get(
            "https://api.bseindia.com/BseIndiaAPI/api/Corp_Regulation_DownloadCSV_ng/w",
            params={
                "scripCode": "",
                "Regulation": "",
                "fromDT": f_str,
                "ToDate": t_str,
                "Isdefault": "2",
            },
            headers=csv_headers,
            timeout=25,
        )
        elapsed = round(time.perf_counter() - t0, 2)
        st.write(f"**Status:** `{r_csv.status_code}` | **Latency:** `{elapsed}s` | **Content-Type:** `{r_csv.headers.get('Content-Type')}`")
        if r_csv.status_code == 200:
            txt = r_csv.content.decode("utf-8-sig", errors="replace").strip()
            df_csv = pd.read_csv(io.StringIO(txt))
            st.success(f"CSV endpoint succeeded! Rows returned: {len(df_csv):,}")
            st.write("**Exact Columns:**", list(df_csv.columns))
            st.dataframe(df_csv.head(10), use_container_width=True)
        else:
            st.error(f"Blocked/Failed: {r_csv.text[:300]}")
    except Exception as e:
        st.error(f"CSV endpoint exception: {e}")