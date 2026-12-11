"""Transaction-backed copies of the restartable paper journal's dated files."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
from math import isfinite
import os
import re
import sqlite3
from uuid import uuid4


_TABLES = (
    "CREATE TABLE IF NOT EXISTS daily_journals (name TEXT PRIMARY KEY, contents BLOB NOT NULL, fingerprint TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS store_identity (slot INTEGER PRIMARY KEY CHECK (slot = 1), identity TEXT NOT NULL)",
)
_UPSERT = """INSERT INTO daily_journals (name, contents, fingerprint) VALUES (?, ?, ?)
    ON CONFLICT(name) DO UPDATE SET contents=excluded.contents, fingerprint=excluded.fingerprint"""


def _extends(new, old):
    return all(name in new and new[name].startswith(contents) for name, contents in old.items())


def _finite_json_number(value):
    number = float(value)
    if not isfinite(number):
        raise ValueError("Invalid saved PAPER_ONLY journal: non-finite number.")
    return number


class DurableJournal:
    def __init__(self, folder):
        self.path = folder / ".forex-durable.sqlite3"
        self.backup = folder / ".forex-durable-backup.sqlite3"
        self.marker = folder / ".forex-store-initialized"

    @contextmanager
    def _database(self, path):
        with closing(sqlite3.connect(path)) as database:
            if database.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise ValueError("The durable PAPER_ONLY journal did not enter rollback mode.")
            database.execute("PRAGMA synchronous=EXTRA")
            if database.execute("PRAGMA synchronous").fetchone() != (3,):
                raise ValueError("The durable PAPER_ONLY journal could not enable full save checks.")
            yield database

    @staticmethod
    def _validate(name, contents, fingerprint):
        if (not isinstance(name, str) or not re.fullmatch(r"forex_paper_journal_[0-9]{8}\.jsonl", name)
                or not isinstance(contents, bytes) or sha256(contents).hexdigest() != fingerprint):
            raise ValueError("Invalid durable PAPER_ONLY journal copy.")

    def snapshots(self):
        _, snapshots = self._read_store(self.path)
        return list(snapshots.items())

    def _read_store(self, path):
        location = path.resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(location, uri=True)) as database:
            if database.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("Invalid durable PAPER_ONLY journal copy.")
            tables = {name for (name,) in database.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "daily_journals" not in tables:
                raise ValueError("Invalid durable PAPER_ONLY journal copy.")
            rows = database.execute("SELECT name, contents, fingerprint FROM daily_journals ORDER BY name").fetchall()
            identity = None
            if "store_identity" in tables:
                stores = database.execute("SELECT slot, identity FROM store_identity").fetchall()
                if len(stores) != 1 or stores[0][0] != 1 or not self._valid_identity(stores[0][1]):
                    raise ValueError("Invalid durable PAPER_ONLY journal identity.")
                identity = stores[0][1]
        for row in rows:
            self._validate(*row)
        return identity, {name: contents for name, contents, _ in rows}

    @staticmethod
    def _valid_identity(value):
        return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None

    def prepare(self):
        """Verify both stores under the session lock, then repair from one complete history."""
        identity = None
        enrolled = self.marker.exists()
        if enrolled:
            identity = self.marker.read_text(encoding="ascii").strip()
            if not self._valid_identity(identity):
                raise ValueError("Invalid PAPER_ONLY database enrollment record.")

        healthy = {}
        damaged = set()
        for path in (self.path, self.backup):
            if not path.exists():
                continue
            try:
                found_identity, rows = self._read_store(path)
            except ValueError:
                damaged.add(path)
                continue
            except sqlite3.DatabaseError as exc:
                if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) not in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}:
                    raise
                damaged.add(path)
                continue
            if found_identity is not None:
                if identity is not None and found_identity != identity:
                    raise ValueError("PAPER_ONLY database copies belong to different journals.")
                identity = found_identity
            elif enrolled:
                damaged.add(path)
                continue
            # A verified checksum does not make the saved JSON valid. Refuse
            # malformed history before choosing a copy or repairing files.
            for contents in rows.values():
                for line in contents.splitlines():
                    json.loads(line, parse_float=_finite_json_number, parse_constant=_finite_json_number)
            healthy[path] = (found_identity, rows)

        if not healthy and (enrolled or damaged):
            raise ValueError("No verified PAPER_ONLY database copy is available. Saved files were preserved.")

        newest = {}
        for _, rows in healthy.values():
            if _extends(rows, newest):
                newest = rows
            elif not _extends(newest, rows):
                raise ValueError("PAPER_ONLY database histories disagree. Both copies were preserved.")

        identity = identity or uuid4().hex
        repairs = [path for path in (self.path, self.backup) if healthy.get(path) != (identity, newest)]
        # Keep the only verified complete copy in place until its replacement exists.
        repairs.sort(key=lambda path: path in healthy and healthy[path][1] == newest)
        for path in repairs:
            self._repair(path, identity, newest)

        if not enrolled:
            draft = self.marker.with_suffix(".tmp")
            with draft.open("wb") as file:
                file.write((identity + "\n").encode("ascii"))
                file.flush()
                os.fsync(file.fileno())
            os.replace(draft, self.marker)

    def _repair(self, path, identity, snapshots):
        token = uuid4().hex
        temporary = path.with_name(f"{path.name}.repair-{token}")
        try:
            with self._database(temporary) as database, database:
                for statement in _TABLES:
                    database.execute(statement)
                database.execute("INSERT INTO store_identity VALUES (1, ?)", (identity,))
                database.executemany(_UPSERT, ((name, contents, sha256(contents).hexdigest())
                                              for name, contents in snapshots.items()))
            if self._read_store(temporary) != (identity, snapshots):
                raise ValueError("The rebuilt PAPER_ONLY database copy did not verify.")
            for suffix in ("", "-journal", "-wal", "-shm"):
                original = path.with_name(path.name + suffix)
                if original.exists():
                    os.replace(original, original.with_name(f"{original.name}.preserved-{token}"))
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def save(self, name, original, updated):
        new_fingerprint = sha256(updated).hexdigest()
        self._validate(name, updated, new_fingerprint)
        for path in (self.path, self.backup):
            self._save_copy(path, name, original, updated, new_fingerprint)

    def _save_copy(self, path, name, original, updated, new_fingerprint):
        with self._database(path) as database:
            with database:
                database.execute("BEGIN IMMEDIATE")
                prior = database.execute("SELECT contents, fingerprint FROM daily_journals WHERE name = ?", (name,)).fetchone()
                if prior is not None:
                    contents, fingerprint = prior
                    self._validate(name, contents, fingerprint)
                    if contents != original and contents != updated:
                        raise ValueError("Pending PAPER_ONLY event conflicts with the saved journal.")
                if prior is None or prior[0] != updated:
                    database.execute(_UPSERT, (name, updated, new_fingerprint))
                database.commit()
