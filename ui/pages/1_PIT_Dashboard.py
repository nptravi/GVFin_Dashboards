import time
from urllib.parse import quote

import altair as alt
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from database.connection import get_db_connection
from services.nse_pit_sync_service import main as run_pit_sync

SYNC_COOLDOWN_SEC = 1800  # 30 minutes per session


@st.cache_data(show_spinner="Loading active PIT filings...")
def load_pit_filings() -> pd.DataFrame:
    sql = """
        SELECT
            isin,
            nse_code,
            bse_code,
            company_name,
            person_name,
            txn_type,
            mode_of_acq,
            qty,
            value_rs,
            from_date,
            to_date,
            reported_date
        FROM gvfin.pit_filings
        WHERE is_superseded = FALSE
          AND value_rs > 0
          AND LOWER(TRIM(txn_type)) IN ('buy', 'sell', 'acquisition', 'disposal', 'sale')
          AND LOWER(TRIM(mode_of_acq)) IN ('market purchase', 'market sale', 'open market', 'block deal')
          AND LOWER(TRIM(COALESCE(security_type, ''))) IN ('equity', 'equity shares', '')
          AND COALESCE(to_date, from_date, reported_date) >= CURRENT_DATE - INTERVAL '400 days';
    """
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
            cols = [desc[0] for desc in cur.description]
            df = pd.DataFrame(cur.fetchall(), columns=cols)

    if not df.empty:
        df["isin"] = df["isin"].fillna("").astype(str).str.strip()
        df["nse_code"] = df["nse_code"].fillna("").astype(str).str.strip()
        df["bse_code"] = df["bse_code"].fillna("").astype(str).str.strip()
        df["company_name"] = df["company_name"].fillna("").astype(str).str.strip()
        df["person_name"] = df["person_name"].fillna("").astype(str).str.strip()
        df["txn_norm"] = df["txn_type"].fillna("").astype(str).str.lower().str.strip()
        df["mode_norm"] = df["mode_of_acq"].fillna("").astype(str).str.lower().str.strip()
        df["qty"] = pd.to_numeric(df["qty"], errors="coerce").fillna(0).astype("int64")
        df["value_rs"] = pd.to_numeric(df["value_rs"], errors="coerce").fillna(0.0)
        df["from_date"] = pd.to_datetime(df["from_date"], errors="coerce")
        df["to_date"] = pd.to_datetime(df["to_date"], errors="coerce")
        df["reported_date"] = pd.to_datetime(df["reported_date"], errors="coerce")
        df["eff_date"] = df["to_date"].fillna(df["from_date"]).fillna(df["reported_date"])
    return df


@st.cache_data(show_spinner="Loading company market caps...")
def load_company_mcap() -> pd.DataFrame:
    sql = """
        SELECT
            isin,
            nse_code,
            bse_code,
            company_name,
            mcap_cr
        FROM gvfin.company_mcap;
    """
    with get_db_connection() as conn:
        df = pd.read_sql(sql, conn)

    if not df.empty:
        df["isin"] = df["isin"].fillna("").astype(str).str.strip()
        df["nse_code"] = df["nse_code"].fillna("").astype(str).str.strip()
        df["bse_code"] = df["bse_code"].fillna("").astype(str).str.strip()
        df["company_name"] = df["company_name"].fillna("").astype(str).str.strip()
        df["mcap_cr"] = pd.to_numeric(df["mcap_cr"], errors="coerce").fillna(0.0)
    return df


def aggregate_companies(
    pit_df: pd.DataFrame,
    mcap_df: pd.DataFrame,
    lookback_days: int,
    min_mcap_cr: float,
    include_block: bool,
) -> pd.DataFrame:
    cutoff = pd.Timestamp.now().normalize() - pd.Timedelta(days=lookback_days)

    allowed_modes = {"market purchase", "market sale", "open market"}
    if include_block:
        allowed_modes.add("block deal")

    filtered = pit_df[
        (pit_df["isin"] != "")
        & (pit_df["eff_date"] >= cutoff)
        & (pit_df["txn_norm"].isin(["acquisition", "buy", "disposal", "sale", "sell"]))
        & (pit_df["mode_norm"].isin(allowed_modes))
        & (pit_df["value_rs"] > 0)
        ].copy()

    if filtered.empty:
        return pd.DataFrame()

    # Deduplicate revised filings lacking prevAppId (keep latest reported_date)
    filtered = (
        filtered.sort_values("reported_date", ascending=True)
        .drop_duplicates(
            subset=["isin", "person_name", "from_date", "to_date", "txn_norm", "qty", "value_rs"],
            keep="last",
        )
        .copy()
    )

    is_buy = filtered["txn_norm"].isin(["acquisition", "buy"])
    filtered["signed_val_rs"] = filtered["value_rs"].where(is_buy, -filtered["value_rs"])

    # Group by ISIN first, then merge company_mcap on the much smaller result
    grouped = (
        filtered.groupby("isin", as_index=False)
        .agg(
            net_rs=("signed_val_rs", "sum"),
            pit_nse=("nse_code", "first"),
            pit_bse=("bse_code", "first"),
            pit_name=("company_name", "first"),
        )
    )

    mcap_eligible = mcap_df[mcap_df["mcap_cr"] >= min_mcap_cr]
    merged = grouped.merge(
        mcap_eligible,
        on="isin",
        how="inner",
        suffixes=("_pit", "_mcap"),
    )

    if merged.empty:
        return pd.DataFrame()

    merged["Company"] = merged["company_name"].where(merged["company_name"] != "", merged["pit_name"])
    merged["ticker"] = merged["nse_code"].where(
        merged["nse_code"] != "",
        merged["pit_nse"].where(
            merged["pit_nse"] != "",
            merged["bse_code"].where(merged["bse_code"] != "", merged["pit_bse"]),
        ),
    )
    merged["MCap (₹ Cr)"] = merged["mcap_cr"]
    merged["Net Value (₹ Cr)"] = merged["net_rs"] / 1e7
    merged["Net % of MCap"] = (merged["Net Value (₹ Cr)"] / merged["mcap_cr"]) * 100.0
    merged["Screener URL"] = [
        f"https://www.screener.in/company/{t}/consolidated/"
        for t in merged["ticker"]
    ]
    merged["Company Link"] = [
        f"https://www.screener.in/company/{t}/consolidated/#{quote(name, safe=' ')}"
        for t, name in zip(merged["ticker"], merged["Company"])
    ]
    return merged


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


# --- Compact Layout CSS ---
st.markdown(
    """
    <style>
        .block-container, section.stMain .block-container, .stAppViewBlockContainer {
            padding-top: 0.75rem !important;
            padding-bottom: 1.0rem !important;
        }
        header.stAppHeader {
            background-color: transparent !important;
            height: 2rem !important;
        }
        div[data-testid="stHorizontalBlock"] {
            align-items: center !important;
        }
    </style>
    """,
    unsafe_allow_html=True,
)

# --- Single-Line Compact Filter Bar ---
period_map = {"1M": 30, "3M": 90, "6M": 180, "1Y": 365}

f1, f2, f3, f4 = st.columns([1.2, 1.3, 1.1, 1.0], vertical_alignment="center")
with f1:
    period_label = st.select_slider(
        "Trailing",
        options=["1M", "3M", "6M", "1Y"],
        value="3M",
    )
with f2:
    min_mcap_cr = st.select_slider(
        "Min MCap (₹ Cr)",
        options=[200, 500, 1000, 5000],
        value=1000,
    )
with f3:
    top_n = st.select_slider(
        "Top N",
        options=[5, 10, 15, 20],
        value=10,
    )
with f4:
    include_block = st.checkbox("Include Block Deals", value=False)

# --- Load Cached Data (Zero Network Calls on Filter Change) ---
pit_df = load_pit_filings()
mcap_df = load_company_mcap()

if pit_df.empty:
    st.info("No active filings in `gvfin.pit_filings`. Use the Sync button at the bottom to fetch data.")
elif mcap_df.empty:
    st.warning("No companies found in `gvfin.company_mcap`. Upload a CSV via **Company MCap Upload**.")
else:
    agg_df = aggregate_companies(
        pit_df,
        mcap_df,
        lookback_days=period_map[period_label],
        min_mcap_cr=float(min_mcap_cr),
        include_block=include_block,
    )

    if agg_df.empty:
        st.warning("No open-market equity transactions match the selected filters.")
    else:
        top_disp = (
            agg_df[agg_df["Net Value (₹ Cr)"] < 0]
            .assign(_abs=lambda d: d["Net % of MCap"].abs())
            .sort_values("_abs", ascending=False)
            .head(top_n)
            .reset_index(drop=True)
        )
        top_acq = (
            agg_df[agg_df["Net Value (₹ Cr)"] > 0]
            .sort_values("Net % of MCap", ascending=False)
            .head(top_n)
            .reset_index(drop=True)
        )

        # --- Butterfly Chart (Left = Net Sell, Right = Net Buy, Outside Combined Labels) ---
        max_rows = max(len(top_disp), len(top_acq))
        butterfly_records = []

        for idx in range(max_rows):
            rank = idx + 1
            if idx < len(top_disp):
                r = top_disp.iloc[idx]
                butterfly_records.append({
                    "Rank": rank,
                    "Company": r["Company"],
                    "Net % of MCap": float(r["Net % of MCap"]),
                    "Net Value (₹ Cr)": float(r["Net Value (₹ Cr)"]),
                    "MCap (₹ Cr)": float(r["MCap (₹ Cr)"]),
                    "Direction": "Net Sell",
                    "Screener URL": r["Screener URL"],
                    "Label": f"({r['Net % of MCap']:+.2f}%) {r['Company']}",
                })
            if idx < len(top_acq):
                r = top_acq.iloc[idx]
                butterfly_records.append({
                    "Rank": rank,
                    "Company": r["Company"],
                    "Net % of MCap": float(r["Net % of MCap"]),
                    "Net Value (₹ Cr)": float(r["Net Value (₹ Cr)"]),
                    "MCap (₹ Cr)": float(r["MCap (₹ Cr)"]),
                    "Direction": "Net Buy",
                    "Screener URL": r["Screener URL"],
                    "Label": f"{r['Company']} ({r['Net % of MCap']:+.2f}%)",
                })

        bf_df = pd.DataFrame(butterfly_records)
        max_abs_pct = max(bf_df["Net % of MCap"].abs().max() * 1.55, 0.5)
        chart_h = max(420, max_rows * 44)

        base = alt.Chart(bf_df).encode(
            y=alt.Y("Rank:O", title="Rank", axis=alt.Axis(labelAngle=0, labelFontSize=12, titleFontSize=12)),
        )

        bars = base.mark_bar(cornerRadiusEnd=3, height=26).encode(
            x=alt.X(
                "Net % of MCap:Q",
                scale=alt.Scale(domain=[-max_abs_pct, max_abs_pct]),
                title="Net % of Market Cap (← Net Sell | Net Buy →)",
                axis=alt.Axis(labelFontSize=12, titleFontSize=12),
            ),
            color=alt.Color(
                "Direction:N",
                scale=alt.Scale(domain=["Net Buy", "Net Sell"], range=["#16a34a", "#dc2626"]),
                legend=alt.Legend(orient="top", title=None, labelFontSize=12),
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

        buy_labels = (
            base.transform_filter(alt.datum.Direction == "Net Buy")
            .mark_text(align="left", baseline="middle", dx=8, fontSize=13, fontWeight="bold", color="#15803d")
            .encode(x="Net % of MCap:Q", text="Label:N", href="Screener URL:N")
        )

        sell_labels = (
            base.transform_filter(alt.datum.Direction == "Net Sell")
            .mark_text(align="right", baseline="middle", dx=-8, fontSize=13, fontWeight="bold", color="#b91c1c")
            .encode(x="Net % of MCap:Q", text="Label:N", href="Screener URL:N")
        )

        zero_rule = alt.Chart(pd.DataFrame({"x": [0]})).mark_rule(color="#64748b", strokeWidth=1.5).encode(x="x:Q")
        butterfly_chart = (bars + buy_labels + sell_labels + zero_rule).properties(height=chart_h)
        render_vega_new_tab(butterfly_chart, chart_h)

        # --- Side-by-Side Mirrored Tables ---
        col_config = {
            "Company Link": st.column_config.LinkColumn(
                "Company",
                help="Click to open company consolidated page on Screener.in",
                display_text=r"https://www\.screener\.in/company/[^/]+/consolidated/#(.+)",
            ),
            "MCap (₹ Cr)": st.column_config.NumberColumn(format="%.1f"),
            "Net Value (₹ Cr)": st.column_config.NumberColumn(format="%+.2f"),
            "Net % of MCap": st.column_config.NumberColumn(format="%+.3f%%"),
        }

        sell_cols = ["Net % of MCap", "Net Value (₹ Cr)", "MCap (₹ Cr)", "Company Link"]
        buy_cols = ["Company Link", "MCap (₹ Cr)", "Net Value (₹ Cr)", "Net % of MCap"]

        t_left, t_right = st.columns(2)
        with t_left:
            st.caption(f"Top {top_n} Net Sell")
            st.dataframe(top_disp[sell_cols], column_config=col_config, use_container_width=True, hide_index=True)
        with t_right:
            st.caption(f"Top {top_n} Net Buy")
            st.dataframe(top_acq[buy_cols], column_config=col_config, use_container_width=True, hide_index=True)

# --- Sync Controls at Bottom ---
st.divider()
s_col1, s_col2, s_col3 = st.columns([1.2, 1.4, 3.4], vertical_alignment="center")
with s_col1:
    force_sync = st.checkbox("Bypass 30-min cooldown", value=False)
with s_col2:
    if st.button("Sync NSE PIT Data", use_container_width=True):
        last_ts = st.session_state.get("last_pit_sync_ts", 0)
        elapsed = time.time() - last_ts
        if last_ts > 0 and elapsed < SYNC_COOLDOWN_SEC and not force_sync:
            mins_left = int((SYNC_COOLDOWN_SEC - elapsed) // 60) + 1
            st.warning(f"Synced recently. Wait ~{mins_left} min or bypass cooldown.")
        else:
            with st.spinner("Syncing NSE PIT filings..."):
                try:
                    run_pit_sync()
                    st.session_state["last_pit_sync_ts"] = time.time()
                    load_pit_filings.clear()
                    load_company_mcap.clear()
                    st.success("Sync complete.")
                    st.rerun()
                except Exception as e:
                    st.error(f"Sync failed: {e}")
with s_col3:
    latest_dt = pit_df["reported_date"].max() if not pit_df.empty else None
    latest_str = latest_dt.strftime("%Y-%m-%d") if pd.notna(latest_dt) else "—"
    st.caption(f"Cached: {len(pit_df):,} active txns | {len(mcap_df):,} MCap stocks | Latest filing: {latest_str}")