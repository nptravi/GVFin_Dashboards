import re
import time
from curl_cffi import requests as cffi_requests

sess = cffi_requests.Session(impersonate="chrome")
sess.headers.update({
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
})

sess.get("https://www.bseindia.com/", timeout=20)
time.sleep(0.5)
page = sess.get("https://www.bseindia.com/corporates/insider_trading_new.aspx", timeout=20)
print("Page status:", page.status_code)

# 1. Extract exact API/CSV endpoints referenced inside insider_trading_new.aspx
endpoints = sorted(set(re.findall(r"BseIndiaAPI/api/[A-Za-z0-9_/]+", page.text)))
print("Endpoints inside insider_trading_new.aspx:", endpoints)

# 2. Check raw response body of InsiderTrading/w (since it returned 200 OK earlier)
r = sess.get(
    "https://api.bseindia.com/BseIndiaAPI/api/InsiderTrading/w",
    params={"fromdt": "20261125", "todt": "20261205", "scripcode": "", "segment": "0"},
    headers={
        "Accept": "*/*",
        "Origin": "https://www.bseindia.com",
        "Referer": "https://www.bseindia.com/corporates/insider_trading_new.aspx",
    },
    timeout=25,
)
print("InsiderTrading/w status:", r.status_code, "Content-Type:", r.headers.get("Content-Type"))
print("Raw preview:\n", r.text[:600])