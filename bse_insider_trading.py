import os
import time
from datetime import datetime, timedelta
from urllib.parse import quote

import altair as alt
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
from curl_cffi import requests as cffi_requests

# --- Paths & Safety Guards ---
MCAP_CSV = "mcap1000plus.csv"
CACHE_CSV = "/tmp/bse_pit_110d_cache.csv"
LOCK_FILE = "/tmp/bse_pit_fetch.lock"
CACHE_MAX_AGE_DAYS = 5       # Reuse CSV if younger than 5 days
MIN_COOLDOWN_SEC = 6 * 3600  # Hard guard: never hit BSE more than once in 6 hours
FETCH_WINDOW_DAYS = 110      # Wider reporting window so 90-day trade filter never clips delayed filings
ANALYSIS_DAYS = 90
MIN_MCAP_CR = 1000.0


def to_num(series: pd.Series) -> pd.Series:
    return pd.to_numeric(
        series.fillna(0).astype(str).str.replace(",", "", regex=False).str.strip(),
        errors="coerce",
    ).fillna(0.0)


def clean_bse_code(series: pd.Series) -> pd.Series:
    return (
        pd.to_numeric(series, errors="coerce")
        .dropna()
        .astype("int64")
        .astype(str)
        .reindex(series.index, fill_value="")
    )


def check_cooldown(lock_path: str, cooldown_sec: int) -> tuple[bool, int]:
    if not os.path.exists(lock_path):
        return True, 0
    try:
        with open(lock_path, "r") as f:
            last_ts = float(f.read().strip())
        elapsed = time.time() - last_ts
        if elapsed < cooldown_sec:
            return False, int((cooldown_sec - elapsed) / 60)
    except Exception:
        pass
    return True, 0


def map_json_to_pit_df(rows: list[dict]) -> pd.DataFrame:
    """Map BSE getCorp_Regulation_ng/w JSON records to the normalized PIT DataFrame schema."""
    raw = pd.DataFrame(rows)
    if raw.empty:
        return pd.DataFrame()

    df = pd.DataFrame()
    df["Security Code"] = raw.get("Fld_ScripCode", "")
    df["Security Name"] = raw.get("Companyname", "")
    df["Name of Person"] = raw.get("Fld_PromoterName", "")
    df["Category of person"] = raw.get("Fld_PersonCatgName", "")
    df["Type of Securities Acquired/Disposed/Pledge etc."] = raw.get("Fld_SecurityTypeName", "")
    df["Number of Securities Acquired/Disposed/Pledge etc."] = raw.get("Fld_SecurityNo", 0)
    df["Value of Securities Acquired/Disposed/Pledge etc"] = raw.get("Fld_SecurityValue", 0)
    df["Transaction Type ( Buy/Sale/Pledge/Revoke/Invoke)"] = raw.get("Fld_TransactionType", "")
    df["Mode of Acquisition"] = raw.get("ModeOfAquisation", "")
    df["Date of acquisition of shares/sale of shares/Date of Allotment(From date)"] = pd.to_datetime(
        raw.get("Fld_FromDate"), errors="coerce"
    ).dt.strftime("%d %b %Y")
    df["Date of acquisition of shares/sale of shares/Date of Allotment( To date )"] = pd.to_datetime(
        raw.get("Fld_ToDate"), errors="coerce"
    ).dt.strftime("%d %b %Y")
    df["Reported to Exchange"] = pd.to_datetime(
        raw.get("Fld_DateIntimation", raw.get("Fld_LetterDate")), errors="coerce"
    ).dt.strftime("%d %b %Y")

    for col in df.select_dtypes(include=["object", "string"]).columns:
        df[col] = df[col].fillna("").astype(str).str.strip()

    return df


@st.cache_data(ttl=86400, show_spinner="Loading SEBI PIT disclosures...")
def load_bse_pit_cached(fetch_days: int = FETCH_WINDOW_DAYS) -> tuple[pd.DataFrame, str]:
    for path in (CACHE_CSV, "bse_pit_110d_cache.csv"):
        if os.path.exists(path) and os.path.getsize(path) > 0:
            age_sec = time.time() - os.path.getmtime(path)
            if age_sec < (CACHE_MAX_AGE_DAYS * 86400):
                df = pd.read_csv(path, encoding="utf-8-sig")
                age_h = age_sec / 3600
                return df, f"Cached PIT ({age_h:.1f}h old)"

    allowed, mins_left = check_cooldown(LOCK_FILE, MIN_COOLDOWN_SEC)
    if not allowed:
        if os.path.exists(CACHE_CSV):
            return pd.read_csv(CACHE_CSV, encoding="utf-8-sig"), f"Cooldown ({mins_left}m left) — stale cache"
        return pd.DataFrame(), f"Cooldown active ({mins_left}m remaining) to protect IP from Akamai blocks."

    with open(LOCK_FILE, "w") as f:
        f.write(str(time.time()))

    sess = cffi_requests.Session(impersonate="chrome")
    sess.headers.update({
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    sess.get("https://www.bseindia.com/", timeout=20)
    time.sleep(0.5)
    sess.get("https://www.bseindia.com/corporates/regulation_7.html", timeout=20)
    time.sleep(0.5)

    end_dt = datetime.now()
    start_dt = end_dt - timedelta(days=fetch_days)

    resp = sess.get(
        "https://api.bseindia.com/BseIndiaAPI/api/getCorp_Regulation_ng/w",
        params={
            "scripCode": "",
            "Regulation": "",
            "fromDT": start_dt.strftime("%Y%m%d"),
            "ToDate": end_dt.strftime("%Y%m%d"),
            "Isdefault": "1",
        },
        headers={
            "Accept": "application/json,text/plain,*/*",
            "Origin": "https://www.bseindia.com",
            "Referer": "https://www.bseindia.com/corporates/regulation_7.html",
        },
        timeout=35,
    )
    resp.raise_for_status()

    data = resp.json()
    rows = data.get("Table", []) if isinstance(data, dict) else []
    df = map_json_to_pit_df(rows)

    if not df.empty:
        df.to_csv(CACHE_CSV, index=False, encoding="utf-8-sig")

    return df, f"Fresh PIT JSON ({len(df):,} rows)"


@st.cache_data(ttl=86400)
def load_mcap_seed(csv_path: str) -> tuple[pd.DataFrame, float]:
    mcap_df = pd.read_csv(csv_path, encoding="utf-8-sig")
    mcap_df.columns = [c.strip() for c in mcap_df.columns]
    mcap_df["bse_code_key"] = clean_bse_code(mcap_df["BSE Code"])
    mcap_df["mcap_cr"] = to_num(mcap_df["Market Capitalization"])
    mcap_df = (
        mcap_df[(mcap_df["bse_code_key"] != "") & (mcap_df["mcap_cr"] >= MIN_MCAP_CR)]
        .drop_duplicates(subset=["bse_code_key"])
        .copy()
    )
    age_days = (time.time() - os.path.getmtime(csv_path)) / 86400
    return mcap_df, age_days


def aggregate_pit_companies(pit_df: pd.DataFrame, mcap_df: pd.DataFrame, include_block: bool = False) -> pd.DataFrame:
    df = pit_df.copy()
    df.columns = [" ".join(str(c).split()) for c in df.columns]
    for col in df.select_dtypes(include=["object", "string"]).columns:
        df[col] = df[col].fillna("").astype(str).str.strip()

    col_txn = "Transaction Type ( Buy/Sale/Pledge/Revoke/Invoke)"
    col_mode = "Mode of Acquisition"
    col_val = "Value of Securities Acquired/Disposed/Pledge etc"
    col_qty = "Number of Securities Acquired/Disposed/Pledge etc."
    col_from_dt = "Date of acquisition of shares/sale of shares/Date of Allotment(From date)"
    col_to_dt = "Date of acquisition of shares/sale of shares/Date of Allotment( To date )"
    col_rep_dt = "Reported to Exchange"
    col_sec_type = "Type of Securities Acquired/Disposed/Pledge etc."

    df["bse_code_key"] = clean_bse_code(df["Security Code"])
    df["from_date"] = pd.to_datetime(df[col_from_dt], format="%d %b %Y", errors="coerce")
    df["to_date"] = pd.to_datetime(df[col_to_dt], format="%d %b %Y", errors="coerce")
    df["reported_date"] = pd.to_datetime(df[col_rep_dt], format="%d %b %Y", errors="coerce")
    df["val_rs"] = to_num(df[col_val])
    df["qty"] = to_num(df[col_qty]).astype("int64")

    cutoff_90d = pd.Timestamp.now().normalize() - pd.Timedelta(days=ANALYSIS_DAYS)
    eff_date = df["to_date"].fillna(df["from_date"]).fillna(df["reported_date"])

    allowed_modes = {"market purchase", "market sale", "open market"}
    if include_block:
        allowed_modes.add("block deal")

    txn_norm = df[col_txn].str.lower().str.strip()
    mode_norm = df[col_mode].str.lower().str.strip()
    sec_norm = df[col_sec_type].str.lower().str.strip()

    filtered = df[
        (df["bse_code_key"] != "")
        & (eff_date >= cutoff_90d)
        & (txn_norm.isin(["acquisition", "buy", "disposal", "sale"]))
        & (mode_norm.isin(allowed_modes))
        & (sec_norm.isin(["equity", "equity shares", ""]))
        & (df["val_rs"] > 0)
    ].copy()

    dedup_cols = ["bse_code_key", "Name of Person", "from_date", "to_date", col_txn, "qty", "val_rs"]
    filtered = filtered.drop_duplicates(subset=dedup_cols).copy()

    merged = filtered.merge(
        mcap_df[["bse_code_key", "Name", "NSE Code", "Industry Group", "mcap_cr"]],
        on="bse_code_key",
        how="inner",
    )

    merged["is_buy"] = merged[col_txn].str.lower().isin(["acquisition", "buy"])
    merged["signed_val_rs"] = merged["val_rs"].where(merged["is_buy"], -merged["val_rs"])
    merged["buy_val_rs"] = merged["val_rs"].where(merged["is_buy"], 0.0)
    merged["sell_val_rs"] = merged["val_rs"].where(~merged["is_buy"], 0.0)

    agg = (
        merged.groupby(["bse_code_key", "Name", "NSE Code", "Industry Group", "mcap_cr"], as_index=False)
        .agg(
            Net_Rs=("signed_val_rs", "sum"),
            Gross_Buy_Rs=("buy_val_rs", "sum"),
            Gross_Sell_Rs=("sell_val_rs", "sum"),
            Buy_Txns=("is_buy", "sum"),
            Total_Txns=("val_rs", "count"),
            Last_Trade_Date=("to_date", "max"),
            Categories=("Category of person", lambda x: ", ".join(sorted(set(s for s in x if s)))),
        )
    )

    agg["Sell_Txns"] = agg["Total_Txns"] - agg["Buy_Txns"]
    agg["Net Value (₹ Cr)"] = agg["Net_Rs"] / 1e7
    agg["Gross Buy (₹ Cr)"] = agg["Gross_Buy_Rs"] / 1e7
    agg["Gross Sell (₹ Cr)"] = agg["Gross_Sell_Rs"] / 1e7
    agg["MCap (₹ Cr)"] = agg["mcap_cr"]
    agg["Net % of MCap"] = (agg["Net Value (₹ Cr)"] / agg["mcap_cr"]) * 100
    agg["Last Trade"] = agg["Last_Trade_Date"].dt.strftime("%d-%b-%Y").fillna("-")

    ticker = agg["NSE Code"].fillna("").astype(str).str.strip()
    ticker = ticker.where(~ticker.isin(["", "nan", "None"]), agg["bse_code_key"])
    agg["Company Link"] = [
        f"https://www.screener.in/company/{t}/consolidated/#{quote(name, safe=' ')}"
        for t, name in zip(ticker, agg["Name"])
    ]
    return agg


def render_vega_new_tab(chart: alt.TopLevelMixin, chart_height: int) -> None:
    """Render Altair chart via Vega-Embed with loader.target='_blank' so clicks open in a new tab."""
    spec_json = chart.to_json()
    html_code = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8">
      <script src="https://cdn.jsdelivr.net/npm/vega@5"></script>
      <script src="https://cdn.jsdelivr.net/npm/vega-lite@5"></script>
      <script src="https://cdn.jsdelivr.net/npm/vega-embed@6"></script>
      <style>
        html, body {{
          margin: 0;
          padding: 0;
          width: 100%;
          overflow: hidden;
          background: transparent;
          font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        }}
        #vis {{
          width: 100%;
        }}
        #vis a {{
          cursor: pointer;
        }}
      </style>
    </head>
    <body>
      <div id="vis"></div>
      <script>
        const spec = {spec_json};
        spec.width = "container";
        vegaEmbed("#vis", spec, {{
          actions: false,
          renderer: "svg",
          loader: {{ target: "_blank" }}
        }}).catch(console.error);
      </script>
    </body>
    </html>
    """
    components.html(html_code, height=chart_height + 16, scrolling=False)


# --- Compact Layout & Single-Line Control Alignment CSS ---
st.markdown(
    """
    <style>
        .block-container, section.stMain .block-container, .stAppViewBlockContainer {
            padding-top: 1.0rem !important;
            padding-bottom: 1.0rem !important;
        }
        header.stAppHeader {
            background-color: transparent !important;
            height: 2.4rem !important;
        }
        div[data-testid="stHorizontalBlock"] {
            align-items: center !important;
        }
        div[data-testid="stSelectbox"] {
            margin-bottom: 0 !important;
        }
    </style>
    """,
    unsafe_allow_html=True,
)

# --- Compact Heading ---
st.markdown(
    "<h4 style='margin: 0 0 0.35rem 0; font-weight: 600;'>SEBI PIT Insider Activity (90-Day Open-Market)</h4>",
    unsafe_allow_html=True,
)

# --- Single-Line Inline Controls: Show: [10 v] | Include Block Deals | Status ---
col_lbl, col_dd, col_blk, col_stat = st.columns([0.42, 0.72, 1.35, 3.51], vertical_alignment="center")

with col_lbl:
    st.markdown("<span style='font-size:0.92rem; font-weight:500;'>Show:</span>", unsafe_allow_html=True)
with col_dd:
    top_n = st.selectbox("Show", options=[5, 10, 15, 20, 25], index=1, label_visibility="collapsed")
with col_blk:
    include_block = st.checkbox("Include Block Deals", value=False)
with col_stat:
    pit_raw, pit_status = load_bse_pit_cached()
    mcap_df, mcap_age_days = load_mcap_seed(MCAP_CSV)
    st.markdown(
        f"<span style='font-size:0.84rem; color:#64748b;'>{pit_status} &nbsp;|&nbsp; "
        f"MCap ≥ ₹1,000 Cr: {len(mcap_df):,} stocks ({mcap_age_days:.0f}d old)</span>",
        unsafe_allow_html=True,
    )

if mcap_age_days > 90:
    st.warning("`mcap1000plus.csv` is >90 days old — export a fresh Screener.in CSV when convenient.")

if pit_raw.empty:
    st.error("No PIT data available yet.")
    st.stop()

agg_df = aggregate_pit_companies(pit_raw, mcap_df, include_block=include_block)

top_acq = (
    agg_df[agg_df["Net Value (₹ Cr)"] > 0]
    .sort_values("Net % of MCap", ascending=False)
    .head(top_n)
    .copy()
)
top_disp = (
    agg_df[agg_df["Net Value (₹ Cr)"] < 0]
    .assign(_abs=lambda d: d["Net % of MCap"].abs())
    .sort_values("_abs", ascending=False)
    .head(top_n)
    .copy()
)

# --- Butterfly Chart (Rank 1..N: Left = Disposition, Right = Acquisition) ---
acq_rows = top_acq.reset_index(drop=True)
disp_rows = top_disp.reset_index(drop=True)
max_rows = max(len(acq_rows), len(disp_rows))

butterfly_records = []
for idx in range(max_rows):
    rank = idx + 1
    if idx < len(acq_rows):
        r = acq_rows.iloc[idx]
        t = str(r["NSE Code"]).strip() if str(r["NSE Code"]).strip() not in ("", "nan", "None") else r["bse_code_key"]
        butterfly_records.append({
            "Rank": rank,
            "Company": r["Name"],
            "Net % of MCap": float(r["Net % of MCap"]),
            "Net Value (₹ Cr)": float(r["Net Value (₹ Cr)"]),
            "MCap (₹ Cr)": float(r["MCap (₹ Cr)"]),
            "Direction": "Net Acquisition",
            "Screener URL": f"https://www.screener.in/company/{t}/consolidated/",
            "Label": f"{r['Name']} ({r['Net % of MCap']:+.2f}%)",
        })
    if idx < len(disp_rows):
        r = disp_rows.iloc[idx]
        t = str(r["NSE Code"]).strip() if str(r["NSE Code"]).strip() not in ("", "nan", "None") else r["bse_code_key"]
        butterfly_records.append({
            "Rank": rank,
            "Company": r["Name"],
            "Net % of MCap": float(r["Net % of MCap"]),
            "Net Value (₹ Cr)": float(r["Net Value (₹ Cr)"]),
            "MCap (₹ Cr)": float(r["MCap (₹ Cr)"]),
            "Direction": "Net Disposition",
            "Screener URL": f"https://www.screener.in/company/{t}/consolidated/",
            "Label": f"({r['Net % of MCap']:+.2f}%) {r['Name']}",
        })

if not butterfly_records:
    st.info("No matching open-market insider transactions found for the current filters.")
    st.stop()

bf_df = pd.DataFrame(butterfly_records)
max_abs_pct = max(bf_df["Net % of MCap"].abs().max() * 1.55, 0.5)
chart_h = max(480, max_rows * 48)

base = alt.Chart(bf_df).encode(
    y=alt.Y("Rank:O", title="Rank", axis=alt.Axis(labelAngle=0, labelFontSize=13, titleFontSize=13)),
)

bars = base.mark_bar(cornerRadiusEnd=3, height=28).encode(
    x=alt.X(
        "Net % of MCap:Q",
        scale=alt.Scale(domain=[-max_abs_pct, max_abs_pct]),
        title="Net % of Market Cap (← Top Dispositions | Top Acquisitions →)",
        axis=alt.Axis(labelFontSize=12, titleFontSize=13),
    ),
    color=alt.Color(
        "Direction:N",
        scale=alt.Scale(domain=["Net Acquisition", "Net Disposition"], range=["#16a34a", "#dc2626"]),
        legend=alt.Legend(orient="top", title=None, labelFontSize=13),
    ),
    href="Screener URL:N",
    tooltip=[
        alt.Tooltip("Rank:O", title="Rank"),
        alt.Tooltip("Company:N", title="Company (Click to open Screener)"),
        alt.Tooltip("Net % of MCap:Q", title="Net % of MCap", format="+.3f"),
        alt.Tooltip("Net Value (₹ Cr):Q", title="Net Value (₹ Cr)", format="+,.2f"),
        alt.Tooltip("MCap (₹ Cr):Q", title="MCap (₹ Cr)", format=",.1f"),
    ],
)

acq_labels = (
    base.transform_filter(alt.datum.Direction == "Net Acquisition")
    .mark_text(align="left", baseline="middle", dx=8, fontSize=15, fontWeight="bold", color="#15803d")
    .encode(x="Net % of MCap:Q", text="Label:N", href="Screener URL:N")
)

disp_labels = (
    base.transform_filter(alt.datum.Direction == "Net Disposition")
    .mark_text(align="right", baseline="middle", dx=-8, fontSize=15, fontWeight="bold", color="#b91c1c")
    .encode(x="Net % of MCap:Q", text="Label:N", href="Screener URL:N")
)

zero_rule = alt.Chart(pd.DataFrame({"x": [0]})).mark_rule(color="#64748b", strokeWidth=1.5).encode(x="x:Q")

butterfly_chart = (bars + acq_labels + disp_labels + zero_rule).properties(height=chart_h)
render_vega_new_tab(butterfly_chart, chart_h)

# --- Clickable Company Tables (Opens Screener.in Consolidated Page) ---
col_config = {
    "Company Link": st.column_config.LinkColumn(
        "Company (Screener)",
        help="Click to open company consolidated page on Screener.in",
        display_text=r"https://www\.screener\.in/company/[^/]+/consolidated/#(.+)",
    ),
    "MCap (₹ Cr)": st.column_config.NumberColumn(format="%.1f"),
    "Net Value (₹ Cr)": st.column_config.NumberColumn(format="%+.2f"),
    "Net % of MCap": st.column_config.NumberColumn(format="%+.3f%%"),
    "Gross Buy (₹ Cr)": st.column_config.NumberColumn(format="%.2f"),
    "Gross Sell (₹ Cr)": st.column_config.NumberColumn(format="%.2f"),
}

display_cols = [
    "Company Link",
    "Industry Group",
    "MCap (₹ Cr)",
    "Net Value (₹ Cr)",
    "Net % of MCap",
    "Gross Buy (₹ Cr)",
    "Gross Sell (₹ Cr)",
    "Buy_Txns",
    "Sell_Txns",
    "Last Trade",
    "Categories",
]

tab_acq, tab_disp = st.tabs([f"Top {top_n} Net Acquisitions", f"Top {top_n} Net Dispositions"])
with tab_acq:
    st.dataframe(top_acq[display_cols], column_config=col_config, use_container_width=True, hide_index=True)
with tab_disp:
    st.dataframe(top_disp[display_cols], column_config=col_config, use_container_width=True, hide_index=True)