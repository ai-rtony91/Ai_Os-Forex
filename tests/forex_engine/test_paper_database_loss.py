from contextlib import closing
from hashlib import sha256
import os
import sqlite3

import pytest

from automation.forex_engine.durable_journal import DurableJournal
from test_paper_restart import resume, setup_case


def save_only_first_copy(monkeypatch):
    original = DurableJournal._save_copy

    def interrupt(self, path, *contents):
        if path == self.backup:
            raise OSError("stopped before saving the second copy")
        return original(self, path, *contents)

    monkeypatch.setattr(DurableJournal, "_save_copy", interrupt)


def test_restart_finishes_a_close_saved_to_only_one_copy(tmp_path, monkeypatch):
    config, signal, check, writer = setup_case(tmp_path)
    store = DurableJournal(tmp_path)
    with resume(config, writer) as engine:
        trade = engine.submit_signal(signal, check, request_id="one-replica")
        with monkeypatch.context() as interrupted:
            save_only_first_copy(interrupted)
            with pytest.raises(OSError, match="second copy"):
                engine.close_trade(trade.trade_id, signal.take_profit)
        assert engine.daily_fill_count == 1
    with resume(config, writer) as engine:
        assert [item.trade_id for item in engine.closed_trades] == [trade.trade_id]
        assert (engine.daily_trade_count, engine.daily_fill_count) == (1, 2)
        assert engine.current_balance_usd == 505
        contents = writer.journal_path.read_bytes()
        engine.close_trade(trade.trade_id, signal.take_profit)
        assert writer.journal_path.read_bytes() == contents
    assert store._read_store(store.path) == store._read_store(store.backup)


def test_losing_the_only_newer_copy_before_ack_keeps_last_saved_order(tmp_path, monkeypatch):
    config, signal, check, writer = setup_case(tmp_path)
    store = DurableJournal(tmp_path)
    with resume(config, writer) as engine:
        trade = engine.submit_signal(signal, check, request_id="before-ack")
        with monkeypatch.context() as interrupted:
            save_only_first_copy(interrupted)
            with pytest.raises(OSError, match="second copy"):
                engine.close_trade(trade.trade_id, signal.take_profit)
    store.path.rename(tmp_path / "removed-newer.sqlite3")
    (tmp_path / ".forex-recovery.pending").rename(tmp_path / "removed-pending")
    with resume(config, writer) as engine:
        assert [item.trade_id for item in engine.open_trades] == [trade.trade_id]
        assert (engine.daily_trade_count, engine.daily_fill_count) == (1, 1)
        engine.close_trade(trade.trade_id, signal.take_profit)
        assert (engine.daily_trade_count, engine.daily_fill_count) == (1, 2)


def test_conflicting_valid_database_histories_are_preserved(tmp_path):
    config, signal, check, writer = setup_case(tmp_path)
    store = DurableJournal(tmp_path)
    with resume(config, writer) as engine:
        engine.submit_signal(signal, check, request_id="conflicting-copies")
    different = writer.journal_path.read_bytes().replace(b"EURUSD", b"GBPUSD")
    with closing(sqlite3.connect(store.backup)) as database, database:
        database.execute("UPDATE daily_journals SET contents = ?, fingerprint = ?",
                         (different, sha256(different).hexdigest()))
    files = (store.path, store.backup, store.marker, writer.journal_path)
    before = {path: path.read_bytes() for path in files}
    with pytest.raises(ValueError, match="histories disagree"):
        with resume(config, writer):
            pytest.fail("Recovery chose between conflicting histories.")
    assert {path: path.read_bytes() for path in files} == before


def test_interrupted_upgrade_keeps_a_verified_copy_of_the_old_database(tmp_path, monkeypatch):
    config, signal, check, writer = setup_case(tmp_path)
    store = DurableJournal(tmp_path)
    with resume(config, writer) as engine:
        trade = engine.submit_signal(signal, check, request_id="legacy-upgrade")
    with closing(sqlite3.connect(store.path)) as database, database:
        database.execute("DROP TABLE store_identity")
    store.backup.unlink()
    store.marker.unlink()
    writer.journal_path.unlink()
    actual_replace = os.replace

    def interrupt_after_preserving_old_database(source, destination):
        actual_replace(source, destination)
        if source == store.path:
            raise OSError("stopped during legacy database replacement")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(os, "replace", interrupt_after_preserving_old_database)
        with pytest.raises(OSError, match="legacy database replacement"):
            with resume(config, writer):
                pytest.fail("Legacy conversion was not interrupted.")
    assert not store.path.exists() and store.backup.exists()
    with resume(config, writer) as engine:
        assert [item.trade_id for item in engine.open_trades] == [trade.trade_id]
        assert (engine.daily_trade_count, engine.daily_fill_count) == (1, 1)


def test_database_from_another_folder_is_not_accepted_as_this_backup(tmp_path):
    own = tmp_path / "own"
    foreign = tmp_path / "foreign"
    for folder in (own, foreign):
        config, _, _, writer = setup_case(folder)
        with resume(config, writer):
            pass
    store = DurableJournal(own)
    store.backup.write_bytes(DurableJournal(foreign).backup.read_bytes())
    config, _, _, writer = setup_case(own)
    original = store.backup.read_bytes()
    with pytest.raises(ValueError, match="belong to different journals"):
        with resume(config, writer):
            pytest.fail("Recovery accepted a different journal's backup.")
    assert store.backup.read_bytes() == original
