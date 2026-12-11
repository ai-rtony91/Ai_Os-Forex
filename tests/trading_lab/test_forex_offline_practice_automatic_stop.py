import importlib.util
import json
import sys
from types import ModuleType
from unittest.mock import Mock

import pytest

from test_forex_offline_practice_recovery import ENTRY, ROOT, practice


@pytest.fixture
def stop_case(practice):
    entry, (generate, select, controller) = practice
    result = controller.return_value
    opening, closing = result["ledger_records"]
    closing.update(fill_price=1.1013, realized_pnl=-1.10, close_reason="stop_loss")
    result.update(realized_pnl=-1.10, final_cash=498.90, session_steps=[
        {"index": 2, "phase": "monitor", "status": "passed",
         "open_positions": {"EURUSD": {"units": 500, "average_entry_price": opening["fill_price"]}}},
        {"index": 3, "phase": "exit", "ledger_record": closing},
    ])
    return entry, generate, select, controller


def test_stop_price_update_keeps_the_open_position_then_saves_a_linked_close(stop_case, tmp_path):
    entry, generate, select, controller = stop_case
    receipt_path, status = entry.run_offline_practice(job_id="automatic-stop", output_dir=tmp_path, automatic_stop=True)
    assert status == "completed"
    receipt = json.loads(receipt_path.read_bytes())
    assert receipt["scenario"] == "automatic_stop"
    assert receipt["strategy_signal"]["candidate_id"] == "mocked-buy-decision"
    assert select.call_args.args[0] == generate.return_value
    controller.assert_called_once()
    phases = controller.call_args.args[0]
    assert [phase["cycle_phase"] for phase in phases] == ["evaluate", "enter", "monitor", "monitor"]
    assert phases[2]["action"] == phases[3]["action"] == "hold"
    assert phases[2]["market"]["EURUSD"]["bid"] == 1.1033
    assert phases[3]["market"]["EURUSD"]["bid"] == 1.1013
    assert phases[2]["market"]["EURUSD"]["bid"] > phases[1]["stop_loss"] > phases[3]["market"]["EURUSD"]["bid"]
    result = receipt["trade_result"]
    opening, closing = result["ledger_records"]
    assert result["session_steps"][0]["open_positions"]["EURUSD"]["units"] == 500
    assert closing["entry_paper_order_id"] == opening["paper_order_id"]
    assert closing["close_reason"] == "stop_loss" and closing["fill_price"] == 1.1013
    assert result["realized_pnl"] == -1.10 and result["final_cash"] == 498.90
    assert result["open_positions"] == {} and result["final_portfolio_state"]["trades_today"] == 2


@pytest.mark.parametrize("missing_proof", ["open_above_stop", "stop_close_reason"])
def test_stop_scenario_refuses_to_claim_success_without_the_expected_result(stop_case, tmp_path, missing_proof):
    entry, _, _, controller = stop_case
    result = controller.return_value
    if missing_proof == "open_above_stop":
        result["session_steps"][0]["open_positions"] = {}
    else:
        result["ledger_records"][1].pop("close_reason")
    receipt_path, status = entry.run_offline_practice(job_id="not-proved", output_dir=tmp_path, automatic_stop=True)
    assert status == "blocked"
    receipt = json.loads(receipt_path.read_bytes())
    assert receipt["block_reason"] == "automatic_stop_was_not_proved"
    assert "completed_trades" not in receipt
    assert receipt["trade_result"]["ledger_records"][1]["paper_order_id"] == "mock-sell"


def test_normal_app_passes_only_the_requested_stop_option(monkeypatch, tmp_path):
    entry = ModuleType(ENTRY)
    entry.run_offline_practice = Mock(return_value=(tmp_path / "result.json", "completed"))
    entry.reopen_offline_practice = Mock(side_effect=AssertionError("mixed recovery and automatic stop"))
    monkeypatch.setitem(sys.modules, ENTRY, entry)
    spec = importlib.util.spec_from_file_location("aios_stop_cli_test", ROOT / "aios.py")
    aios = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(aios)
    arguments = ["forex-practice", "--job-id", "one", "--output-dir", str(tmp_path)]

    assert aios.main([*arguments, "--automatic-stop"]) == 0
    entry.run_offline_practice.assert_called_once_with(job_id="one", output_dir=tmp_path, automatic_stop=True)
    entry.run_offline_practice.reset_mock()
    with pytest.raises(SystemExit) as mixed:
        aios.main([*arguments, "--automatic-stop", "--recover-only"])
    assert mixed.value.code == 2
    entry.run_offline_practice.assert_not_called()
    entry.reopen_offline_practice.assert_not_called()

    assert aios.main(arguments) == 0
    entry.run_offline_practice.assert_called_once_with(job_id="one", output_dir=tmp_path)
