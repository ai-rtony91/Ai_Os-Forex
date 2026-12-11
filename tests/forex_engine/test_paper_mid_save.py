from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import pytest

from automation.forex_engine import journal, paper_execution
from automation.forex_engine.risk import RiskEngine
from test_paper_restart import resume, setup_case


def interrupt_main_save(monkeypatch):
    real_replace = journal.os.replace

    def fail_once(source, destination):
        if destination.name.startswith("forex_paper_journal_"):
            raise OSError("simulated interruption before journal replacement")
        return real_replace(source, destination)

    monkeypatch.setattr(journal.os, "replace", fail_once)


def old_journal_without_final_newline(config, signal, check, writer):
    engine = paper_execution.PaperExecutionEngine(config, RiskEngine(config), writer)
    trade = engine.submit_signal(signal, check)
    contents = writer.journal_path.read_bytes().rstrip(b"\n")
    writer.journal_path.write_bytes(contents)
    return trade.trade_id, contents


def test_saved_close_keeps_its_day_after_a_later_restart(tmp_path, monkeypatch):
    config, signal, check, writer = setup_case(tmp_path)
    now = datetime.now(timezone.utc)
    opened = now - timedelta(days=2)
    closed = now - timedelta(days=1)
    monkeypatch.setattr(journal, "utc_now_iso", opened.isoformat)
    with resume(config, writer) as engine:
        trade = engine.submit_signal(signal, check, request_id="crosses-days")
        monkeypatch.setattr(journal, "utc_now_iso", closed.isoformat)
        with monkeypatch.context() as interrupted:
            interrupt_main_save(interrupted)
            with pytest.raises(OSError, match="simulated interruption"):
                engine.close_trade(trade.trade_id, signal.take_profit, closed_at=closed.isoformat())
        assert [item.trade_id for item in engine.open_trades] == [trade.trade_id]
    with resume(config, writer) as engine:
        assert [item.trade_id for item in engine.closed_trades] == [trade.trade_id]
        assert engine.current_balance_usd == 505
        assert (engine.daily_trade_count, engine.daily_fill_count) == (0, 0)
        monkeypatch.setattr(paper_execution, "utc_now_iso", opened.isoformat)
        assert (engine.daily_trade_count, engine.daily_fill_count) == (1, 1)
        monkeypatch.setattr(paper_execution, "utc_now_iso", closed.isoformat)
        assert (engine.daily_trade_count, engine.daily_fill_count) == (0, 1)


def test_conflicting_journal_stops_recovery_and_keeps_both_files(tmp_path, monkeypatch):
    config, signal, check, writer = setup_case(tmp_path)
    with resume(config, writer) as engine:
        trade = engine.submit_signal(signal, check, request_id="conflict")
        with monkeypatch.context() as interrupted:
            interrupt_main_save(interrupted)
            with pytest.raises(OSError, match="simulated interruption"):
                engine.close_trade(trade.trade_id, signal.take_profit)
        with pytest.raises(ValueError, match="finish the pending save"):
            engine.close_trade(trade.trade_id, signal.take_profit)
    pending_path = tmp_path / ".forex-recovery.pending"
    pending = pending_path.read_bytes()
    changed = writer.journal_path.read_bytes() + b'{"event_type":"other"}\n'
    writer.journal_path.write_bytes(changed)
    with pytest.raises(ValueError, match="conflicts with the saved journal"):
        with resume(config, writer):
            pytest.fail("Recovery unexpectedly accepted conflicting journal contents.")
    assert pending_path.read_bytes() == pending
    assert writer.journal_path.read_bytes() == changed


def test_damaged_confirmed_pending_save_is_kept_for_inspection(tmp_path):
    config, _, _, writer = setup_case(tmp_path)
    pending_path = tmp_path / ".forex-recovery.pending"
    pending_path.write_bytes(b"{incomplete")
    with pytest.raises(ValueError, match="Unreadable pending"):
        with resume(config, writer):
            pytest.fail("A damaged confirmed record was ignored.")
    assert pending_path.read_bytes() == b"{incomplete"
    assert not writer.journal_path.exists()


def test_recovery_keeps_pending_if_the_saved_rows_are_joined_without_a_newline(tmp_path, monkeypatch):
    config, signal, check, writer = setup_case(tmp_path)
    trade_id, before = old_journal_without_final_newline(config, signal, check, writer)
    with resume(config, writer) as engine:
        with monkeypatch.context() as interrupted:
            interrupt_main_save(interrupted)
            with pytest.raises(OSError, match="simulated interruption"):
                engine.close_trade(trade_id, signal.take_profit)
    pending_path = tmp_path / ".forex-recovery.pending"
    pending = json.loads(pending_path.read_bytes())
    malformed = before + (json.dumps(pending["event"], sort_keys=True) + "\n").encode("utf-8")
    pending["after_sha256"] = sha256(malformed).hexdigest()
    pending_path.write_text(json.dumps(pending) + "\n", encoding="utf-8")
    writer.journal_path.write_bytes(malformed)
    saved_pending = pending_path.read_bytes()
    with pytest.raises(ValueError, match="conflicts with the saved journal"):
        with resume(config, writer):
            pytest.fail("Recovery unexpectedly accepted two joined rows.")
    assert pending_path.read_bytes() == saved_pending
    assert writer.journal_path.read_bytes() == malformed


def test_recovery_accepts_the_correct_separator_in_an_already_saved_journal(tmp_path, monkeypatch):
    config, signal, check, writer = setup_case(tmp_path)
    trade_id, _ = old_journal_without_final_newline(config, signal, check, writer)
    real_replace = journal.os.replace

    def stop_after_replace(source, destination):
        real_replace(source, destination)
        if destination.name.startswith("forex_paper_journal_"):
            raise OSError("simulated interruption after journal replacement")

    with resume(config, writer) as engine:
        with monkeypatch.context() as interrupted:
            interrupted.setattr(journal.os, "replace", stop_after_replace)
            with pytest.raises(OSError, match="simulated interruption"):
                engine.close_trade(trade_id, signal.take_profit)
    complete = writer.journal_path.read_bytes()
    with resume(config, writer) as engine:
        assert [item.trade_id for item in engine.closed_trades] == [trade_id]
        assert engine.daily_fill_count == 2
    assert writer.journal_path.read_bytes() == complete
    assert not (tmp_path / ".forex-recovery.pending").exists()
