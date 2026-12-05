import io
import time
from datetime import datetime, timedelta
import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title="NSE PIT CSV Diagnostic — GVFin_Dashboards", layout="wide")
st.title("NSE SEBI PIT Direct CSV Diagnostic")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/csv,application/json,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-insider-trading",
}

col1, col2 = st.columns(2)
with col1:
    days_back = st.number_input("Lookback Days", min_value=7, max_value=120, value=90, step=15)
with col2:
    chunk_days = st.number_input("Chunk Size (Days/Req)", min_value=10, max_value=90, value=30, step=10)


def create_nse_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    s.get("https://www.nseindia.com", timeout=20)
    time.sleep(0.4)
    s.get("https://www.nseindia.com/companies-listing/corporate-filings-insider-trading", timeout=20)
    time.sleep(0.4)
    return s


def fetch_pit_csv_chunk(session: requests.Session, from_dt: datetime, to_dt: datetime) -> tuple[int, float, pd.DataFrame, str]:
    url = "https://www.nseindia.com/api/corporates-pit"
    params = {
        "index": "equities",
        "from_date": from_dt.strftime("%d-%m-%Y"),
        "to_date": to_dt.strftime("%d-%m-%Y"),
        "csv": "true",
    }
    t0 = time.perf_counter()
    try:
        resp = session.get(url, params=params, timeout=25)
        elapsed = time.perf_counter() - t0
        if resp.status_code != 200:
            return resp.status_code, elapsed, pd.DataFrame(), f"HTTP {resp.status_code}"

        text_data = resp.content.decode("utf-8-sig", errors="replace").strip()
        if not text_data or text_data.startswith("{"):
            return resp.status_code, elapsed, pd.DataFrame(), f"Unexpected payload: {text_data[:150]}"

        df = pd.read_csv(io.StringIO(text_data))
        df.columns = [c.strip() for c in df.columns]
        # Strip whitespace inside string columns
        for c in df.select_dtypes(include="object").columns:
            df[c] = df[c].astype(str).str.strip()
        return 200, elapsed, df, ""
    except Exception as e:
        return 0, time.perf_counter() - t0, pd.DataFrame(), str(e)


if st.button("Run 90-Day NSE PIT CSV Fetch", type="primary"):
    with st.spinner("Priming NSE session cookies..."):
        sess = create_nse_session()

    end_dt = datetime.now()
    start_dt = end_dt - timedelta(days=int(days_back))

    chunks = []
    cur = start_dt
    while cur <= end_dt:
        nxt = min(cur + timedelta(days=int(chunk_days) - 1), end_dt)
        chunks.append((cur, nxt))
        cur = nxt + timedelta(days=1)

    frames = []
    logs = []
    prog = st.progress(0)

    for idx, (c_from, c_to) in enumerate(chunks):
        status, elapsed, df_chunk, err = fetch_pit_csv_chunk(sess, c_from, c_to)
        logs.append({
            "Window": f"{c_from.strftime('%d-%b-%Y')} → {c_to.strftime('%d-%b-%Y')}",
            "HTTP Status": status,
            "Latency (s)": round(elapsed, 2),
            "Rows": len(df_chunk),
            "Error": err,
        })
        if not df_chunk.empty:
            frames.append(df_chunk)
        prog.progress((idx + 1) / len(chunks))
        if idx < len(chunks) - 1:
            time.sleep(0.5)

    st.subheader("1. Fetch Diagnostics")
    st.dataframe(pd.DataFrame(logs), use_container_width=True)

    if not frames:
        st.error("No CSV rows returned.")
        st.stop()

    raw_df = pd.concat(frames, ignore_index=True).drop_duplicates()
    st.success(f"Total unique PIT rows fetched: {len(raw_df):,}")

    with st.expander("2. Exact CSV Column Headers & Sample Rows", expanded=True):
        st.write("**Columns:**", list(raw_df.columns))
        st.dataframe(raw_df.head(5), use_container_width=True)

    # Dynamic column lookup
    cols_lower = {c.lower(): c for c in raw_df.columns}

    def col_like(substr: str) -> str | None:
        return next((orig for k, orig in cols_lower.items() if substr in k), None)

    c_sym = col_like("symbol")
    c_comp = col_like("company")
    c_cat = col_like("category of person")
    c_mode = col_like("mode of acquisition")
    c_type = col_like("acquisition/disposal") or col_like("transaction type")
    c_qty = col_like("no. of securities") or col_like("no of securities")
    c_val = col_like("value of security")
    c_date = col_like("date of intimation") or col_like("broadcast")

    if c_cat and c_mode:
        st.subheader("3. Category × Mode Distribution (All Raw Filings)")
        dist = (
            raw_df.groupby([c_cat, c_mode], dropna=False)
            .size()
            .reset_index(name="Count")
            .sort_values("Count", ascending=False)
        )
        st.dataframe(dist, use_container_width=True)

    if all([c_sym, c_comp, c_cat, c_mode, c_val]):
        filt = raw_df.copy()
        filt = filt[filt[c_cat].str.contains("promoter", case=False, na=False)]
        filt = filt[filt[c_mode].str.lower() == "market purchase"]
        if c_type:
            filt = filt[~filt[c_type].str.contains("sale|disposal|pledge|revoke", case=False, na=False)]

        filt["_val_rs"] = pd.to_numeric(
            filt[c_val].str.replace(",", "", regex=False), errors="coerce"
        ).fillna(0.0)
        filt = filt[filt["_val_rs"] > 0]

        st.subheader(f"4. Promoter & Promoter Group — Market Purchases Only ({len(filt):,} rows)")
        if not filt.empty:
            agg = (
                filt.groupby([c_sym, c_comp], dropna=False)
                .agg(
                    Total_Buy_Rs=("_val_rs", "sum"),
                    Tranches=("_val_rs", "count"),
                    Last_Date=(c_date, "max") if c_date else ("_val_rs", "count"),
                )
                .reset_index()
            )
            agg["Total Buy (₹ Cr)"] = (agg["Total_Buy_Rs"] / 1e7).round(2)
            agg = agg.sort_values("Total Buy (₹ Cr)", ascending=False)
            st.dataframe(
                agg[[c_sym, c_comp, "Total Buy (₹ Cr)", "Tranches", "Last_Date"]],
                use_container_width=True,
            )