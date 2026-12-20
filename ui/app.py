import sys
from pathlib import Path
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

st.set_page_config(
    page_title="gvfin — NSE Insider Trading",
    page_icon="📊",
    layout="wide",
)

dashboard_page = st.Page("pages/1_PIT_Dashboard.py", title="PIT Dashboard", icon="📈", default=True)
skip_review_page = st.Page("pages/2_PIT_Skip_Review.py", title="Skip Review Queue", icon="🧹")
mcap_upload_page = st.Page("pages/3_Company_MCap_Upload.py", title="Company MCap Upload", icon="📤")

pg = st.navigation([dashboard_page, skip_review_page, mcap_upload_page])
pg.run()