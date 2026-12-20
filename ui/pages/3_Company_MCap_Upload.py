import streamlit as st
from database.connection import get_db_connection
from services.company_mcap_service import REQUIRED_COLUMNS, upsert_company_mcap

st.title("Company Market Cap Upload")
st.caption("Upload a Screener.in CSV export to update `gvfin.company_mcap`.")

with get_db_connection() as conn:
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*), MAX(updated_at) FROM gvfin.company_mcap;")
        total_companies, last_updated = cur.fetchone()

c1, c2 = st.columns(2)
c1.metric("Companies in DB", f"{total_companies:,}")
c2.metric("Last Updated", str(last_updated)[:19] if last_updated else "—")

with st.expander("Required CSV columns"):
    st.write(", ".join(f"`{c}`" for c in REQUIRED_COLUMNS))
    st.caption("Extra columns and missing unused columns are safely ignored.")

uploaded_file = st.file_uploader("Choose Screener.in CSV file", type=["csv"])

if uploaded_file is not None:
    if st.button("Upload & Upsert to DB", type="primary"):
        try:
            with st.spinner("Processing CSV and upserting into Supabase..."):
                stats = upsert_company_mcap(uploaded_file)

            st.success(f"Upserted **{stats['upserted']:,}** companies into `gvfin.company_mcap`.")
            if stats["skipped_invalid"]:
                st.warning(f"Skipped {stats['skipped_invalid']:,} row(s) missing ISIN or Name.")
            if stats["ignored_extra_columns"]:
                st.info(f"Ignored extra column(s): {', '.join(stats['ignored_extra_columns'])}")
        except ValueError as e:
            st.error(str(e))
        except Exception as e:
            st.error(f"Upload failed: {e}")