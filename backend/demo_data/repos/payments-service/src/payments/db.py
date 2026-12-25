from __future__ import annotations

import time

import psycopg

MIGRATIONS = [
    "CREATE TABLE IF NOT EXISTS payments (id text primary key, amount numeric, currency text, status text)",
    "CREATE TABLE IF NOT EXISTS refunds (id text primary key, payment_id text references payments(id), amount numeric)",
    "CREATE INDEX IF NOT EXISTS refunds_payment_idx ON refunds(payment_id)",
]


def retry(fn, attempts: int = 5, delay: float = 0.5):
    for i in range(attempts):
        try:
            return fn()
        except psycopg.OperationalError:
            if i == attempts - 1:
                raise
            time.sleep(delay * (2 ** i))


def get_connection(dsn: str):
    return retry(lambda: psycopg.connect(dsn))


def run_migrations(conn) -> None:
    with conn.cursor() as cur:
        for stmt in MIGRATIONS:
            cur.execute(stmt)
    conn.commit()
