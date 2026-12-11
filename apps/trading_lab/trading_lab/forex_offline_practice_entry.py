"""One invented-price strategy decision and one local simulated Forex trade."""

from __future__ import annotations

import json
from math import isfinite
import os
from pathlib import Path
import re

from automation.forex_engine.multi_trade_queue import build_multi_trade_queue
from automation.forex_engine.strategy_candidates import generate_strategy_candidates

from .forex_paper_session_controller import run_paper_session


FIXTURE_ID = "forex-synthetic-breakout-signal-20261211-r1"
SYMBOL = "EURUSD"
STARTING_BALANCE = 500.0
PRACTICE_UNITS = 500
SPREAD = 0.0002


class InvalidPracticePrice(ValueError):
    """The inputs cannot be used for an offline practice job."""


def _finite_number(value) -> bool:
    try:
        return type(value) in (int, float) and isfinite(value)
    except OverflowError:
        return False


def _check_prices(quote: dict, fields: tuple[str, ...], source: str) -> None:
    for field in fields:
        price = quote.get(field)
        if not _finite_number(price) or price <= 0:
            raise InvalidPracticePrice(f"{source} {field} must be a finite positive price.")


def _invented_market() -> dict:
    # The exact breakout input saved in the independently isolated signal check.
    timestamp = 1770000100
    return {
        "source_mode": "paper", "paper_only": True, "pair": SYMBOL, "timestamp": timestamp,
        "bid": 1.1010, "ask": 1.1012, "spread_pips": 2.0,
        "candles": [
            {"open": 1.1010, "high": 1.1036 if index == 5 else 1.1015, "low": 1.1005,
             "close": 1.1035 if index == 5 else 1.1010, "timestamp": timestamp - (6 - index) * 60}
            for index in range(6)
        ],
    }


def _simulated_cycle(signal: dict) -> tuple[list[dict], dict, dict]:
    entry_price = signal["entry_price"]
    close_price = signal["take_profit"]
    risk_percent = signal["risk_percent"]
    entry_market = {SYMBOL: {"bid": round(entry_price - SPREAD, 5), "ask": entry_price}}
    exit_market = {SYMBOL: {"bid": close_price, "ask": round(close_price + SPREAD, 5)}}
    _check_prices(entry_market[SYMBOL], ("bid", "ask"), "Practice entry quote")
    _check_prices(exit_market[SYMBOL], ("bid", "ask"), "Practice exit quote")
    if signal["stop_loss"] >= entry_market[SYMBOL]["bid"]:
        raise InvalidPracticePrice("The practice stop must be below the entry bid.")
    if close_price <= entry_price:
        raise InvalidPracticePrice("The practice target must be above the entry price.")
    # The other assessment scores are invented fixture inputs required by Trading Lab.
    evaluation = {
        "pair": SYMBOL, "cycle_phase": "evaluate",
        "ranked_pairs": [{"pair": SYMBOL, "rank": 1, "proposed_allocation_percent": 0.5}],
        "confidence_score": signal["score"], "spread_score": 92, "volatility_score": 76,
        "liquidity_score": 88, "expectancy_score": 79, "drawdown_score": 91, "risk_adjusted_score": 81,
    }
    phases = [
        evaluation,
        {"pair": SYMBOL, "cycle_phase": "enter", "action": "buy", "position_size_units": PRACTICE_UNITS,
         "risk_percent": risk_percent, "stop_loss": signal["stop_loss"]},
        {"pair": SYMBOL, "cycle_phase": "monitor", "action": "hold", "market": entry_market},
        {"pair": SYMBOL, "cycle_phase": "exit", "action": "close", "position_size_units": PRACTICE_UNITS,
         "risk_percent": risk_percent, "market": exit_market},
    ]
    limits = {"max_position_size_units": PRACTICE_UNITS, "max_risk_percent": risk_percent,
              "daily_loss_limit": 10, "max_trades_per_day": 2, "max_open_trades": 1}
    return phases, entry_market, limits


def _closed_once(result: dict) -> bool:
    if (result.get("allowed") is not True or result.get("paper_only") is not True
            or result.get("session_status") != "completed" or result.get("open_positions") != {}
            or result.get("trades_accepted") != 2 or result.get("final_portfolio_state", {}).get("trades_today") != 2
            or any(result.get("safety", {}).get(key) is not False
                   for key in ("broker", "live_trading", "network_access", "real_orders"))):
        return False
    records = result.get("ledger_records", [])
    if len(records) != 2 or any(row.get("allowed") is not True for row in records):
        return False
    buy, sell = records
    buy_price, sell_price = buy.get("fill_price"), sell.get("fill_price")
    sell_pnl, total_pnl, cash = sell.get("realized_pnl"), result.get("realized_pnl"), result.get("final_cash")
    if not all(_finite_number(value) for value in (buy_price, sell_price, sell_pnl, total_pnl, cash)):
        return False
    return (buy.get("action") == "buy" and sell.get("action") == "sell"
            and buy.get("pair") == sell.get("pair") == SYMBOL
            and buy_price > 0 and sell_price > 0
            and buy.get("filled_units") == sell.get("filled_units") == PRACTICE_UNITS
            and bool(buy.get("paper_order_id")) and bool(sell.get("paper_order_id"))
            and buy["paper_order_id"] != sell["paper_order_id"]
            and sell.get("entry_paper_order_id") == buy["paper_order_id"]
            and total_pnl == sell_pnl
            and cash == round(STARTING_BALANCE + sell_pnl, 2))


def _prepare(receipt: dict) -> tuple[list[dict], dict, dict] | None:
    market = _invented_market()
    _check_prices(market, ("bid", "ask"), "Built-in quote")
    for candle in market["candles"]:
        _check_prices(candle, ("open", "high", "low", "close"), "Built-in candle")
    receipt["strategy_input"] = market
    inputs = generate_strategy_candidates(market, strategies=["breakout"], now_timestamp=market["timestamp"])
    generated = inputs.get("candidates", [])
    if inputs.get("allowed") is not True or len(generated) != 1:
        receipt["block_reason"] = "expected_one_practice_signal"
        receipt["signal_found"] = False
        return None
    signal_price_fields = ("entry_price", "stop_loss", "take_profit")
    _check_prices(generated[0], signal_price_fields, "Generated practice signal")
    matches = build_multi_trade_queue(inputs, limits={"max_open_trades": 1, "max_selected_trades": 1},
                                     now_timestamp=market["timestamp"])
    signals = matches.get("selected_candidates", [])
    if matches.get("allowed") is not True or len(signals) != 1:
        receipt["block_reason"] = "practice_signal_not_selected"
        receipt["signal_found"] = False
        return None
    signal = signals[0]
    receipt["strategy_signal"] = signal
    receipt["signal_found"] = True
    if (signal.get("pair") != SYMBOL or signal.get("direction") != "buy" or signal.get("paper_only") is not True
            or not signal.get("candidate_id") or signal["candidate_id"] != generated[0].get("candidate_id")):
        receipt["block_reason"] = "unexpected_practice_signal"
        return None

    _check_prices(signal, signal_price_fields, "Selected practice signal")
    phases, entry_market, limits = _simulated_cycle(signal)
    receipt["trade_inputs"] = {"phases": phases, "entry_market": entry_market, "limits": limits,
                              "assessment_scores_are_fixture_inputs": True}
    return phases, entry_market, limits


def _execute(receipt: dict, phases: list[dict], entry_market: dict, limits: dict) -> None:
    result = run_paper_session(phases, account_snapshot={"cash_balance": STARTING_BALANCE,
                                                        "starting_balance": STARTING_BALANCE},
                               limits=limits, market=entry_market, config={"slippage_pips": 0.0, "max_spread_pips": 3.0})
    receipt["trade_result"] = result
    if _closed_once(result):
        receipt["status"] = "completed"
        receipt["completed_trades"] = 1
    else:
        receipt["block_reason"] = "practice_trade_did_not_close_once"


def _record_failure(receipt: dict, error: Exception) -> None:
    receipt["status"] = "blocked"
    receipt["block_reason"] = "practice_run_failed"
    receipt["error"] = {"type": type(error).__name__, "message": str(error)}


def run_offline_practice(*, job_id: str, output_dir: Path) -> tuple[Path, str]:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}", job_id):
        raise ValueError("Use a job ID of 1 to 64 letters, digits or hyphens, starting with a letter or digit.")
    root = output_dir.resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError(f"The practice output location is not a folder: {root}")
    job = root / job_id
    if job.exists():
        raise FileExistsError(f"Forex practice job ID already used: {job_id}.")
    result_path = job / "result.json"
    header = {"schema": "AIOS_FOREX_OFFLINE_PRACTICE.v1", "job_id": job_id, "status": "blocked",
              "mode": "PAPER_ONLY", "entry_point": "aios.py forex-practice", "fixture_id": FIXTURE_ID,
              "input_source": "BUILT_IN_INVENTED_PRICES"}
    receipt = dict(header)
    prepared = None
    try:
        prepared = _prepare(receipt)
    except InvalidPracticePrice:
        raise
    except Exception as error:
        _record_failure(receipt, error)

    # Only the process that reserves this ID may send a trade to the controller.
    job.mkdir(exist_ok=False)
    if prepared is not None:
        try:
            _execute(receipt, *prepared)
        except Exception as error:
            _record_failure(receipt, error)

    try:
        result_json = json.dumps(receipt, allow_nan=False, indent=2)
    except (TypeError, ValueError):
        receipt = {**header, "block_reason": "practice_result_is_not_valid_json"}
        result_json = json.dumps(receipt, indent=2)

    draft = job / ".result.tmp"
    with draft.open("x", encoding="utf-8", newline="\n") as output:
        output.write(result_json + "\n")
        output.flush()
        os.fsync(output.fileno())
    os.replace(draft, result_path)
    return result_path, receipt["status"]
