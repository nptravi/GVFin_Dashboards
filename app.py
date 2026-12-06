import streamlit as st

st.set_page_config(
    page_title="GVFin Dashboards",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# Register dashboard modules here as you build them
PAGES = [
    st.Page(
        "bse_insider_trading.py",
        title="BSE Insider Trading",
        icon="📊",
        default=True,
    ),
    # Future dashboards plug in right below, e.g.:
    # st.Page("bulk_block_deals.py", title="Bulk & Block Deals", icon="🏛️"),
]

nav = st.navigation(PAGES, position="top")
nav.run()