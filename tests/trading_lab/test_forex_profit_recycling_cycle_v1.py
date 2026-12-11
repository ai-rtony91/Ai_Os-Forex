from __future__ import annotations

import importlib.util
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = REPO_ROOT / "apps" / "trading_lab" / "trading_lab" / "forex_paper_session_controller.py"
RISK_PATH = REPO_ROOT / "apps" / "trading_lab" / "trading_lab" / "forex_risk_controls.py"
PORTFOLIO_PATH = REPO_ROOT / "apps" / "trading_lab" / "trading_lab" / "forex_portfolio_state.py"


def load_module():
    spec = importlib.util.spec_from_file_location("forex_paper_session_controller", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def market() -> dict[str, object]:
    return {"EURUSD": {"bid": 1.1000, "ask": 1.1002}}


def limits(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "max_position_size_units": 5000,
        "max_risk_percent": 1.0,
        "daily_loss_limit": 100.0,
        "max_trades_per_day": 20,
    }
    base.update(overrides)
    return base


def evaluate_signal() -> dict[str, object]:
    return {
        "pair": "EURUSD",
        "cycle_phase": "evaluate",
        "ranked_pairs": [{"pair": "EURUSD", "rank": 1, "proposed_allocation_percent": 0.5}],
        "confidence_score": 84.0,
        "spread_score": 92.0,
        "volatility_score": 76.0,
        "liquidity_score": 88.0,
        "expectancy_score": 79.0,
        "drawdown_score": 91.0,
        "risk_adjusted_score": 81.0,
    }


def enter_signal(action: str = "buy", units: int = 1000, **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "pair": "EURUSD",
        "cycle_phase": "enter",
        "action": action,
        "position_size_units": units,
        "risk_percent": 0.5,
    }
    payload.update(overrides)
    return payload


def monitor_signal(action: str = "hold") -> dict[str, object]:
    return {"pair": "EURUSD", "cycle_phase": "monitor", "action": action}


def exit_signal(action: str = "close", bid: float = 1.1012) -> dict[str, object]:
    return {
        "pair": "EURUSD",
        "cycle_phase": "exit",
        "action": action,
        "position_size_units": 1000,
        "risk_percent": 0.5,
        "market": {"EURUSD": {"bid": bid, "ask": round(bid + 0.0002, 5)}},
    }


def run_cycle(signals: list[dict[str, object]], **kwargs: object) -> dict[str, object]:
    module = load_module()
    options: dict[str, object] = {
        "account_snapshot": {"cash_balance": 1000.0, "starting_balance": 1000.0},
        "limits": limits(),
        "market": market(),
        "config": {"slippage_pips": 0.0, "max_spread_pips": 3.0},
    }
    options.update(kwargs)
    return module.run_paper_session(signals, **options)


def test_strict_cycle_requires_evaluate_before_enter() -> None:
    result = run_cycle([enter_signal()])
    assert result["allowed"] is False
    assert result["block_reasons"] == ["cycle_phase_mismatch"]


def test_enter_monitor_and_exit_phase_action_gates() -> None:
    enter_block = run_cycle([evaluate_signal(), enter_signal("sell")])
    assert enter_block["block_reasons"] == ["enter_requires_buy_action"]

    monitor_block = run_cycle([evaluate_signal(), enter_signal(), monitor_signal("sell")])
    assert monitor_block["block_reasons"] == ["monitor_disallows_trade_action"]

    exit_block = run_cycle([evaluate_signal(), enter_signal(), monitor_signal(), exit_signal("buy")])
    assert exit_block["block_reasons"] == ["exit_requires_sell_or_close_action"]


def test_close_normalizes_to_sell_and_profit_returns_to_balance_bucket() -> None:
    result = run_cycle(
        [evaluate_signal(), enter_signal(exit_price=1.2000), monitor_signal(),
         {**exit_signal(), "exit_price": 1.2500}],
        limits=limits(max_open_trades=1),
    )

    assert result["allowed"] is True
    assert result["cycle_reassessment_required"] is True
    assert result["ledger_records"][-1]["action"] == "sell"
    assert [record["fill_price"] for record in result["ledger_records"]] == [1.1002, 1.1012]
    assert [record["realized_pnl"] for record in result["ledger_records"]] == [0.0, 1.0]
    assert result["realized_pnl"] == 1.0
    assert result["final_cash"] == 1001.0
    assert result["realized_gain_bucket"] == 1.0
    assert result["final_portfolio_state"]["profit_bucket"] == 1.0
    assert result["open_positions"] == {}


def test_realized_loss_updates_loss_bucket_and_daily_loss_used() -> None:
    result = run_cycle([evaluate_signal(), enter_signal(), monitor_signal(), exit_signal("sell", 1.0992)])

    assert result["realized_pnl"] == -1.0
    assert result["final_cash"] == 999.0
    assert result["realized_loss_bucket"] == 1.0
    assert result["final_portfolio_state"]["loss_bucket"] == 1.0
    assert result["daily_loss_used"] == 1.0


def test_no_immediate_reentry_without_fresh_evaluate_phase() -> None:
    result = run_cycle([
        evaluate_signal(),
        enter_signal(),
        monitor_signal(),
        exit_signal(),
        enter_signal(),
    ])

    assert result["allowed"] is False
    assert result["block_reasons"] == ["cycle_phase_mismatch"]
    assert result["cycle_reassessment_required"] is True


def test_daily_loss_and_consecutive_loss_stops_block_next_evaluate() -> None:
    loss_cycle = [evaluate_signal(), enter_signal(), monitor_signal(), exit_signal("sell", 1.0992), evaluate_signal()]

    daily_stop = run_cycle(loss_cycle, limits=limits(daily_loss_limit=1.0))
    assert daily_stop["block_reasons"] == ["daily_loss_limit_hit"]

    consecutive_stop = run_cycle(loss_cycle, limits=limits(max_consecutive_losses=1))
    assert consecutive_stop["block_reasons"] == ["max_consecutive_losses_limit_hit"]


def test_session_ending_before_exit_preserves_open_position_as_incomplete() -> None:
    result = run_cycle([evaluate_signal(), enter_signal(), monitor_signal()])
    assert result["session_status"] == "incomplete"
    assert [record["action"] for record in result["ledger_records"]] == ["buy"]
    assert result["open_positions"]["EURUSD"]["units"] == 1000


def test_stop_uses_the_breaching_bid_after_a_price_above_the_stop() -> None:
    keep_open = {**monitor_signal(), "market": {"EURUSD": {"bid": 1.0993, "ask": 1.0995}}}
    stop = {**monitor_signal(), "market": {"EURUSD": {"bid": 1.0990, "ask": 1.0992}}}
    opening = [evaluate_signal(), enter_signal(stop_loss=1.0992)]
    still_open = run_cycle([*opening, keep_open])
    assert still_open["session_status"] == "incomplete"
    assert [fill["action"] for fill in still_open["ledger_records"]] == ["buy"]
    closed = run_cycle([*opening, keep_open, stop], limits=limits(max_open_trades=1))
    assert closed["session_status"] == "completed"
    assert closed["open_positions"] == {}
    entry, exit_fill = closed["ledger_records"]
    assert entry["stop_loss"] == 1.0992
    assert exit_fill["entry_paper_order_id"] == entry["paper_order_id"]
    assert exit_fill["close_reason"] == "stop_loss"
    assert exit_fill["fill_price"] == 1.0990
    assert closed["realized_pnl"] == -1.20


def test_stop_requires_a_quote_from_the_open_pairs_market_update() -> None:
    signals = [evaluate_signal(), enter_signal(stop_loss=1.0992)]
    for update in (
        monitor_signal(),
        {**monitor_signal(), "pair": "GBPUSD", "market": {"bid": 1.0990, "ask": 1.0992}},
        {"cycle_phase": "monitor", "market": {"bid": 1.0990, "ask": 1.0992}},
    ):
        result = run_cycle([*signals, update])
        assert result["block_reasons"] == ["missing_stop_monitor_bid"]
        assert len([step for step in result["session_steps"] if step["phase"] == "monitor"]) == 1
        assert [fill["action"] for fill in result["ledger_records"]] == ["buy"]
        assert result["open_positions"]["EURUSD"]["units"] == 1000

    labeled = {"cycle_phase": "monitor", "market": {"EURUSD": {"bid": 1.0990, "ask": 1.0992}}}
    assert run_cycle([*signals, labeled])["open_positions"] == {}


def test_stop_at_or_above_the_entry_bid_refuses_to_open() -> None:
    result = run_cycle([evaluate_signal(), enter_signal(stop_loss=1.1000)])
    assert result["block_reasons"] == ["stop_loss_must_be_below_entry_bid"]
    assert result["ledger_records"] == []


def test_strict_exit_refuses_other_pairs_and_oversized_closes() -> None:
    for invalid_exit in (
        {**exit_signal(), "pair": "GBPUSD"},
        {**exit_signal(), "position_size_units": 1001},
    ):
        result = run_cycle([evaluate_signal(), enter_signal(), monitor_signal(), invalid_exit])
        assert result["block_reasons"] == ["exit_must_match_open_long_position"]
        assert [record["action"] for record in result["ledger_records"]] == ["buy"]
        assert result["open_positions"]["EURUSD"]["units"] == 1000


def test_exit_cannot_close_a_position_left_from_another_trade() -> None:
    result = run_cycle(
        [evaluate_signal(), enter_signal(), monitor_signal(), {**exit_signal(), "pair": "GBPUSD"}],
        account_snapshot={"cash_balance": 1000, "open_positions": {"GBPUSD": {
            "units": 1000, "average_entry_price": 1.25,
        }}},
        market={**market(), "GBPUSD": {"bid": 1.2499, "ask": 1.2501}},
        limits=limits(max_open_trades=2),
    )
    assert result["block_reasons"] == ["exit_must_match_open_long_position"]
    assert set(result["open_positions"]) == {"EURUSD", "GBPUSD"}
    assert [fill["action"] for fill in result["ledger_records"]] == ["buy"]


def test_strict_entry_cannot_add_to_an_existing_position_in_the_same_pair() -> None:
    result = run_cycle(
        [evaluate_signal(), enter_signal()],
        account_snapshot={"cash_balance": 1000, "open_positions": {"EURUSD": {
            "units": 1000, "average_entry_price": 1.10,
        }}},
        limits=limits(max_open_trades=2),
    )
    assert result["block_reasons"] == ["enter_pair_already_open"]
    assert result["open_positions"]["EURUSD"]["units"] == 1000
    assert result["ledger_records"] == []


def test_entry_leaves_room_for_the_close_under_the_daily_fill_limit() -> None:
    signals = [evaluate_signal(), enter_signal(), monitor_signal(), exit_signal()]
    blocked = run_cycle(signals, limits=limits(max_trades_per_day=1))
    assert blocked["block_reasons"] == ["max_trades_limit_hit"]
    assert blocked["ledger_records"] == []
    completed = run_cycle(signals, limits=limits(max_trades_per_day=2))
    assert completed["session_status"] == "completed"
    assert [fill["action"] for fill in completed["ledger_records"]] == ["buy", "sell"]


def test_daily_fill_allowance_includes_fills_from_the_account_snapshot() -> None:
    signals = [evaluate_signal(), enter_signal(), monitor_signal(), exit_signal()]
    account = {"cash_balance": 1000, "trades_today": 1}
    blocked = run_cycle(signals, account_snapshot=account, limits=limits(max_trades_per_day=2))
    assert blocked["block_reasons"] == ["max_trades_limit_hit"]
    assert blocked["ledger_records"] == []
    completed = run_cycle(signals, account_snapshot=account, limits=limits(max_trades_per_day=3))
    assert completed["session_status"] == "completed"
    state = completed["final_portfolio_state"]
    assert state["trade_count"] == 2
    assert state["trades_today"] == 3
    assert state["next_trade_allowed"] is False


def test_alternate_daily_limit_still_reserves_a_closing_fill() -> None:
    signals = [evaluate_signal(), enter_signal(), monitor_signal(), exit_signal()]
    alternate = limits(max_trades=1)
    del alternate["max_trades_per_day"]
    blocked = run_cycle(signals, limits=alternate)
    assert blocked["block_reasons"] == ["max_trades_limit_hit"]
    assert blocked["ledger_records"] == []
    preferred = run_cycle(signals, limits={**alternate, "max_trades_per_day": 2})
    assert preferred["session_status"] == "completed"
    assert [fill["action"] for fill in preferred["ledger_records"]] == ["buy", "sell"]


def test_usdjpy_close_converts_yen_to_dollars_and_links_the_entry() -> None:
    evaluation = {**evaluate_signal(), "ranked_pairs": [{
        "pair": "USDJPY", "rank": 1, "proposed_allocation_percent": 0.5,
    }]}
    close = {**exit_signal(), "market": {"USDJPY": {"bid": 155.12, "ask": 155.14}}}
    result = run_cycle(
        [{**step, "pair": "USDJPY"} for step in [evaluation, enter_signal(), monitor_signal(), close]],
        market={"USDJPY": {"bid": 155, "ask": 155.02}},
    )
    assert result["realized_pnl"] == 0.64
    assert result["final_cash"] == 1000.64
    entry, exit_fill = result["ledger_records"]
    assert exit_fill["entry_paper_order_id"] == entry["paper_order_id"]


def test_usdjpy_invalid_exit_fill_leaves_the_trade_open() -> None:
    evaluation = {**evaluate_signal(), "ranked_pairs": [{
        "pair": "USDJPY", "rank": 1, "proposed_allocation_percent": 0.5,
    }]}
    for bid, ask in ((0.0, 0.01), ("NaN", 155.14), ("Infinity", 155.14)):
        close = {**exit_signal(), "market": {"USDJPY": {"bid": bid, "ask": ask}}}
        result = run_cycle(
            [{**step, "pair": "USDJPY"} for step in [evaluation, enter_signal(), monitor_signal(), close]],
            market={"USDJPY": {"bid": 155, "ask": 155.02}},
        )
        assert result["session_status"] == "stopped_blocked"
        assert result["block_reasons"] == ["missing_fill_price"]
        assert result["open_positions"]["USDJPY"]["units"] == 1000
        assert [fill["action"] for fill in result["ledger_records"]] == ["buy"]
        assert result["final_cash"] == 1000
        assert result["realized_pnl"] == 0.0


def test_close_flag_alone_cannot_bypass_the_open_trade_limit() -> None:
    risk = load_module().evaluate_risk_controls(
        {"pair": "EURUSD", "action": "sell", "position_size_units": 1000, "risk_percent": 0.5},
        {"cash_balance": 1000, "open_positions_count": 1},
        limits(max_open_trades=1),
        verified_paper_close=True,
    )
    assert risk["blocked_reason"] == "max_open_trades_limit_hit"


def test_max_open_trade_count_blocks_next_trade_evaluation() -> None:
    result = run_cycle(
        [evaluate_signal()],
        account_snapshot={
            "cash_balance": 1000.0,
            "starting_balance": 1000.0,
            "open_positions": {"EURUSD": {"units": 1000, "average_entry_price": 1.1}},
        },
        limits=limits(max_open_trades=1),
    )

    assert result["allowed"] is False
    assert result["block_reasons"] == ["max_open_trades_limit_hit"]


def test_martingale_revenge_and_unapproved_compounding_are_blocked() -> None:
    martingale = run_cycle([evaluate_signal(), enter_signal(is_martingale=True)])
    assert martingale["block_reasons"] == ["forbidden_sizing_model"]

    revenge = run_cycle([evaluate_signal(), enter_signal(is_revenge=True)])
    assert revenge["block_reasons"] == ["forbidden_sizing_model"]

    compounding = run_cycle(
        [evaluate_signal(), enter_signal(units=2000)],
        account_snapshot={"cash_balance": 1000.0, "starting_balance": 1000.0, "previous_position_size_units": 1000},
    )
    assert compounding["block_reasons"] == ["forbidden_compounding_growth"]

    approved = run_cycle(
        [evaluate_signal(), enter_signal(units=2000, owner_approved_compounding=True)],
        account_snapshot={"cash_balance": 1000.0, "starting_balance": 1000.0, "previous_position_size_units": 1000},
    )
    assert approved["allowed"] is True
    assert approved["block_reasons"] == []


def test_profit_cycle_sources_have_no_forbidden_runtime_tokens() -> None:
    for path in (MODULE_PATH, RISK_PATH, PORTFOLIO_PATH):
        source = path.read_text(encoding="utf-8").lower()
        for token in (
            "requests",
            "socket",
            "urllib",
            "subprocess",
            "os.environ",
            "broker_sdk",
            "schedule.every",
            "start-process",
        ):
            assert token not in source
