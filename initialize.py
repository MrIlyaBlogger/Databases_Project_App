import os
from pathlib import Path

import psycopg
from psycopg import sql

SQL_DIR = Path(__file__).parent / "sql"


def initialize(connection: psycopg.Connection, password: str) -> None:
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(78103411)")
        connection.execute("SET LOCAL TIME ZONE 'Europe/Moscow'")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS applied_scripts (
                filename text PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
        """)
        role = connection.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = 'flower_app'"
        ).fetchone()
        if not role:
            connection.execute(
                sql.SQL("CREATE ROLE flower_app LOGIN PASSWORD {}").format(sql.Literal(password))
            )
        scripts = sorted(SQL_DIR.glob("[0-9][0-9]_*.sql"))
        for path in scripts:
            if connection.execute(
                "SELECT 1 FROM applied_scripts WHERE filename = %s", (path.name,)
            ).fetchone():
                continue
            print(f"Applying {path.name}")
            connection.execute(path.read_text(encoding="utf-8"))
            connection.execute("INSERT INTO applied_scripts(filename) VALUES (%s)", (path.name,))


if __name__ == "__main__":
    with psycopg.connect() as db:
        initialize(db, os.environ["APP_DB_PASSWORD"])
