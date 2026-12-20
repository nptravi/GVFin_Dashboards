from database.connection import get_db_connection

with get_db_connection() as conn:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT txn_type, mode_of_acq, security_type, COUNT(*)
            FROM gvfin.pit_filings
            WHERE is_superseded = FALSE
            GROUP BY txn_type, mode_of_acq, security_type
            ORDER BY COUNT(*) DESC;
        """)
        rows = cur.fetchall()

print(f"{'txn_type':<25} {'mode_of_acq':<30} {'security_type':<20} {'count':>6}")
print("-" * 85)
for txn_type, mode_of_acq, security_type, count in rows:
    print(f"{str(txn_type):<25} {str(mode_of_acq):<30} {str(security_type):<20} {count:>6}")