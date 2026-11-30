"""SQLite storage for users, raffles, orders and tickets.

Picking numbers creates a pending order that holds them for a while. The order becomes paid when
Mercado Pago confirms the payment or the organizer confirms a SPEI transfer. Unpaid orders expire
and their numbers go back on sale.
"""

from __future__ import annotations

import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,            -- Keycloak subject (sub)
    email TEXT,
    phone_number TEXT,
    name TEXT,
    -- NULL: never asked · requested · approved · removed. Admins are organizers regardless.
    organizer_status TEXT,
    organizer_requested_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS raffles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    owner_id TEXT NOT NULL REFERENCES users(id),
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    prize TEXT NOT NULL DEFAULT '',
    ticket_price_cents INTEGER NOT NULL DEFAULT 0,  -- MXN centavos
    image TEXT,                     -- file name in the media folder
    total_tickets INTEGER NOT NULL,
    -- Where buyers send SPEI transfers, and where they send the receipt.
    spei_clabe TEXT NOT NULL DEFAULT '',
    spei_bank TEXT NOT NULL DEFAULT '',
    spei_holder TEXT NOT NULL DEFAULT '',
    organizer_whatsapp TEXT NOT NULL DEFAULT '',  -- digits with country code, e.g. 5215512345678
    draw_at TEXT,                   -- UTC ISO 8601: when the organizer says the draw will happen
    winning_ticket INTEGER,
    drawn_at TEXT,                  -- UTC ISO 8601
    draw_entries INTEGER,           -- how many paid tickets took part in the draw
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,      -- shown to buyers; also the SPEI "concepto"
    raffle_id INTEGER NOT NULL REFERENCES raffles(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    numbers TEXT NOT NULL,          -- "3,7,12", kept after the order expires
    amount_cents INTEGER NOT NULL,
    -- pending: numbers held, waiting for payment
    -- paid: numbers sold
    -- expired / cancelled: numbers released
    -- paid_late: Mercado Pago charged after the numbers were released and resold; needs a refund
    status TEXT NOT NULL DEFAULT 'pending',
    method TEXT,                    -- mercadopago | spei
    mp_payment_id TEXT,
    mp_status TEXT,                 -- last status Mercado Pago reported (pending for an unpaid OXXO slip)
    expires_at TEXT NOT NULL,       -- UTC ISO 8601
    paid_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS logins (
    user_id TEXT NOT NULL REFERENCES users(id),
    at TEXT NOT NULL                -- UTC ISO 8601
);
CREATE INDEX IF NOT EXISTS logins_at ON logins(at);
-- Daily counts copied from Keycloak's event log, which only keeps 7 days (failed logins, say).
CREATE TABLE IF NOT EXISTS auth_event_counts (
    day TEXT NOT NULL,              -- YYYY-MM-DD, Mexico City
    type TEXT NOT NULL,             -- Keycloak event type, e.g. LOGIN_ERROR
    count INTEGER NOT NULL,
    PRIMARY KEY (day, type)
);
CREATE TABLE IF NOT EXISTS tickets (
    raffle_id INTEGER NOT NULL REFERENCES raffles(id),
    number INTEGER NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(id),
    order_id INTEGER REFERENCES orders(id),  -- NULL only for tickets from before orders existed
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (raffle_id, number)
);
"""

# Columns added after the first version of the schema, for databases created before them.
ADDED_COLUMNS = {
    "users": {
        "organizer_status": "TEXT",
        "organizer_requested_at": "TEXT",
    },
    "raffles": {
        "ticket_price_cents": "INTEGER NOT NULL DEFAULT 0",
        "image": "TEXT",
        "spei_clabe": "TEXT NOT NULL DEFAULT ''",
        "spei_bank": "TEXT NOT NULL DEFAULT ''",
        "spei_holder": "TEXT NOT NULL DEFAULT ''",
        "organizer_whatsapp": "TEXT NOT NULL DEFAULT ''",
        "draw_entries": "INTEGER",
        "draw_at": "TEXT",
    },
    "tickets": {
        "order_id": "INTEGER REFERENCES orders(id)",
    },
}

MAX_TICKETS = 100
# Easy to read out loud or type as a SPEI concept: no 0/O or 1/I/L.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"

# A ticket counts as paid when its order is paid (or it predates orders).
PAID_TICKET = "(t.order_id IS NULL OR o.status = 'paid')"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def numbers_of(order) -> list[int]:
    return [int(x) for x in order["numbers"].split(",") if x]


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        conn = sqlite3.connect(path)
        try:
            # WAL lets the page keep reading while someone is buying.
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            for table, columns in ADDED_COLUMNS.items():
                existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                for name, decl in columns.items():
                    if name not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
            # People who created raffles before organizers needed approval keep creating them.
            conn.execute("UPDATE users SET organizer_status = 'approved' WHERE organizer_status IS NULL "
                         "AND id IN (SELECT owner_id FROM raffles)")
            conn.commit()
        finally:
            conn.close()

    @contextmanager
    def connect(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        """A transaction. immediate=True takes the write lock up front, so concurrent buyers can't interleave."""
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    # Users and raffles

    def upsert_user(self, user_id: str, name: str | None, email: str | None = None,
                    phone_number: str | None = None) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO users (id, name, email, phone_number) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET name = excluded.name, email = excluded.email, "
                "phone_number = excluded.phone_number",
                (user_id, name, email, phone_number),
            )

    def record_login(self, user_id: str) -> None:
        with self.connect() as conn:
            conn.execute("INSERT INTO logins (user_id, at) VALUES (?, ?)", (user_id, iso(utcnow())))

    def save_auth_event_counts(self, counts: dict[tuple[str, str], int]) -> None:
        """(day, type) -> count. Replaces those days, so re-reading the same events doesn't double them."""
        with self.connect() as conn:
            conn.executemany(
                "INSERT INTO auth_event_counts (day, type, count) VALUES (?, ?, ?) "
                "ON CONFLICT(day, type) DO UPDATE SET count = excluded.count",
                [(day, kind, n) for (day, kind), n in counts.items()])

    def site_stats(self, since: datetime, tz_offset_hours: int = -6) -> dict:
        """Totals and per-day counts since a moment, for the site admin page.

        Days are local (Mexico City has no daylight saving time since 2022, so a fixed -6 h offset).
        """
        self.expire_orders()
        since_iso = iso(since)
        shift = f"{tz_offset_hours:+d} hours"
        day_of = lambda col: f"date({col}, '{shift}')"
        # SQLite CURRENT_TIMESTAMP ("YYYY-MM-DD HH:MM:SS") and ISO strings both compare and parse fine.
        queries = {
            "signups": f"SELECT {day_of('created_at')} AS day, COUNT(*) FROM users "
                       f"WHERE datetime(created_at) >= datetime(?) GROUP BY day",
            "logins": f"SELECT {day_of('at')} AS day, COUNT(*) FROM logins WHERE datetime(at) >= datetime(?) GROUP BY day",
            "active_users": f"SELECT {day_of('at')} AS day, COUNT(DISTINCT user_id) FROM logins "
                            f"WHERE datetime(at) >= datetime(?) GROUP BY day",
            "raffles": f"SELECT {day_of('created_at')} AS day, COUNT(*) FROM raffles "
                       f"WHERE datetime(created_at) >= datetime(?) GROUP BY day",
            "tickets_reserved": f"SELECT {day_of('created_at')} AS day, "
                                f"SUM(LENGTH(numbers) - LENGTH(REPLACE(numbers, ',', '')) + 1) FROM orders "
                                f"WHERE datetime(created_at) >= datetime(?) GROUP BY day",
            "tickets_paid": f"SELECT {day_of('paid_at')} AS day, "
                            f"SUM(LENGTH(numbers) - LENGTH(REPLACE(numbers, ',', '')) + 1) FROM orders "
                            f"WHERE status = 'paid' AND datetime(paid_at) >= datetime(?) GROUP BY day",
            "revenue_mercadopago": f"SELECT {day_of('paid_at')} AS day, SUM(amount_cents) FROM orders "
                                   f"WHERE status = 'paid' AND method = 'mercadopago' "
                                   f"AND datetime(paid_at) >= datetime(?) GROUP BY day",
            "revenue_spei": f"SELECT {day_of('paid_at')} AS day, SUM(amount_cents) FROM orders "
                            f"WHERE status = 'paid' AND COALESCE(method, 'spei') <> 'mercadopago' "
                            f"AND datetime(paid_at) >= datetime(?) GROUP BY day",
            "failed_logins": "SELECT day, count FROM auth_event_counts WHERE type = 'LOGIN_ERROR' AND day >= ?",
        }
        since_day = (since + timedelta(hours=tz_offset_hours)).date().isoformat()
        by_day: dict[str, dict[str, int]] = {}
        with self.connect() as conn:
            for name, sql in queries.items():
                arg = since_day if name == "failed_logins" else since_iso
                for day, n in conn.execute(sql, (arg,)).fetchall():
                    if day:
                        by_day.setdefault(day, {})[name] = n or 0
            totals = {
                "users": conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                "raffles": conn.execute("SELECT COUNT(*) FROM raffles").fetchone()[0],
                "organizers_waiting": conn.execute(
                    "SELECT COUNT(*) FROM users WHERE organizer_status = 'requested'").fetchone()[0],
            }
        return {"by_day": by_day, "totals": totals}

    def get_user(self, user_id: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()

    def request_organizer(self, user_id: str) -> None:
        """Asks to become an organizer. Does nothing for someone approved or removed."""
        with self.connect() as conn:
            conn.execute("UPDATE users SET organizer_status = 'requested', organizer_requested_at = ? "
                         "WHERE id = ? AND organizer_status IS NULL", (iso(utcnow()), user_id))

    def set_organizer_status(self, user_id: str, status: str) -> None:
        assert status in ("approved", "removed")
        with self.connect() as conn:
            conn.execute("UPDATE users SET organizer_status = ? WHERE id = ?", (status, user_id))

    def organizers(self) -> list[sqlite3.Row]:
        """Everyone who asked to organize or was approved, pending requests first."""
        with self.connect() as conn:
            return conn.execute(
                "SELECT u.*, (SELECT COUNT(*) FROM raffles r WHERE r.owner_id = u.id) AS raffles FROM users u "
                "WHERE organizer_status IS NOT NULL ORDER BY CASE organizer_status WHEN 'requested' THEN 0 "
                "WHEN 'approved' THEN 1 ELSE 2 END, organizer_requested_at DESC, name").fetchall()

    def create_raffle(self, owner_id: str, title: str, description: str, prize: str,
                      ticket_price_cents: int, total_tickets: int, image: str | None = None,
                      spei_clabe: str = "", spei_bank: str = "", spei_holder: str = "",
                      organizer_whatsapp: str = "", draw_at: str | None = None) -> str:
        slug = secrets.token_urlsafe(6)
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO raffles (slug, owner_id, title, description, prize, ticket_price_cents, "
                "total_tickets, image, spei_clabe, spei_bank, spei_holder, organizer_whatsapp, draw_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (slug, owner_id, title, description, prize, ticket_price_cents, total_tickets, image,
                 spei_clabe, spei_bank, spei_holder, organizer_whatsapp, draw_at),
            )
        return slug

    def update_draw_at(self, raffle_id: int, draw_at: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE raffles SET draw_at = ? WHERE id = ?", (draw_at, raffle_id))

    def update_payment_info(self, raffle_id: int, spei_clabe: str, spei_bank: str, spei_holder: str,
                            organizer_whatsapp: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE raffles SET spei_clabe = ?, spei_bank = ?, spei_holder = ?, organizer_whatsapp = ? "
                "WHERE id = ?",
                (spei_clabe, spei_bank, spei_holder, organizer_whatsapp, raffle_id),
            )

    RAFFLE_COLUMNS = (
        "r.*, (SELECT COUNT(*) FROM tickets t WHERE t.raffle_id = r.id) AS sold, "
        "(SELECT COUNT(*) FROM tickets t LEFT JOIN orders o ON o.id = t.order_id "
        f" WHERE t.raffle_id = r.id AND {PAID_TICKET}) AS paid"
    )

    def get_raffle(self, slug: str) -> sqlite3.Row | None:
        """sold counts every taken number (held or paid); paid only the paid ones."""
        self.expire_orders()
        with self.connect() as conn:
            return conn.execute(f"SELECT {self.RAFFLE_COLUMNS} FROM raffles r WHERE slug = ?", (slug,)).fetchone()

    def get_raffle_by_id(self, raffle_id: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(f"SELECT {self.RAFFLE_COLUMNS} FROM raffles r WHERE id = ?", (raffle_id,)).fetchone()

    def raffles_owned_by(self, user_id: str) -> list[sqlite3.Row]:
        self.expire_orders()
        with self.connect() as conn:
            return conn.execute(
                f"SELECT {self.RAFFLE_COLUMNS} FROM raffles r WHERE owner_id = ? ORDER BY r.id DESC",
                (user_id,),
            ).fetchall()

    # Tickets

    def taken_numbers(self, raffle_id: int) -> set[int]:
        with self.connect() as conn:
            rows = conn.execute("SELECT number FROM tickets WHERE raffle_id = ?", (raffle_id,)).fetchall()
        return {r["number"] for r in rows}

    def ticket_states(self, raffle_id: int) -> dict[int, tuple[str, bool]]:
        """Taken numbers: number -> (owner user id, paid)."""
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT t.number, t.user_id, {PAID_TICKET} AS paid FROM tickets t "
                "LEFT JOIN orders o ON o.id = t.order_id WHERE t.raffle_id = ?",
                (raffle_id,),
            ).fetchall()
        return {r["number"]: (r["user_id"], bool(r["paid"])) for r in rows}

    # Orders

    def reserve(self, raffle_id: int, numbers: list[int], user_id: str, amount_cents: int,
                hold: timedelta) -> tuple[str | None, list[int]]:
        """Holds all the numbers or none of them.

        Returns (order code, []) on success, or (None, numbers someone else already has).
        """
        self.expire_orders()
        with self.connect(immediate=True) as conn:
            placeholders = ",".join("?" * len(numbers))
            taken = sorted(r[0] for r in conn.execute(
                f"SELECT number FROM tickets WHERE raffle_id = ? AND number IN ({placeholders})",
                (raffle_id, *numbers)))
            if taken:
                return None, taken
            code = self._new_code(conn)
            cur = conn.execute(
                "INSERT INTO orders (code, raffle_id, user_id, numbers, amount_cents, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (code, raffle_id, user_id, ",".join(map(str, numbers)), amount_cents, iso(utcnow() + hold)),
            )
            conn.executemany(
                "INSERT INTO tickets (raffle_id, number, user_id, order_id) VALUES (?, ?, ?, ?)",
                [(raffle_id, n, user_id, cur.lastrowid) for n in numbers])
            return code, []

    @staticmethod
    def _new_code(conn) -> str:
        while True:
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
            if not conn.execute("SELECT 1 FROM orders WHERE code = ?", (code,)).fetchone():
                return code

    def get_order(self, code: str) -> sqlite3.Row | None:
        self.expire_orders()
        with self.connect() as conn:
            return conn.execute(
                "SELECT o.*, u.name AS buyer_name, u.email AS buyer_email, u.phone_number AS buyer_phone "
                "FROM orders o JOIN users u ON u.id = o.user_id WHERE o.code = ?",
                (code.upper(),),
            ).fetchone()

    def orders_of_raffle(self, raffle_id: int) -> list[sqlite3.Row]:
        self.expire_orders()
        with self.connect() as conn:
            return conn.execute(
                "SELECT o.*, u.name AS buyer_name, u.email AS buyer_email, u.phone_number AS buyer_phone "
                "FROM orders o JOIN users u ON u.id = o.user_id WHERE o.raffle_id = ? "
                "ORDER BY CASE o.status WHEN 'paid_late' THEN 0 WHEN 'pending' THEN 1 WHEN 'paid' THEN 2 ELSE 3 END, "
                "o.id DESC",
                (raffle_id,),
            ).fetchall()

    def orders_of_user(self, raffle_id: int, user_id: str) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM orders WHERE raffle_id = ? AND user_id = ? AND status IN ('pending', 'paid') "
                "ORDER BY id",
                (raffle_id, user_id),
            ).fetchall()

    def tickets_of_user(self, user_id: str) -> list[sqlite3.Row]:
        """A buyer's held and paid orders across all raffles, newest first, with their raffle."""
        self.expire_orders()
        with self.connect() as conn:
            return conn.execute(
                "SELECT o.*, r.slug, r.title, r.winning_ticket, r.draw_at FROM orders o "
                "JOIN raffles r ON r.id = o.raffle_id WHERE o.user_id = ? AND o.status IN ('pending', 'paid') "
                "ORDER BY o.id DESC", (user_id,)).fetchall()

    def set_mp_status(self, order_id: int, payment_id: str, mp_status: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE orders SET mp_payment_id = ?, mp_status = ? WHERE id = ?",
                         (payment_id, mp_status, order_id))

    def mark_paid(self, order_id: int, method: str, mp_payment_id: str | None = None) -> str:
        """Returns the order's status afterwards: paid, or paid_late when its numbers were resold."""
        with self.connect(immediate=True) as conn:
            order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            if order["status"] in ("paid", "paid_late"):
                return order["status"]
            status = "paid"
            if order["status"] in ("expired", "cancelled"):
                # Paid after the hold ran out (an OXXO slip paid late, say). Take the numbers back if
                # nobody else has them, otherwise the organizer has to refund.
                numbers = numbers_of(order)
                placeholders = ",".join("?" * len(numbers))
                if conn.execute(f"SELECT 1 FROM tickets WHERE raffle_id = ? AND number IN ({placeholders})",
                                (order["raffle_id"], *numbers)).fetchone():
                    status = "paid_late"
                else:
                    conn.executemany(
                        "INSERT INTO tickets (raffle_id, number, user_id, order_id) VALUES (?, ?, ?, ?)",
                        [(order["raffle_id"], n, order["user_id"], order_id) for n in numbers])
            conn.execute(
                "UPDATE orders SET status = ?, method = ?, mp_payment_id = COALESCE(?, mp_payment_id), "
                "mp_status = CASE WHEN ? IS NULL THEN mp_status ELSE 'approved' END, paid_at = ? WHERE id = ?",
                (status, method, mp_payment_id, mp_payment_id, iso(utcnow()), order_id),
            )
            return status

    def cancel_order(self, order_id: int) -> bool:
        """Releases a pending order's numbers. False if it wasn't pending."""
        with self.connect(immediate=True) as conn:
            cur = conn.execute("UPDATE orders SET status = 'cancelled' WHERE id = ? AND status = 'pending'",
                               (order_id,))
            if cur.rowcount:
                conn.execute("DELETE FROM tickets WHERE order_id = ?", (order_id,))
            return bool(cur.rowcount)

    def expire_orders(self, now: datetime | None = None) -> None:
        """Releases the numbers of pending orders whose hold ran out."""
        now_iso = iso(now or utcnow())
        with self.connect() as conn:
            expired = [r["id"] for r in conn.execute(
                "SELECT id FROM orders WHERE status = 'pending' AND expires_at <= ?", (now_iso,))]
            if not expired:
                return
            placeholders = ",".join("?" * len(expired))
            conn.execute(f"DELETE FROM tickets WHERE order_id IN ({placeholders})", expired)
            conn.execute(f"UPDATE orders SET status = 'expired' WHERE id IN ({placeholders})", expired)

    # Drawing

    def draw(self, raffle_id: int) -> int | None:
        """Picks a winner among paid tickets. Returns the winning number, or None if none are paid."""
        with self.connect(immediate=True) as conn:
            numbers = [r["number"] for r in conn.execute(
                f"SELECT t.number FROM tickets t LEFT JOIN orders o ON o.id = t.order_id "
                f"WHERE t.raffle_id = ? AND {PAID_TICKET}", (raffle_id,)).fetchall()]
            if not numbers:
                return None
            winner = secrets.choice(numbers)
            conn.execute(
                "UPDATE raffles SET winning_ticket = ?, drawn_at = ?, draw_entries = ? "
                "WHERE id = ? AND winning_ticket IS NULL",
                (winner, iso(utcnow()), len(numbers), raffle_id),
            )
            row = conn.execute("SELECT winning_ticket FROM raffles WHERE id = ?", (raffle_id,)).fetchone()
            return row["winning_ticket"]

    def winner_of(self, raffle_id: int, number: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT u.* FROM tickets t JOIN users u ON u.id = t.user_id WHERE t.raffle_id = ? AND t.number = ?",
                (raffle_id, number),
            ).fetchone()
