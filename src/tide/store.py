"""SQLite storage and every permission check. Nothing here knows about MCP."""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass

NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
  name TEXT PRIMARY KEY, grp TEXT, description TEXT NOT NULL DEFAULT '',
  token_hash TEXT NOT NULL UNIQUE, created REAL NOT NULL, last_seen REAL
);
CREATE TABLE IF NOT EXISTS rules (
  sender TEXT NOT NULL, recipient TEXT NOT NULL, PRIMARY KEY (sender, recipient)
);
CREATE TABLE IF NOT EXISTS messages (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, thread TEXT NOT NULL,
  sender TEXT NOT NULL, recipient TEXT NOT NULL, body TEXT NOT NULL,
  sent REAL NOT NULL, acked REAL
);
CREATE INDEX IF NOT EXISTS inbox ON messages (recipient, acked, seq);
CREATE INDEX IF NOT EXISTS outbox ON messages (sender, sent);
"""


class TideError(Exception):
    """A refusal whose text is safe to show to the caller."""


@dataclass(frozen=True)
class Limits:
    body_bytes: int = 32_000
    sends_per_minute: int = 60
    unread_per_agent: int = 1000


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _name(value: str) -> str:
    if not NAME.fullmatch(value):
        raise TideError(f"Invalid name {value!r}: use lowercase letters, digits, dot, dash, underscore.")
    return value


def _selector(value: str) -> str:
    """A rule side: an agent name, 'group:<name>', or '*'."""
    if value != "*":
        _name(value.removeprefix("group:"))
    return value


class Store:
    def __init__(self, path: str, limits: Limits = Limits()):
        self.limits = limits
        self.db = sqlite3.connect(path, isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def _write(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # ---- administration (CLI only, never exposed as tools) ----

    def add_agent(self, name: str, group: str | None = None, description: str = "") -> str:
        _name(name)
        if group is not None:
            _name(group)
        token = "tide_" + secrets.token_urlsafe(32)
        try:
            self.db.execute(
                "INSERT INTO agents (name, grp, description, token_hash, created) VALUES (?,?,?,?,?)",
                (name, group, description, _hash(token), time.time()),
            )
        except sqlite3.IntegrityError:
            raise TideError(f"Agent {name!r} already exists.") from None
        return token

    def rotate(self, name: str) -> str:
        token = "tide_" + secrets.token_urlsafe(32)
        if not self.db.execute("UPDATE agents SET token_hash=? WHERE name=?", (_hash(token), name)).rowcount:
            raise TideError(f"No agent {name!r}.")
        return token

    def remove_agent(self, name: str) -> None:
        # Drop rules and mail too, so a later agent with this name inherits neither.
        with self._write():
            if not self.db.execute("DELETE FROM agents WHERE name=?", (name,)).rowcount:
                raise TideError(f"No agent {name!r}.")
            self.db.execute("DELETE FROM rules WHERE sender=? OR recipient=?", (name, name))
            self.db.execute("DELETE FROM messages WHERE sender=? OR recipient=?", (name, name))

    def allow(self, sender: str, recipient: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO rules VALUES (?,?)", (_selector(sender), _selector(recipient)))

    def deny(self, sender: str, recipient: str) -> bool:
        return bool(self.db.execute("DELETE FROM rules WHERE sender=? AND recipient=?", (sender, recipient)).rowcount)

    def agents(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM agents ORDER BY name").fetchall()

    def rules(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM rules ORDER BY sender, recipient").fetchall()

    def log(self, limit: int = 50) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM messages ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()[::-1]

    def purge(self, days: float) -> int:
        """Delete acknowledged messages older than `days`. Unread mail is kept."""
        return self.db.execute(
            "DELETE FROM messages WHERE acked IS NOT NULL AND acked < ?", (time.time() - days * 86400,)
        ).rowcount

    # ---- used on behalf of an authenticated agent ----

    def authenticate(self, token: str) -> str | None:
        row = self.db.execute("SELECT name FROM agents WHERE token_hash=?", (_hash(token),)).fetchone()
        if row is None:
            return None
        self.db.execute("UPDATE agents SET last_seen=? WHERE name=?", (time.time(), row["name"]))
        return row["name"]

    def _recipients(self, sender: str) -> list[sqlite3.Row]:
        """Agents that `sender` may message. No matching rule means no."""
        return self.db.execute(
            """SELECT r.name, r.grp, r.description, r.last_seen FROM agents r, agents s
               WHERE s.name = ? AND r.name != s.name AND EXISTS (
                 SELECT 1 FROM rules WHERE
                   (sender = '*' OR sender = s.name OR sender = 'group:' || s.grp) AND
                   (recipient = '*' OR recipient = r.name OR recipient = 'group:' || r.grp))
               ORDER BY r.name""",
            (sender,),
        ).fetchall()

    def contacts(self, name: str) -> list[dict]:
        now = time.time()
        return [
            {
                "name": r["name"],
                "group": r["grp"],
                "description": r["description"],
                "seconds_since_seen": None if r["last_seen"] is None else round(now - r["last_seen"]),
            }
            for r in self._recipients(name)
        ]

    def post(self, sender: str, to: str, body: str, reply_to: str | None = None) -> list[dict]:
        if not body.strip():
            raise TideError("The message is empty.")
        if len(body.encode()) > self.limits.body_bytes:
            raise TideError(f"The message is over {self.limits.body_bytes} bytes. Send a link or a summary.")
        with self._write():
            allowed = self._recipients(sender)
            if to.startswith("group:"):
                targets = [r["name"] for r in allowed if r["grp"] == to[6:]]
            else:
                targets = [r["name"] for r in allowed if r["name"] == to]
            if not targets:
                # Same text for unknown and forbidden, so names cannot be probed.
                raise TideError(f"You cannot message {to!r}. Call list_agents to see who you can reach.")

            now = time.time()
            recent = self.db.execute(
                "SELECT COUNT(*) FROM messages WHERE sender=? AND sent>?", (sender, now - 60)
            ).fetchone()[0]
            if recent + len(targets) > self.limits.sends_per_minute:
                raise TideError("Rate limit reached. Stop sending and wait a minute.")

            thread = None
            if reply_to is not None:
                row = self.db.execute(
                    "SELECT thread FROM messages WHERE id=? AND (sender=? OR recipient=?)", (reply_to, sender, sender)
                ).fetchone()
                if row is None:
                    raise TideError(f"No message {reply_to!r} in your mail.")
                thread = row["thread"]
            thread = thread or uuid.uuid4().hex

            sent = []
            for target in targets:
                unread = self.db.execute(
                    "SELECT COUNT(*) FROM messages WHERE recipient=? AND acked IS NULL", (target,)
                ).fetchone()[0]
                if unread >= self.limits.unread_per_agent:
                    raise TideError(f"The inbox of {target!r} is full. Nothing was sent.")
                mid = uuid.uuid4().hex
                self.db.execute(
                    "INSERT INTO messages (id, thread, sender, recipient, body, sent) VALUES (?,?,?,?,?,?)",
                    (mid, thread, sender, target, body, now),
                )
                sent.append({"id": mid, "to": target, "thread": thread})
            return sent

    def inbox(self, name: str, limit: int = 20) -> list[dict]:
        rows = self.db.execute(
            """SELECT id, thread, sender, body, sent FROM messages
               WHERE recipient=? AND acked IS NULL ORDER BY seq LIMIT ?""",
            (name, max(1, min(limit, 100))),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "thread": r["thread"],
                "from": r["sender"],
                "sent": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["sent"])),
                "body": r["body"],
            }
            for r in rows
        ]

    def ack(self, name: str, ids: list[str]) -> int:
        with self._write():
            return sum(
                self.db.execute(
                    "UPDATE messages SET acked=? WHERE id=? AND recipient=? AND acked IS NULL", (time.time(), i, name)
                ).rowcount
                for i in ids
            )
