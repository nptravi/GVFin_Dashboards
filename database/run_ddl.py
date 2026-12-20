import os
import sys
from pathlib import Path

# Ensure project root is on sys.path AND is the working directory so st.secrets finds .streamlit/secrets.toml
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

from database.connection import DB_HOST, DB_NAME, check_db_health, run_ddl_script


SQL_DIR = Path(__file__).resolve().parent / "sql"


def pick_sql_file() -> Path | None:
    sql_files = sorted(SQL_DIR.glob("*.sql"))
    if not sql_files:
        print(f"No .sql files found in {SQL_DIR}")
        return None

    # Allow passing a filename directly: python database/run_ddl.py 002_gvfin_skipped_xmls.sql
    if len(sys.argv) > 1:
        target = SQL_DIR / sys.argv[1]
        if target.exists():
            return target
        print(f"File not found: {target}")
        return None

    print(f"\nSQL files in {SQL_DIR}:")
    for idx, f in enumerate(sql_files, start=1):
        print(f"  {idx}. {f.name}")

    choice = input("\nSelect file number to preview (or Enter to cancel): ").strip()
    if not choice:
        return None

    try:
        idx = int(choice)
        if 1 <= idx <= len(sql_files):
            return sql_files[idx - 1]
    except ValueError:
        pass

    print("Invalid selection.")
    return None


def main():
    sql_file = pick_sql_file()
    if not sql_file:
        print("Cancelled.")
        return

    sql_content = sql_file.read_text(encoding="utf-8")

    print("\n" + "=" * 70)
    print(f"FILE   : {sql_file.name}")
    print(f"TARGET : {DB_HOST} / {DB_NAME}")
    print("=" * 70)
    print(sql_content.strip())
    print("=" * 70)

    confirm = input("\nExecute this SQL against Supabase? Type 'yes' to confirm: ").strip().lower()
    if confirm != "yes":
        print("Aborted. Nothing was executed.")
        return

    print("\nRunning DDL...")
    result = run_ddl_script(sql_content)
    if result["success"]:
        print("Success!")
        health = check_db_health()
        print(f"Current gvfin tables: {health['found_tables']}")
    else:
        print(f"Failed: {result['error']}")


if __name__ == "__main__":
    main()