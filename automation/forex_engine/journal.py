"""JSONL journal writer for PAPER_ONLY forex simulation events."""

import json
import os
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from automation.forex_engine.durable_journal import DurableJournal
from automation.forex_engine.models import EngineMode, JournalEvent, utc_now_iso


def _json_line(record):
    return (json.dumps(record, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _append_row(original, event):
    separator = b"\n" if original and not original.endswith(b"\n") else b""
    return original + separator + _json_line(event)


def _sync_file(path, contents):
    with path.open("xb") as handle:
        handle.write(contents)
        handle.flush()
        os.fsync(handle.fileno())


def _is_committed(contents, record):
    event = record["event"]
    row = _json_line(event)
    if not contents.endswith(row) or sha256(contents).hexdigest() != record["after_sha256"]:
        return False
    prefix = contents[:-len(row)]
    possible_originals = (prefix, prefix[:-1]) if prefix.endswith(b"\n") else (prefix,)
    return any(sha256(original).hexdigest() == record["before_sha256"]
               and _append_row(original, event) == contents for original in possible_originals)


def _includes_committed_event(snapshot, record):
    row = _json_line(record["event"])
    position = snapshot.find(row)
    while position >= 0:
        if _is_committed(snapshot[:position + len(row)], record):
            return True
        position = snapshot.find(row, position + len(row))
    return False


class JournalWriter:
    def __init__(self, journal_dir):
        self.journal_dir = Path(journal_dir)
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        self._recovery_open = False
        self._pending = self.journal_dir / ".forex-recovery.pending"
        self._pending_draft = self.journal_dir / ".forex-recovery.pending.tmp"
        self._journal_draft = self.journal_dir / ".forex-recovery.journal.tmp"
        self._durable = DurableJournal(self.journal_dir)

    @contextmanager
    def recovery_session(self):
        """Keep one restartable engine at a time in a dedicated journal folder."""
        with (self.journal_dir / ".forex-recovery.lock").open("a+b") as lock:
            try:
                if os.name == "nt":
                    import msvcrt
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise ValueError("The PAPER_ONLY journal is already in use or cannot be locked.") from exc
            self._recovery_open = True
            try:
                self._durable.prepare()
                self._recover_pending()
                yield
            finally:
                self._recovery_open = False

    def trade_events(self):
        for path in sorted(self.journal_dir.glob("forex_paper_journal_*.jsonl")):
            with path.open(encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    try:
                        record = json.loads(line)
                        if not isinstance(record, dict) or not isinstance(record.get("event_type"), str):
                            raise ValueError("Invalid journal record.")
                    except ValueError as exc:
                        raise ValueError(f"Unreadable PAPER_ONLY journal: {path.name}:{number}") from exc
                    if record["event_type"] in {"paper_trade_opened", "paper_trade_closed"}:
                        yield record

    @property
    def journal_path(self) -> Path:
        today = datetime.now(timezone.utc).strftime("%Y%m%d")
        return self.journal_dir / f"forex_paper_journal_{today}.jsonl"

    def _event_destination(self, event):
        timestamp = datetime.fromisoformat(event["timestamp"])
        if timestamp.tzinfo is None:
            raise ValueError("A saved event needs a time zone.")
        day = timestamp.astimezone(timezone.utc).strftime("%Y%m%d")
        return self.journal_dir / f"forex_paper_journal_{day}.jsonl"

    def _read_pending(self, path):
        data = path.read_bytes()
        try:
            if not data.endswith(b"\n"):
                raise ValueError("Incomplete saved event.")
            record = json.loads(data)
            event = record["event"]
            self._event_destination(event)
            if (event["mode"] != EngineMode.PAPER_ONLY or not isinstance(event["event_type"], str)
                    or not isinstance(event["payload"], dict)):
                raise ValueError("Invalid saved event.")
            for key in ("before_sha256", "after_sha256"):
                digest = record[key]
                if not isinstance(digest, str) or len(digest) != 64 or len(bytes.fromhex(digest)) != 32:
                    raise ValueError("Invalid journal fingerprint.")
            # A valid complete draft must also have byte-for-byte intact contents.
            if sha256(_json_line(event)).hexdigest() != record["event_sha256"]:
                raise ValueError("Damaged saved event.")
            return record
        except (KeyError, OverflowError, TypeError, ValueError) as exc:
            raise ValueError(f"Unreadable pending PAPER_ONLY event: {path.name}") from exc

    def _publish_view(self, destination, contents):
        self._journal_draft.unlink(missing_ok=True)
        try:
            _sync_file(self._journal_draft, contents)
            os.replace(self._journal_draft, destination)
        finally:
            self._journal_draft.unlink(missing_ok=True)

    def _restore_durable_views(self):
        snapshots = dict(self._durable.snapshots())
        to_restore = []
        for name, durable in snapshots.items():
            destination = self.journal_dir / name
            current = destination.read_bytes() if destination.exists() else b""
            if current != durable:
                if not durable.startswith(current):
                    raise ValueError("Pending PAPER_ONLY event conflicts with the saved journal.")
                to_restore.append((destination, durable))
        for destination, durable in to_restore:
            self._publish_view(destination, durable)
        return snapshots

    def keep_verified_views(self):
        """Backfill journals from the older writer after the engine has replayed them."""
        mirrored = {name for name, _ in self._durable.snapshots()}
        for path in sorted(self.journal_dir.glob("forex_paper_journal_*.jsonl")):
            if path.name not in mirrored:
                contents = path.read_bytes()
                self._durable.save(path.name, contents, contents)

    def _commit_pending(self, record):
        event = record["event"]
        destination = self._event_destination(event)
        current = destination.read_bytes() if destination.exists() else b""
        digest = sha256(current).hexdigest()
        if digest == record["after_sha256"]:
            if not _is_committed(current, record):
                raise ValueError("Pending PAPER_ONLY event conflicts with the saved journal.")
        else:
            updated = _append_row(current, event)
            if digest != record["before_sha256"] or sha256(updated).hexdigest() != record["after_sha256"]:
                raise ValueError("Pending PAPER_ONLY event conflicts with the saved journal.")
            self._durable.save(destination.name, current, updated)
            self._publish_view(destination, updated)
        self._pending.unlink()

    def _recover_pending(self):
        record = None
        if self._pending.exists():
            record = self._read_pending(self._pending)
        elif self._pending_draft.exists():
            try:
                record = self._read_pending(self._pending_draft)
            except ValueError:
                # A partial first write contains no recoverable event.
                self._pending_draft.unlink()
            else:
                os.replace(self._pending_draft, self._pending)
        snapshots = self._restore_durable_views()
        if record is not None:
            name = self._event_destination(record["event"]).name
            if _includes_committed_event(snapshots.get(name, b""), record):
                self._pending.unlink()
            else:
                self._commit_pending(record)

    def write_event(self, event_type, payload):
        event = JournalEvent(
            event_type=event_type,
            timestamp=utc_now_iso(),
            mode=EngineMode.PAPER_ONLY,
            payload=payload,
        )
        if self._recovery_open:
            if self._pending.exists() or self._pending_draft.exists():
                raise ValueError("Restart the PAPER_ONLY session to finish the pending save.")
            data = asdict(event)
            destination = self._event_destination(data)
            original = destination.read_bytes() if destination.exists() else b""
            record = {"event": data, "event_sha256": sha256(_json_line(data)).hexdigest(),
                      "before_sha256": sha256(original).hexdigest(),
                      "after_sha256": sha256(_append_row(original, data)).hexdigest()}
            try:
                _sync_file(self._pending_draft, _json_line(record))
                os.replace(self._pending_draft, self._pending)
            finally:
                self._pending_draft.unlink(missing_ok=True)
            self._commit_pending(record)
        else:
            with self.journal_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(asdict(event), sort_keys=True) + "\n")
        return event

    def write_trade_opened(self, trade, *, request_id=None):
        payload = self._trade_payload(trade)
        if request_id is not None:
            payload["request_id"] = request_id
        return self.write_event("paper_trade_opened", payload)

    def write_trade_closed(self, trade):
        return self.write_event("paper_trade_closed", self._trade_payload(trade))

    def _trade_payload(self, trade):
        if self._recovery_open:
            return asdict(trade)
        payload = {
            "trade_id": trade.trade_id,
            "symbol": trade.symbol,
            "direction": trade.direction,
            "entry_price": trade.entry_price,
            "stop_loss": trade.stop_loss,
            "take_profit": trade.take_profit,
            "confidence_score": trade.confidence_score,
            "risk_amount_usd": trade.risk_amount_usd,
            "position_size_units": trade.position_size_units,
            "status": trade.status,
        }
        if trade.status == "CLOSED":
            payload["pnl_usd"] = trade.pnl_usd
            payload["outcome"] = trade.outcome
            payload["exit_price"] = trade.exit_price
        return payload
