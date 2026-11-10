"""One database layer for both Postgres and SQLite.

Deployment uses Postgres (set DATABASE_URL). Tests use an in-memory SQLite
database, so the suite runs anywhere with no server - which matters, because
these tests are what other groups run.

The code above this layer always writes `?` placeholders and plain SQL; this
module translates for Postgres. Keeping the dialect knowledge in one file is
the point: nothing else needs to know which database it is talking to.
"""
import os
import re
import sqlite3
import threading


class Rows:
    """Dict-style row access, so `row["email"]` works on both drivers."""

    def __init__(self, columns, values):
        self._d = dict(zip(columns, values))

    def __getitem__(self, key):
        return self._d[key]

    def get(self, key, default=None):
        return self._d.get(key, default)

    def keys(self):
        return self._d.keys()

    def __iter__(self):
        return iter(self._d.values())

    def __repr__(self):
        return f"Row({self._d})"


class Database:
    """A connection that speaks the same API whichever engine is behind it."""

    def __init__(self, url=None):
        self.url = url or os.environ.get("DATABASE_URL") or "sqlite://:memory:"
        self.lock = threading.Lock()
        if self.url.startswith("postgres"):
            self.engine = "postgres"
            import psycopg                      # only needed in deployment
            self.conn = psycopg.connect(self.url, autocommit=True)
        else:
            self.engine = "sqlite"
            path = self.url.replace("sqlite://", "") or ":memory:"
            self.conn = sqlite3.connect(path, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row

    # --- dialect differences, all of them ----------------------------
    @property
    def serial_pk(self):
        return ("INTEGER PRIMARY KEY AUTOINCREMENT" if self.engine == "sqlite"
                else "SERIAL PRIMARY KEY")

    def _sql(self, sql):
        return sql if self.engine == "sqlite" else sql.replace("?", "%s")

    # --- the API everything above uses -------------------------------
    def execute(self, sql, params=()):
        cur = self.conn.cursor()
        cur.execute(self._sql(sql), tuple(params))
        return cur

    def query(self, sql, params=()):
        cur = self.execute(sql, params)
        rows = cur.fetchall()
        if self.engine == "sqlite":
            return rows
        cols = [c.name for c in cur.description]
        return [Rows(cols, r) for r in rows]

    def one(self, sql, params=()):
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def insert_returning_id(self, sql, params=()):
        """INSERT and get the new row's id, which the two engines differ on."""
        if self.engine == "sqlite":
            return self.execute(sql, params).lastrowid
        cur = self.execute(sql.rstrip().rstrip(";") + " RETURNING id", params)
        return cur.fetchone()[0]

    def script(self, statements):
        for statement in statements:
            if statement.strip():
                self.execute(statement)
        self.commit()

    def add_column_if_missing(self, table, column, decl):
        """Add a column to a table that already exists.

        CREATE TABLE IF NOT EXISTS does nothing to a table the live database
        already has, so a column added to the schema later would be missing
        in production and every query naming it would fail on deploy.
        """
        if self.engine == "sqlite":
            have = {r["name"] for r in self.query(f"PRAGMA table_info({table})")}
        else:
            have = {r["column_name"] for r in self.query(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = ?", (table,))}
        if column not in have:
            self.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            self.commit()

    def commit(self):
        if self.engine == "sqlite":
            self.conn.commit()

    def close(self):
        self.conn.close()


def schema(db):
    """DDL, with only the id and float columns differing between engines.

    A request (one student's trip) offers one or more slots; once grouped it
    points at a cab. `cabs` rather than `groups`, which is an SQL keyword."""
    real = "REAL" if db.engine == "sqlite" else "DOUBLE PRECISION"
    return [
        f"""CREATE TABLE IF NOT EXISTS users (
            email TEXT PRIMARY KEY, name TEXT NOT NULL,
            phone TEXT NOT NULL, score {real} NOT NULL,
            handle TEXT)""",
        f"""CREATE TABLE IF NOT EXISTS cabs (
            id {db.serial_pk},
            destination TEXT NOT NULL, direction TEXT NOT NULL,
            departure {real} NOT NULL, settled INTEGER NOT NULL DEFAULT 0)""",
        f"""CREATE TABLE IF NOT EXISTS reports (
            cab_id INTEGER NOT NULL, reporter TEXT NOT NULL,
            accused TEXT NOT NULL,
            PRIMARY KEY (cab_id, reporter, accused))""",
        f"""CREATE TABLE IF NOT EXISTS requests (
            id {db.serial_pk},
            email TEXT NOT NULL, destination TEXT NOT NULL,
            direction TEXT NOT NULL,
            handbags INTEGER NOT NULL, suitcases INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'waiting',
            cab_id INTEGER, accepted INTEGER NOT NULL DEFAULT 0,
            rode INTEGER NOT NULL DEFAULT 0,
            created {real} NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS request_slots (
            request_id INTEGER NOT NULL, departure {real} NOT NULL,
            PRIMARY KEY (request_id, departure))""",
    ]
