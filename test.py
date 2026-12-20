import xml.etree.ElementTree as ET
from curl_cffi import requests as cffi_requests

url = "https://nsearchives.nseindia.in/corporate/xbrl/IT_2460_WebXMLFile_20261016_164737250.xml"
sess = cffi_requests.Session(impersonate="firefox")
sess.get("https://www.nseindia.in/companies-listing/corporate-filings-insider-trading", timeout=25)
xml_bytes = sess.get(url, timeout=25).content

root = ET.fromstring(xml_bytes)
for elem in root.iter():
    text = (elem.text or "").strip()
    if text:
        tag = elem.tag.split("}", 1)[-1]
        ctx = elem.attrib.get("contextRef", "")
        print(f"[{ctx}] {tag} = {text}")