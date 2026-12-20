from pathlib import Path
import pandas as pd
from psycopg2.extras import execute_values

from database.connection import get_db_connection

CSV_PATH = Path(__file__).resolve().parent / "mcap1000plus.csv"


def clean_str(val) -> str | None:
    if pd.isna(val):
        return None
    s = str(val).strip()
    return s if s else None


def clean_num(val) -> float | None:
    if pd.isna(val):
        return None
    try:
        return float(str(val).replace(",", "").strip())
    except ValueError:
        return None


def main():
    if not CSV_PATH.exists():
        raise FileNotFoundError(f"CSV not found: {CSV_PATH}")

    df = pd.read_csv(CSV_PATH, dtype={"BSE Code": str, "NSE Code": str, "ISIN Code": str})
    rows = []

    for _, r in df.iterrows():
        isin = clean_str(r.get("ISIN Code"))
        name = clean_str(r.get("Name"))
        if not isin or not name:
            continue

        rows.append((
            isin[:12],
            clean_str(r.get("BSE Code")),
            clean_str(r.get("NSE Code")),
            name,
            clean_str(r.get("Industry Group")),
            clean_num(r.get("Market Capitalization")) or 0.0,
            clean_num(r.get("Current Price")),
            clean_num(r.get("Number of equity shares")),
        ))

    if not rows:
        print("No valid rows found in CSV.")
        return

    sql = """
            INSERT INTO gvfin.company_mcap (
                isin, bse_code, nse_code, company_name, industry_group,
                mcap_cr, ref_price, shares_cr
            ) VALUES %s
            ON CONFLICT (isin) DO UPDATE SET
                bse_code = EXCLUDED.bse_code,
                nse_code = EXCLUDED.nse_code,
                company_name = EXCLUDED.company_name,
                industry_group = EXCLUDED.industry_group,
                mcap_cr = EXCLUDED.mcap_cr,
                ref_price = EXCLUDED.ref_price,
                shares_cr = EXCLUDED.shares_cr,
                updated_at = CURRENT_TIMESTAMP;
        """

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            execute_values(cur, sql, rows, page_size=500)

    print(f"Upserted {len(rows):,} companies into gvfin.company_mcap.")


if __name__ == "__main__":
    main()