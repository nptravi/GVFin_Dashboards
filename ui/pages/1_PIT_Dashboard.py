import streamlit as st
from database.connection import get_db_connection

st.title("NSE PIT Insider Trading Dashboard")
st.caption("Active equity filings from `gvfin.pit_filings`")

with get_db_connection() as conn:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT COUNT(*), COUNT(DISTINCT xml_file), MAX(reported_date)
            FROM gvfin.pit_filings
            WHERE is_superseded = FALSE;
        """)
        total_txns, total_xmls, latest_dt = cur.fetchone()

c1, c2, c3 = st.columns(3)
c1.metric("Active Transactions", f"{total_txns:,}")
c2.metric("XML Filings", f"{total_xmls:,}")
c3.metric("Latest Reported Date", str(latest_dt or "—"))

st.info("Filters, top-N charts, and company_mcap join will go here.")