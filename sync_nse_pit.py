import os
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from urllib.parse import urlparse

from curl_cffi import requests as cffi_requests
from psycopg2.extras import execute_values

from database.connection import get_db_connection

# --- Configuration ---
DAYS_BACK = 365          # Test with 15 first, then 365 for full backfill, 7 for routine sync
CHUNK_DAYS = 365         # Safe date window per NSE API call
XML_SLEEP_SEC = 0.15    # Polite pause between XBRL XML downloads
CHUNK_SLEEP_SEC = 0.8   # Polite pause between date-window list calls

NSE_PAGE_URL = "https://www.nseindia.in/companies-listing/corporate-filings-insider-trading"
NSE_API_URL = "https://www.nseindia.in/api/corporates-pit-gg"
API_HEADERS = {
    "Accept": "*/*",
    "Referer": NSE_PAGE_URL,
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
}


def to_int(val: str) -> int:
    try:
        return int(float(str(val).replace(",", "").strip()))
    except Exception:
        return 0


def to_float(val: str) -> float:
    try:
        return float(str(val).replace(",", "").strip())
    except Exception:
        return 0.0


def extract_xml_filename(url: str) -> str:
    return os.path.basename(urlparse(url).path)


def parse_pit_xbrl(xml_bytes: bytes, meta: dict) -> tuple[list[tuple], str | None]:
    """Parse one NSE PIT XBRL XML file into row tuples for gvfin.pit_filings."""
    root = ET.fromstring(xml_bytes)

    main: dict[str, str] = {}
    disclosures: dict[str, dict[str, str]] = {}

    for elem in root.iter():
        text = (elem.text or "").strip()
        if not text:
            continue
        tag = elem.tag.split("}", 1)[-1]
        ctx = elem.attrib.get("contextRef", "")
        if ctx == "MainI":
            main[tag] = text
        elif ctx.startswith("Disclosure"):
            disclosures.setdefault(ctx, {})[tag] = text

    xml_url = meta.get("xmlFileName") or ""
    xml_file = extract_xml_filename(xml_url)
    app_id = str(meta.get("appId") or "") or None
    prev_app_id = str(meta.get("prevAppId") or "") or None
    is_revision = (
        str(main.get("RevisedFilling", "")).lower() == "true"
        or str(meta.get("typeOfSubmission", "")).lower() == "revision"
    )

    isin = (main.get("ISINCode") or "").strip()[:12] or None
    bse_code = (main.get("ScripCode") or "").strip()[:20] or None
    nse_code = (main.get("Symbol") or meta.get("symbol") or "").strip()[:50] or None
    company_name = (main.get("NameOfTheCompany") or meta.get("companyName") or "").strip()
    reported_date = main.get("DateOfFiling") or None

    rows = []
    for disc_ref, d in disclosures.items():
        person_name = (d.get("NameOfThePerson") or "").strip()
        txn_type = (d.get("SecuritiesAcquiredOrDisposedTransactionType") or "").strip()[:40]
        if not person_name or not txn_type:
            continue

        qty = to_int(d.get("SecuritiesAcquiredOrDisposedNumberOfSecurity", "0"))
        val_rs = to_float(d.get("SecuritiesAcquiredOrDisposedValueOfSecurity", "0"))
        from_dt = d.get("DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyFromDate") or None
        to_dt = d.get("DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyToDate") or None

        rows.append((
            xml_file,
            disc_ref[:30],
            app_id,
            prev_app_id,
            False,  # is_superseded
            isin,
            bse_code,
            nse_code,
            company_name,
            person_name,
            (d.get("CategoryOfPerson") or "").strip(),
            (d.get("TypeOfInstrument") or "Equity").strip(),
            txn_type,
            (d.get("ModeOfAcquisitionOrDisposal") or "").strip(),
            qty,
            val_rs,
            from_dt,
            to_dt,
            reported_date,
        ))

    superseded_app_id = prev_app_id if (is_revision and prev_app_id) else None
    return rows, superseded_app_id


def upsert_batch(rows: list[tuple], superseded_ids: set[str]) -> int:
    if not rows and not superseded_ids:
        return 0

    upsert_sql = """
        INSERT INTO gvfin.pit_filings (
            xml_file, disclosure_ref, app_id, prev_app_id, is_superseded,
            isin, bse_code, nse_code, company_name,
            person_name, person_category, security_type, txn_type, mode_of_acq,
            qty, value_rs, from_date, to_date, reported_date
        ) VALUES %s
        ON CONFLICT (xml_file, disclosure_ref) DO UPDATE SET
            app_id = EXCLUDED.app_id,
            prev_app_id = EXCLUDED.prev_app_id,
            mode_of_acq = EXCLUDED.mode_of_acq,
            qty = EXCLUDED.qty,
            value_rs = EXCLUDED.value_rs,
            fetched_at = CURRENT_TIMESTAMP;
    """

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if superseded_ids:
                cur.execute(
                    """
                    UPDATE gvfin.pit_filings
                    SET is_superseded = TRUE
                    WHERE app_id = ANY(%s);
                    """,
                    (list(superseded_ids),),
                )
            if rows:
                execute_values(cur, upsert_sql, rows, page_size=500)

    return len(rows)


def main():
    sess = cffi_requests.Session(impersonate="firefox")
    sess.headers.update({
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-GB,en;q=0.9",
    })

    print("Priming NSE session...")
    sess.get(NSE_PAGE_URL, timeout=25)
    time.sleep(1.0)

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT xml_file FROM gvfin.pit_filings;")
            existing_xmls = {r[0] for r in cur.fetchall()}

    print(f"Existing XML files in gvfin.pit_filings: {len(existing_xmls):,}")

    end_dt = datetime.now().date()
    start_dt = end_dt - timedelta(days=DAYS_BACK)
    cursor = start_dt
    total_rows = 0

    while cursor <= end_dt:
        chunk_end = min(cursor + timedelta(days=CHUNK_DAYS - 1), end_dt)
        params = {
            "index": "equities",
            "from_date": cursor.strftime("%d-%m-%Y"),
            "to_date": chunk_end.strftime("%d-%m-%Y"),
        }
        print(f"\nFetching list: {params['from_date']} -> {params['to_date']}")
        r_list = sess.get(NSE_API_URL, params=params, headers=API_HEADERS, timeout=30)

        if r_list.status_code != 200:
            print(f"  Skipped (HTTP {r_list.status_code})")
            cursor = chunk_end + timedelta(days=1)
            time.sleep(CHUNK_SLEEP_SEC)
            continue

        filings = r_list.json().get("data", [])
        new_filings = [
            f for f in filings
            if f.get("xmlFileName") and extract_xml_filename(f["xmlFileName"]) not in existing_xmls
        ]
        print(f"  Total filings: {len(filings)} | New XMLs to download: {len(new_filings)}")

        batch_rows: list[tuple] = []
        superseded_ids: set[str] = set()

        total_xmls = len(new_filings)
        for idx, meta in enumerate(new_filings, start=1):
            xml_url = meta["xmlFileName"]
            xml_file = extract_xml_filename(xml_url)
            try:
                r_xml = sess.get(xml_url, timeout=25)
                if r_xml.status_code == 200:
                    parsed_rows, sup_id = parse_pit_xbrl(r_xml.content, meta)
                    batch_rows.extend(parsed_rows)
                    if sup_id:
                        superseded_ids.add(sup_id)
                    existing_xmls.add(xml_file)
            except Exception as e:
                print(f"    XML error ({meta.get('symbol')} | {xml_file}): {e}")

            if len(batch_rows) >= 200:
                total_rows += upsert_batch(batch_rows, superseded_ids)
                pending = total_xmls - idx
                print(
                    f"    Upserted batch | XMLs: {idx:,}/{total_xmls:,} ({pending:,} pending) | Total txns: {total_rows:,}")
                batch_rows.clear()
                superseded_ids.clear()

            time.sleep(XML_SLEEP_SEC)

        if batch_rows or superseded_ids:
            total_rows += upsert_batch(batch_rows, superseded_ids)
            print(f"  Chunk upserted | XMLs: {total_xmls:,}/{total_xmls:,} (0 pending) | Total txns: {total_rows:,}")

        cursor = chunk_end + timedelta(days=1)
        time.sleep(CHUNK_SLEEP_SEC)

    print(f"\nDone. Total rows upserted into gvfin.pit_filings: {total_rows:,}")


if __name__ == "__main__":
    main()