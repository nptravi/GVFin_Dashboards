import os
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from curl_cffi import requests as cffi_requests
from psycopg2.extras import execute_values

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

from database.connection import get_db_connection

# --- Configuration ---
BACKFILL_DAYS = 365     # Used automatically when gvfin.pit_filings is empty
OVERLAP_DAYS = 14       # Routine overlap from latest reported_date
XML_SLEEP_SEC = 0.25    # Polite pause between XBRL XML downloads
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


def get_sync_window(end_dt):
    """Decide from_date: 365 days if DB is empty, else max(MAX(reported_date) - 14d, today - 365d)."""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT MAX(reported_date) FROM gvfin.pit_filings;")
            max_dt = cur.fetchone()[0]

    backfill_start = end_dt - timedelta(days=BACKFILL_DAYS)
    if max_dt is None:
        start_dt = backfill_start
    else:
        start_dt = max(max_dt - timedelta(days=OVERLAP_DAYS), backfill_start)

    if start_dt > end_dt:
        start_dt = end_dt
    return start_dt, end_dt


def parse_pit_xbrl(xml_bytes: bytes, meta: dict) -> tuple[list[tuple], str | None, str | None, bool]:
    """
    Parse one NSE PIT XBRL XML file into row tuples for gvfin.pit_filings.
    Returns: (rows, superseded_app_id, skip_reason, auto_approve)
    """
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
    instrument_types: set[str] = set()

    for disc_ref, d in disclosures.items():
        inst_type = (d.get("TypeOfInstrument") or "").strip()
        if inst_type:
            instrument_types.add(inst_type)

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
            inst_type or "Equity",
            txn_type,
            (d.get("ModeOfAcquisitionOrDisposal") or "").strip(),
            qty,
            val_rs,
            from_dt,
            to_dt,
            reported_date,
        ))

    superseded_app_id = prev_app_id if (is_revision and prev_app_id) else None

    if not rows:
        non_equity = sorted(t for t in instrument_types if t.lower() not in {"equity", "equity shares", ""})
        if non_equity:
            return [], superseded_app_id, f"Non-equity: {', '.join(non_equity)}", True
        return [], superseded_app_id, "No equity disclosures found", False

    return rows, superseded_app_id, None, False


def record_skipped_xml(xml_file: str, nse_code: str | None, xml_url: str, reason: str, auto_approve: bool = False):
    """Upsert a failed or non-equity XML into gvfin.pit_skipped_xmls."""
    sql = """
        INSERT INTO gvfin.pit_skipped_xmls (
            xml_file, nse_code, xml_url, reason, is_approved, attempts, first_seen_at, last_seen_at, reviewed_at
        ) VALUES (
            %s, %s, %s, %s, %s, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP,
            CASE WHEN %s THEN CURRENT_TIMESTAMP ELSE NULL END
        )
        ON CONFLICT (xml_file) DO UPDATE SET
            nse_code = COALESCE(EXCLUDED.nse_code, gvfin.pit_skipped_xmls.nse_code),
            xml_url = COALESCE(EXCLUDED.xml_url, gvfin.pit_skipped_xmls.xml_url),
            reason = EXCLUDED.reason,
            is_approved = gvfin.pit_skipped_xmls.is_approved OR EXCLUDED.is_approved,
            attempts = gvfin.pit_skipped_xmls.attempts + 1,
            last_seen_at = CURRENT_TIMESTAMP,
            reviewed_at = CASE
                WHEN gvfin.pit_skipped_xmls.is_approved THEN gvfin.pit_skipped_xmls.reviewed_at
                WHEN EXCLUDED.is_approved THEN CURRENT_TIMESTAMP
                ELSE NULL
            END;
    """
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (xml_file, nse_code, xml_url, reason, auto_approve, auto_approve))


def upsert_batch(rows: list[tuple], superseded_ids: set[str], succeeded_xmls: set[str]) -> int:
    if not rows and not superseded_ids and not succeeded_xmls:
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
            if succeeded_xmls:
                cur.execute(
                    "DELETE FROM gvfin.pit_skipped_xmls WHERE xml_file = ANY(%s);",
                    (list(succeeded_xmls),),
                )

    return len(rows)


def retry_pending_skipped(sess) -> int:
    """Retry any unapproved XMLs in gvfin.pit_skipped_xmls directly via xml_url."""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT xml_file, nse_code, xml_url
                FROM gvfin.pit_skipped_xmls
                WHERE is_approved = FALSE AND xml_url IS NOT NULL;
            """)
            pending = cur.fetchall()

    if not pending:
        return 0

    print(f"\nRetrying {len(pending)} pending skipped XML(s)...")
    batch_rows: list[tuple] = []
    superseded_ids: set[str] = set()
    succeeded_xmls: set[str] = set()

    for xml_file, nse_code, xml_url in pending:
        meta = {"symbol": nse_code, "xmlFileName": xml_url}
        try:
            r_xml = sess.get(xml_url, timeout=25)
            if r_xml.status_code == 200:
                parsed_rows, sup_id, skip_reason, auto_approve = parse_pit_xbrl(r_xml.content, meta)
                if parsed_rows:
                    batch_rows.extend(parsed_rows)
                    succeeded_xmls.add(xml_file)
                    if sup_id:
                        superseded_ids.add(sup_id)
                else:
                    record_skipped_xml(xml_file, nse_code, xml_url, skip_reason or "No disclosures", auto_approve)
                    label = "AUTO-BLACKLISTED" if auto_approve else "STILL PENDING"
                    print(f"  [{label}] {nse_code} | {xml_file} ({skip_reason})")
            else:
                reason = f"HTTP {r_xml.status_code}"
                record_skipped_xml(xml_file, nse_code, xml_url, reason, auto_approve=False)
                print(f"  [STILL PENDING] {nse_code} | {xml_file} ({reason})")
        except Exception as e:
            reason = f"{type(e).__name__}: {str(e)[:120]}"
            record_skipped_xml(xml_file, nse_code, xml_url, reason, auto_approve=False)
            print(f"  [STILL PENDING] {nse_code} | {xml_file} ({reason})")
        time.sleep(XML_SLEEP_SEC)

    if batch_rows or superseded_ids or succeeded_xmls:
        return upsert_batch(batch_rows, superseded_ids, succeeded_xmls)
    return 0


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
            cur.execute("""
                SELECT DISTINCT xml_file FROM gvfin.pit_filings
                UNION
                SELECT xml_file FROM gvfin.pit_skipped_xmls WHERE is_approved = TRUE;
            """)
            skip_xmls = {r[0] for r in cur.fetchall()}

    print(f"Known / approved-skipped XML files in DB: {len(skip_xmls):,}")

    end_dt = datetime.now().date()
    start_dt, end_dt = get_sync_window(end_dt)
    span_days = (end_dt - start_dt).days + 1
    chunk_days = min(span_days, 365)
    print(f"Sync window: {start_dt} -> {end_dt} ({span_days} days)")

    cursor = start_dt
    total_rows = 0

    while cursor <= end_dt:
        chunk_end = min(cursor + timedelta(days=chunk_days - 1), end_dt)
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
            if f.get("xmlFileName") and extract_xml_filename(f["xmlFileName"]) not in skip_xmls
        ]
        total_xmls = len(new_filings)
        print(f"  Total filings: {len(filings)} | New/retry XMLs to download: {total_xmls}")

        batch_rows: list[tuple] = []
        superseded_ids: set[str] = set()
        succeeded_xmls: set[str] = set()

        for idx, meta in enumerate(new_filings, start=1):
            xml_url = meta["xmlFileName"]
            xml_file = extract_xml_filename(xml_url)
            nse_code = (meta.get("symbol") or "").strip()[:50] or None

            try:
                r_xml = sess.get(xml_url, timeout=25)
                if r_xml.status_code == 200:
                    parsed_rows, sup_id, skip_reason, auto_approve = parse_pit_xbrl(r_xml.content, meta)
                    if parsed_rows:
                        batch_rows.extend(parsed_rows)
                        succeeded_xmls.add(xml_file)
                        skip_xmls.add(xml_file)
                        if sup_id:
                            superseded_ids.add(sup_id)
                    else:
                        record_skipped_xml(xml_file, nse_code, xml_url, skip_reason or "No disclosures", auto_approve)
                        status_lbl = "AUTO-BLACKLISTED" if auto_approve else "QUEUED FOR REVIEW"
                        print(f"    [{status_lbl}] {nse_code} | {xml_file} ({skip_reason})")
                        if auto_approve:
                            skip_xmls.add(xml_file)
                else:
                    reason = f"HTTP {r_xml.status_code}"
                    record_skipped_xml(xml_file, nse_code, xml_url, reason, auto_approve=False)
                    print(f"    [QUEUED FOR REVIEW] {nse_code} | {xml_file} ({reason})")
            except Exception as e:
                reason = f"{type(e).__name__}: {str(e)[:120]}"
                record_skipped_xml(xml_file, nse_code, xml_url, reason, auto_approve=False)
                print(f"    [QUEUED FOR REVIEW] {nse_code} | {xml_file} ({reason})")

            if len(batch_rows) >= 200:
                total_rows += upsert_batch(batch_rows, superseded_ids, succeeded_xmls)
                pending = total_xmls - idx
                print(f"    Upserted batch | XMLs: {idx:,}/{total_xmls:,} ({pending:,} pending) | Total txns: {total_rows:,}")
                batch_rows.clear()
                superseded_ids.clear()
                succeeded_xmls.clear()

            time.sleep(XML_SLEEP_SEC)

        if batch_rows or superseded_ids or succeeded_xmls:
            total_rows += upsert_batch(batch_rows, superseded_ids, succeeded_xmls)
            print(f"  Chunk upserted | XMLs: {total_xmls:,}/{total_xmls:,} (0 pending) | Total txns: {total_rows:,}")

        cursor = chunk_end + timedelta(days=1)
        time.sleep(CHUNK_SLEEP_SEC)

    total_rows += retry_pending_skipped(sess)
    print(f"\nDone. Total rows upserted into gvfin.pit_filings: {total_rows:,}")


if __name__ == "__main__":
    main()