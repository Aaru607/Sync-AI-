from psycopg_pool import ConnectionPool


def create_pool(database_url: str) -> ConnectionPool:
    """Create the runtime psycopg connection pool per DESIGN.md.

    - max_size=5 (PgBouncer handles primary pooling on Neon)
    - min_size=0 (does not block startup or prevent Neon scale-to-zero)
    - autocommit=False (explicit transactions)
    - prepare_threshold=None (safe with PgBouncer transaction pooling)
    - connect_timeout=10 (handles Neon scale-to-zero wakeups)
    - check=ConnectionPool.check_connection (validates connections on checkout)
    """
    return ConnectionPool(
        conninfo=database_url,
        min_size=0,
        max_size=5,
        open=False,
        check=ConnectionPool.check_connection,
        kwargs={
            "autocommit": False,
            "prepare_threshold": None,
            "connect_timeout": 10,
        },
    )
