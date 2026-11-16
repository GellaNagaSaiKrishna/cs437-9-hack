"""One database layer for both Postgres and SQLite.

Deployment uses Postgres (set DATABASE_URL). Tests use an in-memory SQLite
database, so the suite runs anywhere with no server - which matters, because
these tests are what other groups run.

The code above this layer always writes `?` placeholders and plain SQL; this
module translates for Postgres. Keeping the dialect knowledge in one file is
the point: nothing else needs to know which database it is talking to.
"""
import contextlib
import os
import queue
import sys
import re
import sqlite3
import threading
import time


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


class Busy(Exception):
    """The database did not become free within `LOCK_WAIT` seconds (T32).

    The server answers 503 and the page tries again, instead of the request
    queueing behind a stuck one for as long as that one takes."""


# Seconds a request waits for the database before it is told to try again
# (T32). Before this, every request queued behind the one holding the lock
# for however long it took: one stalled connection froze the whole app.
LOCK_WAIT = float(os.environ.get("DB_LOCK_WAIT", "20"))
# A write holding the lock longer than this is logged, so the next slow
# spell shows up in the App Service log stream with its duration.
SLOW_LOCK = float(os.environ.get("DB_SLOW_LOCK", "2"))
# Postgres only: the longest one statement may run, in milliseconds.
STATEMENT_TIMEOUT_MS = int(os.environ.get("DB_STATEMENT_TIMEOUT_MS", "15000"))


def pg_connect_args():
    """Keyword arguments for every Postgres connection (T32).

    Without them a connection whose TCP link was dropped silently - Azure's
    load balancers drop idle flows after about four minutes - makes the next
    statement wait for the kernel's retransmission timeout, many minutes,
    while holding the lock every other request needs. Keepalives find a dead
    link in under a minute and `connect_timeout` bounds a reconnect. They are
    client-side libpq settings, so a pooler in front of Postgres (PgBouncer)
    accepts them; the statement timeout is set with SET after connecting for
    the same reason."""
    return {"autocommit": True, "connect_timeout": 10, "keepalives": 1,
            "keepalives_idle": 30, "keepalives_interval": 10,
            "keepalives_count": 3}


class Transaction:
    """`with db.lock:` - one thread at a time, and all or nothing.

    Every write in the store already runs inside `with self.lock:`, so making
    that block a transaction makes every write atomic without touching the
    store. If the block raises, everything it wrote is rolled back on both
    engines. Re-entrant, so a locked method may call another; only the
    outermost block commits.

    Waiting for the lock is bounded by `LOCK_WAIT`: past it, `Busy` is raised
    (T32), so a stuck holder cannot make every other request wait for ever.
    """

    def __init__(self, db):
        self.db = db
        self._mutex = threading.RLock()
        self._depth = 0
        self._tx = None
        self.owner = None           # the thread inside the block, if any
        self.since = None           # time.monotonic() the outermost block began
        self._after = []            # run once the outermost block commits

    def acquire(self):
        """Take the mutex, waiting at most `LOCK_WAIT`; re-entrant."""
        if not self._mutex.acquire(timeout=LOCK_WAIT):
            raise Busy("the app is busy right now; please try again")

    @contextlib.contextmanager
    def held(self):
        """The mutex alone, for one statement on the shared connection."""
        self.acquire()
        try:
            yield
        finally:
            self._mutex.release()

    def held_for(self):
        """Seconds the current outermost block has held the lock, or None."""
        since = self.since
        return None if since is None else time.monotonic() - since

    def __enter__(self):
        self.acquire()
        try:
            self._depth += 1
            self.owner = threading.get_ident()
            if self._depth == 1:
                self.since = time.monotonic()
                if self.db.engine == "postgres":
                    self.db.reconnect_if_broken()
                    self._tx = self.db.conn.transaction()
                    self._tx.__enter__()
        except BaseException:
            self._depth -= 1
            if self._depth == 0:
                self.owner = self.since = None
            self._mutex.release()
            raise
        return self

    def __exit__(self, kind, value, tb):
        try:
            if self._depth == 1:
                if self.db.engine == "postgres":
                    tx, self._tx = self._tx, None
                    tx.__exit__(kind, value, tb)      # commits or rolls back
                elif kind is None:
                    self.db.conn.commit()
                else:
                    self.db.conn.rollback()
        finally:
            self._depth -= 1
            after = []
            if self._depth == 0:
                took = self.held_for() or 0
                if took > SLOW_LOCK:
                    print(f"slow write: held the database for {took:.1f}s",
                          file=sys.stderr, flush=True)
                self.owner = self.since = None
                after, self._after = self._after, []
            self._mutex.release()
        if kind is None:
            for fn in after:            # only for a write that committed
                fn()
        return False

    def after_commit(self, fn):
        """Run `fn` when the write in progress has committed, or now if there
        is none, so whoever it tells reads the new data, never the old."""
        if self._depth and self.owner == threading.get_ident():
            self._after.append(fn)
        else:
            fn()

    @property
    def active(self):
        return self._depth > 0


class Database:
    """A connection that speaks the same API whichever engine is behind it."""

    def __init__(self, url=None):
        self.url = url or os.environ.get("DATABASE_URL") or "sqlite://:memory:"
        if self.url.startswith("postgres"):
            self.engine = "postgres"
            self.conn = self._pg_connect()
            # Reads outside a write transaction go to a small pool of
            # extra connections, so a page load waiting on the database
            # does not hold up every other thread (docs/scale-review.md).
            # Writes stay one at a time on `conn`, inside `with db.lock`.
            # DB_POOL=1 keeps the old single shared connection.
            self.readers = max(0, int(os.environ.get("DB_POOL", "4")) - 1)
            self._idle = queue.LifoQueue()
            self._made = 0
            self._pool_lock = threading.Lock()
        else:
            self.engine = "sqlite"
            self.readers = 0        # one connection: an in-memory database
            path = self.url.replace("sqlite://", "") or ":memory:"
            # `timeout`: how long a statement waits for another process's
            # lock on the file (a deploy briefly runs two app processes)
            self.conn = sqlite3.connect(path, check_same_thread=False,
                                        timeout=10)
            self.conn.row_factory = sqlite3.Row
        self.lock = Transaction(self)

    # --- connections (T32) ---------------------------------------------
    def _pg_connect(self):
        import psycopg                          # only needed in deployment
        conn = psycopg.connect(self.url, **pg_connect_args())
        try:
            conn.execute(f"SET statement_timeout = {STATEMENT_TIMEOUT_MS}")
        except Exception as e:                  # a pooler may refuse SET
            print(f"warning: statement_timeout not set: {e}",
                  file=sys.stderr, flush=True)
        return conn

    def reconnect_if_broken(self):
        """Replace the shared Postgres connection once it is closed or
        broken. Before this, one dropped connection failed every write until
        the app was restarted."""
        if self.engine == "postgres" and (self.conn.closed or self.conn.broken):
            print("database connection lost; reconnecting", file=sys.stderr,
                  flush=True)
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = self._pg_connect()

    def describe(self):
        """What /health says about storage: the engine, and for SQLite
        whether the file survives a deploy. A zip deploy replaces
        /home/site/wwwroot, so a database file inside it - the default
        `rides.db` when DATABASE_URL is unset - loses every account,
        trip and score on each deploy."""
        if self.engine == "postgres":
            return {"engine": "postgres", "kept_across_deploys": True}
        path = self.url.replace("sqlite://", "") or ":memory:"
        if path == ":memory:":
            return {"engine": "sqlite", "kept_across_deploys": False}
        full = os.path.abspath(path).replace("\\", "/")
        return {"engine": "sqlite",
                "kept_across_deploys": "/site/wwwroot" not in full}

    # --- dialect differences, all of them ----------------------------
    @property
    def serial_pk(self):
        return ("INTEGER PRIMARY KEY AUTOINCREMENT" if self.engine == "sqlite"
                else "SERIAL PRIMARY KEY")

    def _sql(self, sql):
        return sql if self.engine == "sqlite" else sql.replace("?", "%s")

    # --- the API everything above uses -------------------------------
    def _pooled(self):
        """True when this statement may use a pooled connection: there is
        a pool, and this thread is not inside a write transaction (which
        must see its own writes, so it stays on `conn`)."""
        return self.readers and self.lock.owner != threading.get_ident()

    @contextlib.contextmanager
    def _reader(self):
        """A pooled connection for one statement; at most `readers` exist,
        so a burst of requests waits for one rather than opening more."""
        try:
            conn = self._idle.get_nowait()
        except queue.Empty:
            with self._pool_lock:
                make = self._made < self.readers
                if make:
                    self._made += 1
            if make:
                try:
                    conn = self._pg_connect()
                except Exception:
                    with self._pool_lock:
                        self._made -= 1
                    raise
            else:
                try:                            # bounded, like the lock (T32)
                    conn = self._idle.get(timeout=LOCK_WAIT)
                except queue.Empty:
                    raise Busy("the app is busy right now; please try again")
        try:
            yield conn
        finally:
            if conn.closed or conn.broken:      # replaced on the next ask
                with self._pool_lock:
                    self._made -= 1
            else:
                self._idle.put(conn)

    def execute(self, sql, params=()):
        if self._pooled():
            # an autocommit connection of its own; the result is read into
            # the cursor before the connection goes back to the pool
            with self._reader() as conn:
                cur = conn.cursor()
                cur.execute(self._sql(sql), tuple(params))
                return cur
        # threads share one connection, so reads take the lock too; it is
        # re-entrant, so this costs nothing inside a write transaction
        with self.lock.held():
            if not self.lock.active:
                self.reconnect_if_broken()
            cur = self.conn.cursor()
            cur.execute(self._sql(sql), tuple(params))
            return cur

    def query(self, sql, params=()):
        if self._pooled():
            cur = self.execute(sql, params)
            rows = cur.fetchall()
        else:
            with self.lock.held():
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

    def add_index(self, name, table, columns, unique=False, where=None):
        """Create an index unless it exists; True if it is in place.

        A unique index is the database's own guard on a rule, so a bug in
        the code above cannot quietly break it. If a live database already
        holds rows that break the rule, the index cannot be built: say so
        and carry on, rather than refuse to start the app over old data.
        """
        sql = (f"CREATE {'UNIQUE ' if unique else ''}INDEX IF NOT EXISTS "
               f"{name} ON {table} ({', '.join(columns)})"
               + (f" WHERE {where}" if where else ""))
        try:
            self.execute(sql)
            self.commit()
            return True
        except Exception as e:                      # existing rows break it
            if self.engine == "sqlite":
                self.conn.rollback()
            print(f"warning: index {name} not created: {e}", file=sys.stderr)
            return False

    def commit(self):
        # inside `with db.lock:` the block commits as a whole on exit; an
        # early commit here would make a half-finished write permanent
        if self.engine == "sqlite" and not self.lock.active:
            self.conn.commit()

    def close(self):
        self.conn.close()
        while self.readers:
            try:
                self._idle.get_nowait().close()
            except queue.Empty:
                break


def schema(db):
    """DDL, with only the id and float columns differing between engines.

    A request (one student's trip) offers one or more slots; once grouped it
    points at a cab. `cabs` rather than `groups`, which is an SQL keyword."""
    real = "REAL" if db.engine == "sqlite" else "DOUBLE PRECISION"
    return [
        f"""CREATE TABLE IF NOT EXISTS users (
            email TEXT PRIMARY KEY, name TEXT NOT NULL,
            phone TEXT NOT NULL, score {real} NOT NULL,
            gender TEXT,
            handle TEXT)""",
        f"""CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY, email TEXT NOT NULL,
            expires {real} NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS cabs (
            id {db.serial_pk},
            destination TEXT NOT NULL, direction TEXT NOT NULL,
            departure {real} NOT NULL, settled INTEGER NOT NULL DEFAULT 0)""",
        f"""CREATE TABLE IF NOT EXISTS messages (
            id {db.serial_pk},
            cab_id INTEGER NOT NULL, sender TEXT NOT NULL,
            body TEXT NOT NULL, created {real} NOT NULL)""",
        # every change to a score, with its reason, so the account can show
        # how the score was worked out (#54); free cancels are kept too
        # road distance campus <-> each stop, from the maps service (T19)
        f"""CREATE TABLE IF NOT EXISTS routes (
            place TEXT PRIMARY KEY, km {real} NOT NULL,
            source TEXT NOT NULL)""",
        # road distance between two stops on one route, for per-leg fares (T26)
        f"""CREATE TABLE IF NOT EXISTS route_legs (
            start TEXT NOT NULL, stop TEXT NOT NULL, km {real} NOT NULL,
            source TEXT NOT NULL, PRIMARY KEY (start, stop))""",
        # the one regroup at the freeze has run for this departure (T20)
        f"""CREATE TABLE IF NOT EXISTS regroups (
            destination TEXT NOT NULL, direction TEXT NOT NULL,
            departure {real} NOT NULL,
            PRIMARY KEY (destination, direction, departure))""",
        # who a student never wants to share a cab with (T25)
        f"""CREATE TABLE IF NOT EXISTS blocks (
            blocker TEXT NOT NULL, blocked TEXT NOT NULL,
            created {real} NOT NULL,
            PRIMARY KEY (blocker, blocked))""",
        # what to tell a student, and which kinds they want (T29)
        f"""CREATE TABLE IF NOT EXISTS notifications (
            id {db.serial_pk},
            email TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL,
            body TEXT NOT NULL, trip INTEGER, request INTEGER,
            created {real} NOT NULL, read INTEGER NOT NULL DEFAULT 0,
            dedupe TEXT)""",
        f"""CREATE TABLE IF NOT EXISTS notification_prefs (
            email TEXT NOT NULL, category TEXT NOT NULL,
            enabled INTEGER NOT NULL,
            PRIMARY KEY (email, category))""",
        # what students wrote under "Not on the list?" and the stop they
        # picked, with no email, so the common places can be added (T33)
        f"""CREATE TABLE IF NOT EXISTS other_places (
            id {db.serial_pk},
            note TEXT NOT NULL, stop TEXT NOT NULL,
            created {real} NOT NULL)""",
        # one-time jobs that have run on this database, e.g. a clean start
        f"""CREATE TABLE IF NOT EXISTS maintenance (
            name TEXT PRIMARY KEY, done {real} NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS score_log (
            id {db.serial_pk},
            email TEXT NOT NULL, reason TEXT NOT NULL,
            change {real} NOT NULL, destination TEXT,
            created {real} NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS reports (
            cab_id INTEGER NOT NULL, reporter TEXT NOT NULL,
            accused TEXT NOT NULL,
            PRIMARY KEY (cab_id, reporter, accused))""",
        # T35: who may see every user and ride, and change this list
        f"""CREATE TABLE IF NOT EXISTS admins (
            email TEXT PRIMARY KEY, added_by TEXT,
            created {real} NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS requests (
            id {db.serial_pk},
            email TEXT NOT NULL, destination TEXT NOT NULL,
            direction TEXT NOT NULL,
            place_note TEXT,
            handbags INTEGER NOT NULL, suitcases INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'waiting',
            cleared INTEGER NOT NULL DEFAULT 0,
            cab_id INTEGER, accepted INTEGER NOT NULL DEFAULT 0,
            rode INTEGER NOT NULL DEFAULT 0,
            party INTEGER NOT NULL DEFAULT 1,
            vehicle TEXT NOT NULL DEFAULT 'cab',
            created {real} NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS request_slots (
            request_id INTEGER NOT NULL, departure {real} NOT NULL,
            PRIMARY KEY (request_id, departure))""",
    ]
