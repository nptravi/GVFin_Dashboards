from pathlib import Path
from database.connection import run_ddl_script, check_db_health

sql = Path("database/sql/001_gvfin_ddl.sql").read_text(encoding="utf-8")
res = run_ddl_script(sql)
print("DDL result:", res)
print("Health check:", check_db_health())