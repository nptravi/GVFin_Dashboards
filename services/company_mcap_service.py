import os
import sys
from pathlib import Path
from typing import BinaryIO, Union

import pandas as pd
from psycopg2.extras import execute_values

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

from database.connection import get_db_connection

# Only these columns are required; extra or missing unused columns are ignored
REQUIRED_COLUMNS = [
    "ISIN Code",
    "BSE Code",
    "NSE Code",
    "Name",
    "Industry Group",
    "Market Capitalization",
    "Current Price",
    "Number of equity shares",
]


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


def parse_company_mcap_csv(source: Union[str, Path, BinaryIO]) -> tuple[list[tuple], dict]:
    """
    Read and validate a Screener.in company market-cap CSV.
    Tolerates extra columns and missing unused columns.
    Returns (rows_for_db, stats_dict).
    """
    df = pd.read_csv(
        source,
        dtype={"BSE Code": str, "NSE Code": str, "ISIN Code": str},
    )
    # Normalize headers to tolerate leading/trailing whitespace
    df.columns = [str(c).strip() for c in df.columns]

    missing = [col for col in REQUIRED_COLUMNS if col not in df.columns]
    if missing:
        raise ValueError(f"Missing required CSV column(s): {', '.join(missing)}")

    # Keep only the columns we actually use
    df_used = df[REQUIRED_COLUMNS]
    rows: list[tuple] = []
    skipped_invalid = 0

    for _, r in df_used.iterrows():
        isin = clean_str(r["ISIN Code"])
        name = clean_str(r["Name"])
        if not isin or not name:
            skipped_invalid += 1
            continue

        rows.append((
            isin[:12],
            clean_str(r["BSE Code"]),
            clean_str(r["NSE Code"]),
            name,
            clean_str(r["Industry Group"]),
            clean_num(r["Market Capitalization"]) or 0.0,
            clean_num(r["Current Price"]),
            clean_num(r["Number of equity shares"]),
        ))

    extra_cols = [c for c in df.columns if c not in REQUIRED_COLUMNS]
    stats = {
        "total_csv_rows": len(df),
        "valid_rows": len(rows),
        "skipped_invalid": skipped_invalid,
        "ignored_extra_columns": extra_cols,
    }
    return rows, stats


def upsert_company_mcap(source: Union[str, Path, BinaryIO]) -> dict:
    """Parse CSV and upsert valid companies into gvfin.company_mcap."""
    rows, stats = parse_company_mcap_csv(source)
    if not rows:
        stats["upserted"] = 0
        return stats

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

    stats["upserted"] = len(rows)
    return stats


def main():
    if len(sys.argv) < 2:
        print("Usage: python services/company_mcap_service.py <path_to_csv>")
        return

    csv_path = Path(sys.argv[1])
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV not found: {csv_path}")

    stats = upsert_company_mcap(csv_path)
    print(f"Upserted {stats['upserted']:,} companies into gvfin.company_mcap.")
    if stats["skipped_invalid"]:
        print(f"Skipped {stats['skipped_invalid']:,} row(s) missing ISIN or Name.")
    if stats["ignored_extra_columns"]:
        print(f"Ignored extra column(s): {', '.join(stats['ignored_extra_columns'])}")


if __name__ == "__main__":
    main()