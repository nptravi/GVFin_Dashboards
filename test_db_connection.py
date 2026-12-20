from database.connection import (
    DB_HOST,
    DB_NAME,
    DB_PASSWORD,
    DB_PORT,
    DB_USER,
    check_db_health,
)


def main():
    print("--- Loaded Config (masked) ---")
    print(f"DB_HOST     : {DB_HOST or '<EMPTY>'}")
    print(f"DB_PORT     : {DB_PORT or '<EMPTY>'}")
    print(f"DB_NAME     : {DB_NAME or '<EMPTY>'}")
    print(f"DB_USER     : {DB_USER or '<EMPTY>'}")
    print(f"DB_PASSWORD : {'<SET>' if DB_PASSWORD else '<EMPTY>'}")
    print()

    print("--- Running check_db_health() ---")
    result = check_db_health()
    print(f"Connected   : {result['connected']}")
    print(f"Latency (ms): {result['latency_ms']}")
    print(f"Found tables: {result['found_tables']}")
    print(f"Error       : {result['error']}")


if __name__ == "__main__":
    main()