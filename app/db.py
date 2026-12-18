import os
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.config import ROOT, read_fixture


@contextmanager
def connect():
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        yield conn


def init_db():
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(3071801)")
        conn.execute((ROOT / "app" / "schema.sql").read_text(encoding="utf-8"))


def one(sql, args=()):
    with connect() as conn:
        return conn.execute(sql, args).fetchone()


def all_rows(sql, args=()):
    with connect() as conn:
        return conn.execute(sql, args).fetchall()


def execute(sql, args=()):
    with connect() as conn:
        conn.execute(sql, args)


def seed_domain(ns="default"):
    state = read_fixture("service_state.json")
    with connect() as conn:
        for account in state["accounts"]:
            conn.execute("INSERT INTO domain.accounts VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                         (ns, account["tenant_id"], Jsonb(account)))
        for status in state["service_statuses"]:
            conn.execute("INSERT INTO domain.statuses VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                         (ns, status["region"], status["service_id"], Jsonb(status)))
        for ticket in state["tickets"]:
            conn.execute("INSERT INTO domain.tickets VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                         (ns, ticket["ticket_id"], ticket["tenant_id"], ticket["user_id"], Jsonb(ticket)))
    return {"namespace": ns, "seeded": True}
