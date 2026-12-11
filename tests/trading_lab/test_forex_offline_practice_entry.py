import builtins
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType
from unittest.mock import Mock

import pytest


ROOT = Path(__file__).resolve().parents[2]
ENTRY = "apps.trading_lab.trading_lab.forex_offline_practice_entry"


def test_normal_app_passes_practice_options_to_the_entry(monkeypatch, tmp_path):
    original_import = builtins.__import__

    def import_without_worker_runtime(name, *args, **kwargs):
        if name == "automation.orchestration.aios_master_runtime_v1":
            pytest.fail("The practice command must not import the normal worker runtime")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_worker_runtime)
    entry = ModuleType(ENTRY)
    result = tmp_path / "one-case" / "result.json"
    entry.run_offline_practice = Mock(return_value=(result, "completed"))
    monkeypatch.setitem(sys.modules, ENTRY, entry)
    spec = importlib.util.spec_from_file_location("aios_practice_cli_test", ROOT / "aios.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.main(["forex-practice", "--job-id", "one-case", "--output-dir", str(tmp_path)]) == 0
    entry.run_offline_practice.assert_called_once_with(job_id="one-case", output_dir=tmp_path)
    assert not result.exists()
    with pytest.raises(SystemExit) as rejected:
        module.main(["forex-practice", "--job-id", "unused", "--output-dir", str(tmp_path), "--mode", "APPLY"])
    assert rejected.value.code == 2
    assert entry.run_offline_practice.call_count == 1


def test_one_shot_reserves_the_id_before_the_mocked_handoff(monkeypatch, tmp_path):
    candidate = {"pair": "EURUSD", "direction": "buy", "candidate_id": "mocked-decision", "paper_only": True,
                 "entry_price": 1.1035, "stop_loss": 1.1015, "take_profit": 1.1075, "risk_percent": 1.0, "score": 65}
    generate = Mock(return_value={"allowed": True, "candidates": [candidate]})
    select = Mock(return_value={"allowed": True, "selected_candidates": [candidate]})
    session = Mock(return_value={"allowed": False, "session_status": "stopped_blocked",
                                 "block_reasons": ["mocked_no_execution"], "ledger_records": []})
    for name, function, replacement in (
        ("automation.forex_engine.strategy_candidates", "generate_strategy_candidates", generate),
        ("automation.forex_engine.multi_trade_queue", "build_multi_trade_queue", select),
        ("apps.trading_lab.trading_lab.forex_paper_session_controller", "run_paper_session", session),
    ):
        dependency = ModuleType(name)
        setattr(dependency, function, replacement)
        monkeypatch.setitem(sys.modules, name, dependency)
    monkeypatch.delitem(sys.modules, ENTRY, raising=False)
    from apps.trading_lab.trading_lab import forex_offline_practice_entry as entry

    path, status = entry.run_offline_practice(job_id="one-job", output_dir=tmp_path)
    assert status == "blocked"
    proof = json.loads(path.read_bytes())
    assert proof["strategy_signal"]["candidate_id"] == "mocked-decision"
    assert proof["trade_result"]["ledger_records"] == []
    phases = session.call_args.args[0]
    assert [step["cycle_phase"] for step in phases] == ["evaluate", "enter", "monitor", "exit"]
    assert phases[1]["stop_loss"] == candidate["stop_loss"]
    assert phases[-1]["market"]["EURUSD"]["bid"] == candidate["take_profit"]
    assert session.call_args.kwargs["market"]["EURUSD"]["ask"] == candidate["entry_price"]
    assert select.call_args.args[0] == generate.return_value
    original = path.read_bytes()

    with pytest.raises(FileExistsError):
        entry.run_offline_practice(job_id="one-job", output_dir=tmp_path)
    assert path.read_bytes() == original
    incomplete = tmp_path / "interrupted"
    incomplete.mkdir()
    with pytest.raises(FileExistsError):
        entry.run_offline_practice(job_id="interrupted", output_dir=tmp_path)
    assert list(incomplete.iterdir()) == []
    assert generate.call_count == select.call_count == session.call_count == 1

    session.return_value["invalid_nested"] = {"price": float("nan")}
    failed_path, status = entry.run_offline_practice(job_id="invalid-result", output_dir=tmp_path)
    assert status == "blocked"
    assert json.loads(failed_path.read_bytes())["block_reason"] == "practice_result_is_not_valid_json"
    assert not (failed_path.parent / ".result.tmp").exists()
    with pytest.raises(FileExistsError):
        entry.run_offline_practice(job_id="invalid-result", output_dir=tmp_path)
    assert session.call_count == 2

    for name, field, value in (("invalid-ask", "ask", float("nan")), ("invalid-candle", "close", 0.0)):
        market = entry._invented_market()
        target = market if field == "ask" else market["candles"][0]
        target[field] = value
        with monkeypatch.context() as patch:
            patch.setattr(entry, "_invented_market", lambda: market)
            with pytest.raises(ValueError, match="finite positive price"):
                entry.run_offline_practice(job_id=name, output_dir=tmp_path)
        assert not (tmp_path / name).exists()
    assert generate.call_count == select.call_count == session.call_count == 2

    candidate["take_profit"] = float("inf")
    with pytest.raises(ValueError, match="finite positive price"):
        entry.run_offline_practice(job_id="invalid-signal-price", output_dir=tmp_path)
    assert not (tmp_path / "invalid-signal-price").exists()
    assert select.call_count == 2

    candidate["take_profit"] = 1.1075
    select.return_value["selected_candidates"] = [{**candidate, "stop_loss": -1.0}]
    with pytest.raises(ValueError, match="finite positive price"):
        entry.run_offline_practice(job_id="invalid-selected-price", output_dir=tmp_path)
    assert not (tmp_path / "invalid-selected-price").exists()

    for name, changed, message in (
        ("stop-above-bid", {"stop_loss": 1.1034}, "stop must be below the entry bid"),
        ("target-at-entry", {"take_profit": 1.1035}, "target must be above the entry price"),
    ):
        select.return_value["selected_candidates"] = [{**candidate, **changed}]
        with pytest.raises(ValueError, match=message):
            entry.run_offline_practice(job_id=name, output_dir=tmp_path)
        assert not (tmp_path / name).exists()
    assert session.call_count == 2
