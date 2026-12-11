from contextlib import closing
from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from automation.forex_engine import journal
from automation.forex_engine.paper_execution import PaperExecutionEngine
from automation.forex_engine.risk import RiskEngine
from test_paper_restart import resume, setup_case


def test_older_verified_journal_is_copied_and_can_be_rebuilt(tmp_path):
    config, signal, check, writer = setup_case(tmp_path)
    older = PaperExecutionEngine(config, RiskEngine(config), writer)
    trade = older.submit_signal(signal, check)
    older.close_trade(trade.trade_id, signal.take_profit)
    original = writer.journal_path.read_bytes()
    with resume(config, writer) as engine:
        assert engine.daily_fill_count == 2
    writer.journal_path.unlink()
    with resume(config, writer) as engine:
        assert [item.trade_id for item in engine.closed_trades] == [trade.trade_id]
        assert (engine.daily_trade_count, engine.daily_fill_count) == (1, 2)
        assert engine.current_balance_usd == older.current_balance_usd
    assert writer.journal_path.read_bytes() == original


def test_two_invalid_stored_copies_are_refused_before_journal_is_rebuilt(tmp_path):
    config, signal, check, writer = setup_case(tmp_path)
    with resume(config, writer) as engine:
        engine.submit_signal(signal, check, request_id="wrong-copy-checksum")
    writer.journal_path.unlink()
    for name in (".forex-durable.sqlite3", ".forex-durable-backup.sqlite3"):
        with closing(sqlite3.connect(tmp_path / name)) as database, database:
            database.execute("UPDATE daily_journals SET contents = ?", (b"changed bytes",))
    with pytest.raises(ValueError, match="No verified PAPER_ONLY database copy"):
        with resume(config, writer):
            pytest.fail("Recovery unexpectedly accepted a damaged copy.")
    assert not writer.journal_path.exists()


def test_both_utc_days_are_rebuilt_with_fill_counts_unchanged(tmp_path, monkeypatch):
    config, signal, check, writer = setup_case(tmp_path)
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    with resume(config, writer) as engine:
        with monkeypatch.context() as prior_day:
            prior_day.setattr(journal, "utc_now_iso", yesterday.isoformat)
            trade = engine.submit_signal(signal, check, request_id="across-utc-days")
        engine.close_trade(trade.trade_id, signal.take_profit)
    saved = {path.name: path.read_bytes() for path in tmp_path.glob("forex_paper_journal_*.jsonl")}
    assert len(saved) == 2
    for name in saved:
        (tmp_path / name).unlink()
    with resume(config, writer) as engine:
        assert [item.trade_id for item in engine.closed_trades] == [trade.trade_id]
        assert (engine.daily_trade_count, engine.daily_fill_count) == (0, 1)
    assert {name: (tmp_path / name).read_bytes() for name in saved} == saved


def test_old_pending_marker_does_not_prevent_restoring_a_newer_commit(tmp_path, monkeypatch):
    config, signal, check, writer = setup_case(tmp_path)
    pending_path = tmp_path / ".forex-recovery.pending"
    real_replace = journal.os.replace

    def break_publication(source, destination):
        if destination.name.startswith("forex_paper_journal_"):
            raise OSError("simulated loss of JSON publication")
        real_replace(source, destination)

    with resume(config, writer) as engine:
        with monkeypatch.context() as failed:
            failed.setattr(journal.os, "replace", break_publication)
            with pytest.raises(OSError, match="simulated loss"):
                engine.submit_signal(signal, check, request_id="stale-marker")
    old_pending = pending_path.read_bytes()
    with resume(config, writer) as engine:
        opened = engine.submit_signal(signal, check, request_id="stale-marker")
        engine.close_trade(opened.trade_id, signal.take_profit)
    latest = writer.journal_path.read_bytes()
    writer.journal_path.unlink()
    pending_path.write_bytes(old_pending)

    with resume(config, writer) as engine:
        assert [trade.trade_id for trade in engine.closed_trades] == [opened.trade_id]
        assert (engine.daily_trade_count, engine.daily_fill_count) == (1, 2)
        assert engine.current_balance_usd == 505
    assert writer.journal_path.read_bytes() == latest
    assert not pending_path.exists()
