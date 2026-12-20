import os
import time
from pathlib import Path
from urllib.parse import quote_plus
from contextlib import contextmanager
from typing import Dict, Any, List
from dotenv import load_dotenv
import psycopg2
from psycopg2 import pool
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

# Locate and load .env for local script/CLI execution
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=BASE_DIR / ".env", override=True)


def get_config_val(key: str, default: str = "") -> str:
    """
    Safely retrieves a configuration key.
    Prioritizes Streamlit secrets (cloud/dashboard runtime),
    falling back to environment variables (local .env / CLI).
    """
    try:
        import streamlit as st
        if hasattr(st, "secrets") and key in st.secrets:
            return str(st.secrets[key])
    except Exception:
        pass
    return os.getenv(key, default)


DB_USER = get_config_val("DB_USER", "postgres")
DB_PASSWORD = get_config_val("DB_PASSWORD", "")
DB_HOST = get_config_val("DB_HOST", "")
DB_PORT = get_config_val("DB_PORT", "6543")
DB_NAME = get_config_val("DB_NAME", "postgres")

EXPECTED_TABLES = {
    "gvfin": [
        "company_mcap",
        "pit_filings",
    ]
}

safe_password = quote_plus(DB_PASSWORD) if DB_PASSWORD else ""
DATABASE_URL = f"postgresql://{DB_USER}:{safe_password}@{DB_HOST}:{DB_PORT}/{DB_NAME}?sslmode=require"

_connection_pool = None
_sqlalchemy_engine = None


def init_pool(minconn=1, maxconn=10):
    """Initializes a thread-safe connection pool with SSL enabled."""
    global _connection_pool
    if _connection_pool is None or _connection_pool.closed:
        if not all([DB_USER, DB_PASSWORD, DB_HOST, DB_NAME]):
            raise ValueError("Missing database credentials (DB_USER, DB_PASSWORD, DB_HOST, DB_NAME).")
        _connection_pool = pool.ThreadedConnectionPool(
            minconn,
            maxconn,
            user=DB_USER,
            password=DB_PASSWORD,
            host=DB_HOST,
            port=DB_PORT,
            database=DB_NAME,
            sslmode="require",
            connect_timeout=10,
        )


@contextmanager
def get_db_connection():
    """
    Context manager that yields a psycopg2 connection from the pool.
    Commits on success, rolls back on error, and returns connection to pool.
    """
    global _connection_pool
    if _connection_pool is None or _connection_pool.closed:
        init_pool()

    conn = _connection_pool.getconn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        if _connection_pool and not _connection_pool.closed:
            _connection_pool.putconn(conn)


def get_engine() -> Engine:
    """Returns a pooled SQLAlchemy engine instance for pandas/DDL execution."""
    global _sqlalchemy_engine
    if _sqlalchemy_engine is None:
        _sqlalchemy_engine = create_engine(
            DATABASE_URL,
            pool_size=5,
            max_overflow=10,
            pool_recycle=1800,
            pool_pre_ping=True,
        )
    return _sqlalchemy_engine


def check_db_health() -> Dict[str, Any]:
    """Tests the database connection, measures ping latency, and inspects the gvfin schema."""
    start_time = time.time()
    found_tables: Dict[str, List[str]] = {schema: [] for schema in EXPECTED_TABLES.keys()}

    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                cur.fetchone()
                latency_ms = round((time.time() - start_time) * 1000, 2)

                cur.execute(
                    """
                    SELECT table_schema, table_name
                    FROM information_schema.tables
                    WHERE table_schema = ANY(%s)
                      AND table_type = 'BASE TABLE';
                    """,
                    (list(EXPECTED_TABLES.keys()),),
                )
                for schema, table in cur.fetchall():
                    if schema in found_tables:
                        found_tables[schema].append(table)

                return {
                    "connected": True,
                    "latency_ms": latency_ms,
                    "found_tables": found_tables,
                    "error": None,
                }
    except Exception as exc:
        return {
            "connected": False,
            "latency_ms": None,
            "found_tables": found_tables,
            "error": str(exc),
        }


def run_ddl_script(sql_content: str) -> Dict[str, Any]:
    """Executes a DDL migration script within a single transaction."""
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql_content)
        return {"success": True, "error": None}
    except Exception as exc:
        return {"success": False, "error": str(exc)}