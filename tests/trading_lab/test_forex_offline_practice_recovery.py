import importlib
import json
from hashlib import sha256
from datetime import datetime
from pathlib import Path
import sys
from types import ModuleType
from unittest.mock import Mock

import pytest

from automation.forex_engine import journal, paper_execution
from automation.forex_engine.durable_journal import DurableJournal


ENTRY = "apps.trading_lab.trading_lab.forex_offline_practice_entry"
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def practice(monkeypatch):
    signal = {"pair": "EURUSD", "direction": "buy", "candidate_id": "mocked-buy-decision", "paper_only": True,
              "entry_price": 1.1035, "stop_loss": 1.1015, "take_profit": 1.1075, "risk_percent": 1.0, "score": 65}
    fills = [{"allowed": True, "action": "buy", "pair": "EURUSD", "filled_units": 500,
              "paper_order_id": "mock-buy", "fill_price": 1.1035},
             {"allowed": True, "action": "sell", "pair": "EURUSD", "filled_units": 500,
              "paper_order_id": "mock-sell", "entry_paper_order_id": "mock-buy", "fill_price": 1.1075,
              "realized_pnl": 2.0}]
    generate = Mock(return_value={"allowed": True, "candidates": [signal]})
    select = Mock(return_value={"allowed": True, "selected_candidates": [signal]})
    controller = Mock(return_value={"allowed": True, "paper_only": True, "session_status": "completed",
                                    "open_positions": {}, "trades_accepted": 2, "realized_pnl": 2.0,
                                    "final_cash": 502.0, "final_portfolio_state": {"trades_today": 2},
                                    "safety": {key: False for key in ("broker", "live_trading", "network_access", "real_orders")},
                                    "ledger_records": fills})
    for name, function, stub in (
        ("automation.forex_engine.strategy_candidates", "generate_strategy_candidates", generate),
        ("automation.forex_engine.multi_trade_queue", "build_multi_trade_queue", select),
        ("apps.trading_lab.trading_lab.forex_paper_session_controller", "run_paper_session", controller),
    ):
        module = ModuleType(name)
        setattr(module, function, stub)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, ENTRY, raising=False)
    return importlib.import_module(ENTRY), (generate, select, controller)


def _files(folder: Path) -> dict:
    return {path.relative_to(folder): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_app_reopens_saved_trade_without_changing_any_file(practice, tmp_path):
    entry, calls = practice
    result, status = entry.run_offline_practice(job_id="completed", output_dir=tmp_path)
    assert status == "completed"
    store = DurableJournal(result.parent / "journal")
    assert store.path.is_file() and store.backup.is_file()
    original = _files(result.parent)

    recovered = entry.reopen_offline_practice(job_id="completed", output_dir=tmp_path)

    assert recovered["status"] == "recovered"
    assert recovered["job_id"] == "completed"
    assert recovered["result_sha256"] == sha256(result.read_bytes()).hexdigest()
    assert recovered["saved_result"] == json.loads(result.read_bytes())
    assert recovered["journal_sha256"]
    assert recovered["daily_order_count"] == 2
    assert recovered["balance"] == 502
    assert recovered["open_trades"] == []
    closed, = recovered["closed_trades"]
    assert closed["trade_id"] == "mock-buy"
    assert closed["exit_paper_order_id"] == "mock-sell"
    assert closed["pnl_usd"] == 2
    with pytest.raises(FileExistsError):
        entry.run_offline_practice(job_id="completed", output_dir=tmp_path)
    assert _files(result.parent) == original

    mismatched = recovered["saved_result"]
    mismatched["trade_result"]["ledger_records"][1]["paper_order_id"] = "unrelated-close"
    result.write_text(json.dumps(mismatched), encoding="utf-8")
    before_refusal = _files(result.parent)
    with pytest.raises(ValueError, match="saved practice result does not match the recovered trade"):
        entry.reopen_offline_practice(job_id="completed", output_dir=tmp_path)
    assert _files(result.parent) == before_refusal
    assert [mock.call_count for mock in calls] == [1, 1, 1]


def test_app_reopens_after_interruption_between_the_two_close_copies(practice, monkeypatch, tmp_path):
    entry, calls = practice

    class SimulatedInterruption(BaseException):
        pass

    save = DurableJournal._save_copy

    def interrupt_close_backup(self, path, name, original, updated, fingerprint):
        if path == self.backup and b"paper_trade_closed" in updated:
            raise SimulatedInterruption
        return save(self, path, name, original, updated, fingerprint)

    job = tmp_path / "interrupted-close"
    journal = DurableJournal(job / "journal")
    with monkeypatch.context() as fault:
        fault.setattr(DurableJournal, "_save_copy", interrupt_close_backup)
        with pytest.raises(SimulatedInterruption):
            entry.run_offline_practice(job_id=job.name, output_dir=tmp_path)
    assert not (job / "result.json").exists()
    _, saved_backup = journal._read_store(journal.backup)
    backup_rows, = saved_backup.values()
    assert b"paper_trade_opened" in backup_rows and b"paper_trade_closed" not in backup_rows

    restored = entry.reopen_offline_practice(job_id=job.name, output_dir=tmp_path)

    assert restored["status"] == "recovered"
    assert restored["result_sha256"] is None and restored["saved_result"] is None
    assert restored["daily_order_count"] == 2 and restored["balance"] == 502
    assert restored["open_trades"] == []
    closed, = restored["closed_trades"]
    assert closed["trade_id"] == "mock-buy" and closed["exit_paper_order_id"] == "mock-sell"
    assert journal._read_store(journal.path) == journal._read_store(journal.backup)
    snapshot = _files(job)
    assert entry.reopen_offline_practice(job_id=job.name, output_dir=tmp_path) == restored
    assert _files(job) == snapshot
    assert [mock.call_count for mock in calls] == [1, 1, 1]


def test_normal_app_sends_recovery_only_to_the_reopen_function(monkeypatch, capsys, tmp_path):
    entry = ModuleType(ENTRY)
    entry.run_offline_practice = Mock(side_effect=AssertionError("recovery must not run a trade"))
    entry.reopen_offline_practice = Mock(return_value={"status": "recovered", "job_id": "closed-job"})
    monkeypatch.setitem(sys.modules, ENTRY, entry)
    spec = importlib.util.spec_from_file_location("aios_recovery_cli_test", ROOT / "aios.py")
    aios = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(aios)

    assert aios.main(["forex-practice", "--job-id", "closed-job", "--output-dir", str(tmp_path), "--recover-only"]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "recovered", "job_id": "closed-job"}
    entry.reopen_offline_practice.assert_called_once_with(job_id="closed-job", output_dir=tmp_path)
    entry.run_offline_practice.assert_not_called()


def test_recovery_uses_the_utc_day_without_losing_history(practice, monkeypatch, tmp_path):
    entry, calls = practice
    stamps = iter(("2026-12-10T23:59:59+00:00", "2026-12-11T00:00:01+00:00"))
    monkeypatch.setattr(journal, "utc_now_iso", lambda: next(stamps))
    monkeypatch.setattr(paper_execution, "utc_now_iso", lambda: "2026-12-11T00:01:00+00:00")
    result, status = entry.run_offline_practice(job_id="midnight", output_dir=tmp_path)
    assert status == "completed"
    unchanged = _files(result.parent)

    same_day = entry.reopen_offline_practice(job_id="midnight", output_dir=tmp_path)
    assert same_day["daily_order_count"] == 1 and same_day["daily_trade_count"] == 0
    assert same_day["job_order_count"] == 2 and same_day["balance"] == 502
    assert [trade["trade_id"] for trade in same_day["closed_trades"]] == ["mock-buy"]

    monkeypatch.setattr(paper_execution, "utc_now_iso", lambda: "2026-12-12T00:01:00+00:00")
    later = entry.reopen_offline_practice(job_id="midnight", output_dir=tmp_path)
    assert later["daily_order_count"] == later["daily_trade_count"] == 0
    assert later["job_order_count"] == 2 and later["balance"] == 502
    assert _files(result.parent) == unchanged
    assert [mock.call_count for mock in calls] == [1, 1, 1]


def test_recovery_refuses_nonstandard_numbers_in_result_and_journal(practice, tmp_path):
    entry, calls = practice
    result, status = entry.run_offline_practice(job_id="numbers", output_dir=tmp_path)
    assert status == "completed"
    good = result.read_bytes()
    for value in (b"NaN", b"Infinity", b"1e999"):
        result.write_bytes(good.replace(b'"job_id":', b'"invalid_number": ' + value + b', "job_id":', 1))
        before = _files(result.parent)
        with pytest.raises(ValueError, match="non-finite number"):
            entry.reopen_offline_practice(job_id="numbers", output_dir=tmp_path)
        assert _files(result.parent) == before

    result.write_bytes(good)
    store = DurableJournal(result.parent / "journal")
    history, = store.path.parent.glob("forex_paper_journal_*.jsonl")
    good_history = history.read_bytes()
    bad_history = good_history.replace(b'"metadata": {', b'"metadata": {"invalid_number": NaN, ', 1)
    store.save(history.name, good_history, bad_history)
    history.write_bytes(bad_history)
    before = _files(result.parent)
    with pytest.raises(ValueError, match="non-finite number"):
        entry.reopen_offline_practice(job_id="numbers", output_dir=tmp_path)
    assert _files(result.parent) == before
    assert [mock.call_count for mock in calls] == [1, 1, 1]


def test_recovery_refuses_linked_files_before_opening_them(practice, monkeypatch, tmp_path):
    entry, calls = practice
    result, status = entry.run_offline_practice(job_id="links", output_dir=tmp_path)
    assert status == "completed"
    store = DurableJournal(result.parent / "journal")
    before = _files(result.parent)

    def unexpected_read(*args, **kwargs):
        pytest.fail("A recovery input was opened before refusing a linked file.")

    for linked in (result, store.path):
        with monkeypatch.context() as fault:
            real_check = Path.is_symlink
            fault.setattr(Path, "is_symlink", lambda path: path == linked or real_check(path))
            fault.setattr(Path, "read_bytes", unexpected_read)
            fault.setattr(DurableJournal, "_read_store", unexpected_read)
            with pytest.raises(ValueError, match="linked file"):
                entry.reopen_offline_practice(job_id="links", output_dir=tmp_path)
    assert _files(result.parent) == before
    assert [mock.call_count for mock in calls] == [1, 1, 1]


def test_recovery_refuses_nonfinite_snapshot_before_rebuilding_missing_view(practice, tmp_path):
    entry, calls = practice
    result, status = entry.run_offline_practice(job_id="damaged-copy", output_dir=tmp_path)
    assert status == "completed"
    store = DurableJournal(result.parent / "journal")
    history, = store.path.parent.glob("forex_paper_journal_*.jsonl")
    good_history = history.read_bytes()
    bad_history = good_history.replace(b'"metadata": {', b'"metadata": {"invalid_number": Infinity, ', 1)
    assert bad_history != good_history
    store.save(history.name, good_history, bad_history)
    history.unlink()
    before = _files(result.parent)

    with pytest.raises(ValueError, match="non-finite number"):
        entry.reopen_offline_practice(job_id="damaged-copy", output_dir=tmp_path)

    assert not history.exists()
    assert _files(result.parent) == before
    assert [mock.call_count for mock in calls] == [1, 1, 1]


def test_recovery_keeps_the_known_close_when_stopped_just_after_saving_the_buy(practice, monkeypatch, tmp_path):
    entry, calls = practice
    job = tmp_path / "interrupted-after-buy"
    monkeypatch.setattr(journal, "utc_now_iso", lambda: "2026-12-10T23:59:00+00:00")
    monkeypatch.setattr(paper_execution, "utc_now_iso", lambda: "2026-12-11T00:01:00+00:00")

    class SimulatedInterruption(BaseException):
        pass

    save_open = journal.JournalWriter.write_trade_opened

    def interrupt_after_saved_buy(self, trade, **options):
        save_open(self, trade, **options)
        raise SimulatedInterruption

    with monkeypatch.context() as fault:
        fault.setattr(journal.JournalWriter, "write_trade_opened", interrupt_after_saved_buy)
        with pytest.raises(SimulatedInterruption):
            entry.run_offline_practice(job_id=job.name, output_dir=tmp_path)
    assert calls[-1].return_value["final_cash"] == 502
    assert not (job / "result.json").exists()
    assert not (job / "journal" / ".forex-recovery.pending").exists()
    writer = journal.JournalWriter(job / "journal")
    assert [row["event_type"] for row in writer.trade_events()] == ["paper_trade_opened"]
    store = DurableJournal(job / "journal")
    first_copy = store._read_store(store.path)
    assert first_copy == store._read_store(store.backup)

    recovered = entry.reopen_offline_practice(job_id=job.name, output_dir=tmp_path)

    assert (recovered["balance"], recovered["job_order_count"]) == (502, 2)
    assert recovered["daily_order_count"] == 0
    assert recovered["open_trades"] == [] and recovered["result_sha256"] is None
    closed, = recovered["closed_trades"]
    assert (closed["trade_id"], closed["exit_paper_order_id"], closed["pnl_usd"]) == ("mock-buy", "mock-sell", 2)
    assert datetime.fromisoformat(closed["opened_at"]) <= datetime.fromisoformat(closed["closed_at"])
    rows = list(writer.trade_events())
    assert [row["event_type"] for row in rows] == ["paper_trade_opened", "paper_trade_closed"]
    assert rows[1]["timestamp"] == "2026-12-10T23:59:00+00:00"
    assert rows[0]["payload"]["opened_at"] == rows[0]["timestamp"]
    assert rows[1]["payload"]["closed_at"] == rows[1]["timestamp"]
    assert store._read_store(store.path) == store._read_store(store.backup)
    repaired = _files(job)
    assert entry.reopen_offline_practice(job_id=job.name, output_dir=tmp_path) == recovered
    assert _files(job) == repaired
    assert [mock.call_count for mock in calls] == [1, 1, 1]


def test_recovery_leaves_a_genuine_buy_open_when_no_close_was_accepted(practice, tmp_path):
    entry, calls = practice
    controller = calls[-1]
    controller.return_value.update(session_status="incomplete", trades_accepted=1, realized_pnl=0, final_cash=500,
                                   ledger_records=controller.return_value["ledger_records"][:1])
    result, status = entry.run_offline_practice(job_id="open-only", output_dir=tmp_path)
    assert status == "blocked"
    original = _files(result.parent)

    recovered = entry.reopen_offline_practice(job_id="open-only", output_dir=tmp_path)

    assert recovered["closed_trades"] == []
    assert [trade["trade_id"] for trade in recovered["open_trades"]] == ["mock-buy"]
    assert (recovered["balance"], recovered["job_order_count"]) == (500, 1)
    assert _files(result.parent) == original
    assert [mock.call_count for mock in calls] == [1, 1, 1]
