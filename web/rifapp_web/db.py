"""SQLite storage for users, raffles and tickets."""

from __future__ import annotations

import secrets
import sqlite3
from contextlib import contextmanager
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,            -- Keycloak subject (sub)
    email TEXT,
    phone_number TEXT,
    name TEXT,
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
    winning_ticket INTEGER,
    drawn_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS tickets (
    raffle_id INTEGER NOT NULL REFERENCES raffles(id),
    number INTEGER NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (raffle_id, number)
);
"""

# Columns added after the first version of the schema, for databases created before them.
ADDED_COLUMNS = {
    "raffles": {
        "ticket_price_cents": "INTEGER NOT NULL DEFAULT 0",
        "image": "TEXT",
    },
}

MAX_TICKETS = 100


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            for table, columns in ADDED_COLUMNS.items():
                existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
                for name, decl in columns.items():
                    if name not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def upsert_user(self, user_id: str, name: str | None, email: str | None = None,
                    phone_number: str | None = None) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO users (id, name, email, phone_number) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET name = excluded.name, email = excluded.email, "
                "phone_number = excluded.phone_number",
                (user_id, name, email, phone_number),
            )

    def create_raffle(self, owner_id: str, title: str, description: str, prize: str,
                      ticket_price_cents: int, total_tickets: int, image: str | None = None) -> str:
        slug = secrets.token_urlsafe(6)
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO raffles (slug, owner_id, title, description, prize, ticket_price_cents, "
                "total_tickets, image) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (slug, owner_id, title, description, prize, ticket_price_cents, total_tickets, image),
            )
        return slug

    def get_raffle(self, slug: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT r.*, (SELECT COUNT(*) FROM tickets t WHERE t.raffle_id = r.id) AS sold "
                "FROM raffles r WHERE slug = ?",
                (slug,),
            ).fetchone()

    def raffles_owned_by(self, user_id: str) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute(
                "SELECT r.*, (SELECT COUNT(*) FROM tickets t WHERE t.raffle_id = r.id) AS sold "
                "FROM raffles r WHERE owner_id = ? ORDER BY r.id DESC",
                (user_id,),
            ).fetchall()

    def tickets_of(self, raffle_id: int, user_id: str) -> list[int]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT number FROM tickets WHERE raffle_id = ? AND user_id = ? ORDER BY number",
                (raffle_id, user_id),
            ).fetchall()
        return [r["number"] for r in rows]

    def taken_numbers(self, raffle_id: int) -> set[int]:
        with self.connect() as conn:
            rows = conn.execute("SELECT number FROM tickets WHERE raffle_id = ?", (raffle_id,)).fetchall()
        return {r["number"] for r in rows}

    def ticket_owners(self, raffle_id: int) -> dict[int, str]:
        """Sold numbers, each with the id of the user who has it."""
        with self.connect() as conn:
            rows = conn.execute("SELECT number, user_id FROM tickets WHERE raffle_id = ?", (raffle_id,)).fetchall()
        return {r["number"]: r["user_id"] for r in rows}

    def buy_tickets(self, raffle_id: int, numbers: list[int], user_id: str) -> list[int]:
        """Takes all the numbers or none of them. Returns the numbers someone else already has."""
        conn = sqlite3.connect(self.path, isolation_level=None)
        try:
            # BEGIN IMMEDIATE takes the write lock first, so two buyers can't interleave.
            conn.execute("BEGIN IMMEDIATE")
            placeholders = ",".join("?" * len(numbers))
            taken = sorted(r[0] for r in conn.execute(
                f"SELECT number FROM tickets WHERE raffle_id = ? AND number IN ({placeholders})",
                (raffle_id, *numbers)))
            if taken:
                conn.execute("ROLLBACK")
                return taken
            conn.executemany("INSERT INTO tickets (raffle_id, number, user_id) VALUES (?, ?, ?)",
                             [(raffle_id, n, user_id) for n in numbers])
            conn.execute("COMMIT")
            return []
        finally:
            conn.close()

    def draw(self, raffle_id: int) -> int | None:
        """Picks a winner among sold tickets. Returns the winning number, or None if none sold."""
        with self.connect() as conn:
            numbers = [r["number"] for r in conn.execute(
                "SELECT number FROM tickets WHERE raffle_id = ?", (raffle_id,)).fetchall()]
            if not numbers:
                return None
            winner = secrets.choice(numbers)
            conn.execute(
                "UPDATE raffles SET winning_ticket = ?, drawn_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND winning_ticket IS NULL",
                (winner, raffle_id),
            )
            row = conn.execute("SELECT winning_ticket FROM raffles WHERE id = ?", (raffle_id,)).fetchone()
            return row["winning_ticket"]

    def winner_of(self, raffle_id: int, number: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT u.* FROM tickets t JOIN users u ON u.id = t.user_id WHERE t.raffle_id = ? AND t.number = ?",
                (raffle_id, number),
            ).fetchone()
