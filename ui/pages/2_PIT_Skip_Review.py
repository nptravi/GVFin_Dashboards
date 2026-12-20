import pandas as pd
import streamlit as st
from database.connection import get_db_connection

st.title("PIT Skipped XMLs — Review Queue")

with get_db_connection() as conn:
    df = pd.read_sql(
        """
        SELECT xml_file, nse_code, reason, is_approved, attempts, first_seen_at, last_seen_at, xml_url
        FROM gvfin.pit_skipped_xmls
        ORDER BY is_approved ASC, attempts DESC, last_seen_at DESC;
        """,
        conn,
    )

if df.empty:
    st.success("No skipped or failed XMLs in queue.")
else:
    pending_count = int((~df["is_approved"]).sum())
    approved_count = int(df["is_approved"].sum())
    c1, c2 = st.columns(2)
    c1.metric("Pending Review", pending_count)
    c2.metric("Approved Blacklist", approved_count)

    st.dataframe(df, use_container_width=True, hide_index=True)

    pending_files = df.loc[~df["is_approved"], "xml_file"].tolist()
    if pending_files:
        selected = st.selectbox("Select pending XML to approve (permanently skip):", pending_files)
        if st.button("Approve & Blacklist", type="primary"):
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE gvfin.pit_skipped_xmls
                        SET is_approved = TRUE, reviewed_at = CURRENT_TIMESTAMP
                        WHERE xml_file = %s;
                        """,
                        (selected,),
                    )
            st.success(f"Approved: {selected}")
            st.rerun()