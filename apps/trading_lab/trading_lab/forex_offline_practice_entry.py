"""One invented-price strategy decision and one local simulated Forex trade."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from math import isfinite
import os
from pathlib import Path
import re
from sqlite3 import DatabaseError
from stat import S_ISREG

from automation.forex_engine import journal as journal_clock
from automation.forex_engine.config import ForexEngineConfig
from automation.forex_engine.durable_journal import DurableJournal
from automation.forex_engine.journal import JournalWriter
from automation.forex_engine.models import Direction, EngineMode, PaperTrade, TradeOutcome, TradeStatus
from automation.forex_engine.multi_trade_queue import build_multi_trade_queue
from automation.forex_engine.paper_execution import PaperExecutionEngine
from automation.forex_engine.strategy_candidates import generate_strategy_candidates

from .forex_paper_session_controller import run_paper_session


FIXTURE_ID = "forex-synthetic-breakout-signal-20261211-r1"
SYMBOL = "EURUSD"
STARTING_BALANCE = 500.0
PRACTICE_UNITS = 500
SPREAD = 0.0002
AUTOMATIC_STOP = "automatic_stop"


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


def _simulated_cycle(signal: dict, *, automatic_stop: bool = False) -> tuple[list[dict], dict, dict]:
    entry_price = signal["entry_price"]
    close_price = signal["take_profit"]
    risk_percent = signal["risk_percent"]
    entry_market = {SYMBOL: {"bid": round(entry_price - SPREAD, 5), "ask": entry_price}}
    _check_prices(entry_market[SYMBOL], ("bid", "ask"), "Practice entry quote")
    if signal["stop_loss"] >= entry_market[SYMBOL]["bid"]:
        raise InvalidPracticePrice("The practice stop must be below the entry bid.")
    if close_price <= entry_price:
        raise InvalidPracticePrice("The practice target must be above the entry price.")
    exit_bid = round(signal["stop_loss"] - SPREAD, 5) if automatic_stop else close_price
    exit_market = {SYMBOL: {"bid": exit_bid, "ask": round(exit_bid + SPREAD, 5)}}
    _check_prices(exit_market[SYMBOL], ("bid", "ask"), "Practice exit quote")
    if automatic_stop and exit_bid >= signal["stop_loss"]:
        raise InvalidPracticePrice("The automatic-stop test price must be below the stop.")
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
    ]
    if automatic_stop:
        # Send a price update, leaving the existing controller to decide to close.
        phases.append({"pair": SYMBOL, "cycle_phase": "monitor", "action": "hold", "market": exit_market})
    else:
        phases.append({"pair": SYMBOL, "cycle_phase": "exit", "action": "close", "position_size_units": PRACTICE_UNITS,
                       "risk_percent": risk_percent, "market": exit_market})
    limits = {"max_position_size_units": PRACTICE_UNITS, "max_risk_percent": risk_percent,
              "daily_loss_limit": 10, "max_trades_per_day": 2, "max_open_trades": 1}
    return phases, entry_market, limits


def _closed_once(result: dict) -> bool:
    if (result.get("allowed") is not True or not _controller_is_offline(result)
            or result.get("session_status") != "completed" or result.get("open_positions") != {}
            or result.get("trades_accepted") != 2 or result.get("final_portfolio_state", {}).get("trades_today") != 2):
        return False
    records = result.get("ledger_records", [])
    if len(records) != 2:
        return False
    buy, sell = records
    if not _practice_fill(buy, "buy") or not _linked_close(buy, sell):
        return False
    total_pnl, cash = result.get("realized_pnl"), result.get("final_cash")
    return (_finite_number(total_pnl) and _finite_number(cash) and total_pnl == sell["realized_pnl"]
            and cash == round(STARTING_BALANCE + total_pnl, 2))


def _practice_fill(record: dict, action: str) -> bool:
    price, order_id = record.get("fill_price"), record.get("paper_order_id")
    return (record.get("allowed") is True and record.get("action") == action and record.get("pair") == SYMBOL
            and record.get("filled_units") == PRACTICE_UNITS and _finite_number(price) and price > 0
            and isinstance(order_id, str) and bool(order_id))


def _linked_close(buy: dict, sell: dict) -> bool:
    return (_practice_fill(sell, "sell") and buy["paper_order_id"] != sell["paper_order_id"]
            and sell.get("entry_paper_order_id") == buy["paper_order_id"]
            and _finite_number(sell.get("realized_pnl")))


def _automatic_stop_verified(result: dict, phases: list[dict]) -> bool:
    buy, sell = result["ledger_records"]
    above_index, crossed_index = len(phases) - 2, len(phases) - 1
    crossing_bid = phases[crossed_index]["market"][SYMBOL]["bid"]
    expected_loss = (Decimal(str(crossing_bid)) - Decimal(str(buy["fill_price"]))) * PRACTICE_UNITS
    steps = result.get("session_steps", [])
    stayed_open = any(step.get("index") == above_index and step.get("phase") == "monitor" and step.get("status") == "passed"
                      and step.get("open_positions", {}).get(SYMBOL, {}).get("units") == PRACTICE_UNITS
                      and step.get("open_positions", {}).get(SYMBOL, {}).get("average_entry_price") == buy["fill_price"]
                      for step in steps)
    stopped = any(step.get("index") == crossed_index and step.get("phase") == "exit"
                  and step.get("ledger_record") == sell for step in steps)
    return (stayed_open and stopped and sell.get("close_reason") == "stop_loss" and sell["fill_price"] == crossing_bid
            and expected_loss < 0 and sell["realized_pnl"] == float(expected_loss.quantize(Decimal("0.01"))))


def _controller_is_offline(result: dict) -> bool:
    return result.get("paper_only") is True and all(result.get("safety", {}).get(key) is False
                                                     for key in ("broker", "live_trading", "network_access", "real_orders"))


def _save_trade_journal(job: Path, receipt: dict) -> None:
    result = receipt["trade_result"]
    records = result.get("ledger_records", [])
    if not _controller_is_offline(result) or not records:
        return

    buy = records[0]
    if not _practice_fill(buy, "buy"):
        raise ValueError("The practice opening record does not match the approved trade.")
    signal = receipt["strategy_signal"]
    entry_price = buy["fill_price"]
    risk_amount = (entry_price - signal["stop_loss"]) * PRACTICE_UNITS
    if risk_amount <= 0 or not _finite_number(risk_amount):
        raise ValueError("The saved practice opening fill does not have a stop below it.")
    opened_at = journal_clock.utc_now_iso()
    metadata = {"job_id": job.name, "candidate_id": signal["candidate_id"]}
    if len(records) == 2 and _linked_close(buy, records[1]):
        # The controller already filled both orders. Protect the known close in
        # the same durable save as the open, before writing the separate close row.
        metadata["accepted_exit"] = {"fill": records[1], "accepted_at": opened_at}
    trade = PaperTrade(trade_id=buy["paper_order_id"], mode=EngineMode.PAPER_ONLY, symbol=SYMBOL,
                       timeframe="1m", direction=Direction.BUY, entry_price=entry_price,
                       stop_loss=signal["stop_loss"], take_profit=signal["take_profit"],
                       position_size_units=PRACTICE_UNITS, risk_amount_usd=risk_amount,
                       confidence_score=signal["score"], opened_at=opened_at, metadata=metadata)
    writer = JournalWriter(job / "journal")
    with writer.recovery_session():
        writer.write_trade_opened(trade, request_id=job.name, timestamp=opened_at)
        if len(records) > 1:
            if "accepted_exit" not in metadata:
                raise ValueError("The saved practice close does not match its opening record.")
            closing_time = _ordered_practice_time(opened_at, journal_clock.utc_now_iso())
            writer.write_trade_closed(replace(_accepted_close(trade), closed_at=closing_time), timestamp=closing_time)


def _accepted_close(trade: PaperTrade) -> PaperTrade:
    saved = trade.metadata["accepted_exit"]
    sell = saved.get("fill") if isinstance(saved, dict) else None
    if not isinstance(sell, dict) or not _linked_close({"paper_order_id": trade.trade_id}, sell):
        raise ValueError("The saved practice close does not match its opening record.")
    pnl = sell["realized_pnl"]
    outcome = TradeOutcome.WIN if pnl > 0 else TradeOutcome.LOSS if pnl < 0 else TradeOutcome.BREAKEVEN
    return replace(trade, status=TradeStatus.CLOSED, exit_price=sell["fill_price"], closed_at=saved.get("accepted_at"),
                   pnl_usd=pnl, outcome=outcome, metadata={**trade.metadata, "exit_paper_order_id": sell["paper_order_id"]})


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
    phases, entry_market, limits = _simulated_cycle(signal, automatic_stop=receipt.get("scenario") == AUTOMATIC_STOP)
    receipt["trade_inputs"] = {"phases": phases, "entry_market": entry_market, "limits": limits,
                              "assessment_scores_are_fixture_inputs": True}
    return phases, entry_market, limits


def _execute(receipt: dict, phases: list[dict], entry_market: dict, limits: dict) -> None:
    result = run_paper_session(phases, account_snapshot={"cash_balance": STARTING_BALANCE,
                                                        "starting_balance": STARTING_BALANCE},
                               limits=limits, market=entry_market, config={"slippage_pips": 0.0, "max_spread_pips": 3.0})
    receipt["trade_result"] = result
    if _closed_once(result):
        if receipt.get("scenario") == AUTOMATIC_STOP and not _automatic_stop_verified(result, phases):
            receipt["block_reason"] = "automatic_stop_was_not_proved"
            return
        receipt["status"] = "completed"
        receipt["completed_trades"] = 1
    else:
        receipt["block_reason"] = "practice_trade_did_not_close_once"


def _record_failure(receipt: dict, error: Exception) -> None:
    receipt["status"] = "blocked"
    receipt["block_reason"] = "practice_run_failed"
    receipt["error"] = {"type": type(error).__name__, "message": str(error)}


def _job_path(job_id: str, output_dir: Path) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}", job_id):
        raise ValueError("Use a job ID of 1 to 64 letters, digits or hyphens, starting with a letter or digit.")
    root = output_dir.resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError(f"The practice output location is not a folder: {root}")
    return root / job_id


def run_offline_practice(*, job_id: str, output_dir: Path, automatic_stop: bool = False) -> tuple[Path, str]:
    job = _job_path(job_id, output_dir)
    if job.exists():
        raise FileExistsError(f"Forex practice job ID already used: {job_id}.")
    result_path = job / "result.json"
    header = {"schema": "AIOS_FOREX_OFFLINE_PRACTICE.v1", "job_id": job_id, "status": "blocked",
              "mode": "PAPER_ONLY", "entry_point": "aios.py forex-practice", "fixture_id": FIXTURE_ID,
              "input_source": "BUILT_IN_INVENTED_PRICES"}
    if automatic_stop:
        header["scenario"] = AUTOMATIC_STOP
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
    else:
        if "trade_result" in receipt:
            try:
                _save_trade_journal(job, receipt)
            except Exception as error:
                receipt.pop("completed_trades", None)
                _record_failure(receipt, error)
                result_json = json.dumps(receipt, allow_nan=False, indent=2)

    draft = job / ".result.tmp"
    with draft.open("x", encoding="utf-8", newline="\n") as output:
        output.write(result_json + "\n")
        output.flush()
        os.fsync(output.fileno())
    os.replace(draft, result_path)
    return result_path, receipt["status"]


def reopen_offline_practice(*, job_id: str, output_dir: Path) -> dict:
    job = _job_path(job_id, output_dir)
    journal = job / "journal"
    if not journal.is_dir() or job.resolve() != job or journal.resolve() != journal:
        raise FileNotFoundError("No local recovery journal was saved for this practice job.")
    result_path = job / "result.json"
    for path in (result_path, *journal.iterdir()):
        _refuse_linked_recovery_file(path)
    store = DurableJournal(journal)
    if not any(path.is_file() for path in (store.marker, store.path, store.backup)):
        raise FileNotFoundError("No recovery database was saved for this practice job.")

    saved_bytes = result_path.read_bytes() if result_path.is_file() else None
    saved_result = json.loads(saved_bytes) if saved_bytes is not None else None
    _check_saved_numbers(saved_result)
    if saved_result is not None and (not isinstance(saved_result, dict) or saved_result.get("job_id") != job_id
                                     or saved_result.get("mode") != "PAPER_ONLY"):
        raise ValueError("The saved result does not belong to this practice job.")

    writer = JournalWriter(journal)
    config = ForexEngineConfig(starting_balance_usd=STARTING_BALANCE)
    try:
        with PaperExecutionEngine.restartable(config, risk_engine=None, journal_writer=writer) as engine:
            rows = _practice_rows(writer, job_id)
            if not _finish_accepted_close(writer, engine, rows):
                return _recovered_snapshot(writer, engine, rows, result_path, saved_bytes, saved_result)
        # Replay from disk after finishing the acknowledged result. Never submit
        # or close an order through either simulator during recovery.
        with PaperExecutionEngine.restartable(config, risk_engine=None, journal_writer=writer) as engine:
            return _recovered_snapshot(writer, engine, _practice_rows(writer, job_id), result_path, saved_bytes, saved_result)
    except DatabaseError as error:
        raise ValueError("The practice journal database could not be read safely.") from error


def _practice_rows(writer: JournalWriter, job_id: str) -> list[dict]:
    rows = list(writer.trade_events())
    _check_saved_numbers(rows)
    if not rows or any(row["payload"].get("metadata", {}).get("job_id") != job_id for row in rows):
        raise ValueError("No acknowledged records for this practice job were found.")
    return rows


def _finish_accepted_close(writer: JournalWriter, engine: PaperExecutionEngine, rows: list[dict]) -> bool:
    if len(engine.open_trades) != 1 or engine.closed_trades:
        return False
    trade = engine.open_trades[0]
    if "accepted_exit" not in trade.metadata:
        return False
    if trade.symbol != SYMBOL or trade.direction != Direction.BUY or trade.position_size_units != PRACTICE_UNITS:
        raise ValueError("The saved practice open does not match the accepted close.")
    closing = _accepted_close(trade)
    opened = next(row for row in rows if row["event_type"] == "paper_trade_opened"
                  and row["payload"]["trade_id"] == trade.trade_id)
    closing_time = _ordered_practice_time(closing.closed_at, trade.opened_at, opened["timestamp"])
    writer.write_trade_closed(replace(closing, closed_at=closing_time), timestamp=closing_time)
    return True


def _ordered_practice_time(*saved_times: str) -> str:
    try:
        times = [datetime.fromisoformat(stamp) for stamp in saved_times]
        if any(stamp.utcoffset() is None for stamp in times):
            raise ValueError("A practice trade timestamp needs a time zone.")
    except (TypeError, ValueError) as error:
        raise ValueError("The saved practice trade has an invalid timestamp.") from error
    return max(times).isoformat()


def _recovered_snapshot(writer, engine, rows, result_path, saved_bytes, saved_result) -> dict:
    events = [row["payload"] for row in rows]
    exits = {row["trade_id"]: row["metadata"].get("exit_paper_order_id")
             for row in events if row["status"] == TradeStatus.CLOSED}
    if any(not isinstance(order_id, str) or not order_id for order_id in exits.values()):
        raise ValueError("A saved close is missing its practice order ID.")
    closed = [{**asdict(trade), "exit_paper_order_id": exits[trade.trade_id]} for trade in engine.closed_trades]
    if saved_result is not None and saved_result.get("status") == "completed":
        _verify_completed_result(saved_result.get("trade_result", {}), engine, closed)
    return {"status": "recovered", "job_id": result_path.parent.name, "mode": "PAPER_ONLY",
            "result_path": str(result_path) if saved_bytes is not None else None,
            "result_sha256": sha256(saved_bytes).hexdigest() if saved_bytes is not None else None,
            "saved_result": saved_result, "daily_order_count": engine.daily_fill_count,
            "daily_trade_count": engine.daily_trade_count,
            "job_order_count": len(engine.open_trades) + 2 * len(closed),
            "balance": engine.current_balance_usd, "open_trades": [asdict(trade) for trade in engine.open_trades],
            "closed_trades": closed,
            "journal_sha256": {path.name: sha256(path.read_bytes()).hexdigest()
                               for path in sorted(writer.journal_dir.glob("forex_paper_journal_*.jsonl"))}}


def _check_saved_numbers(value) -> None:
    try:
        json.dumps(value, allow_nan=False)
    except ValueError as error:
        raise ValueError("The saved practice data contains a non-finite number.") from error


def _refuse_linked_recovery_file(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"Recovery refused a linked file: {path.name}")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if S_ISREG(info.st_mode) and info.st_nlink > 1:
        raise ValueError(f"Recovery refused a linked file: {path.name}")


def _verify_completed_result(result: dict, engine: PaperExecutionEngine, closed: list[dict]) -> None:
    if not _closed_once(result) or len(closed) != 1 or engine.open_trades:
        raise ValueError("The saved practice result does not match the recovered trade.")
    trade = closed[0]
    buy, sell = result["ledger_records"]
    if (trade["trade_id"] != buy["paper_order_id"] or trade["entry_price"] != buy["fill_price"]
            or trade["exit_paper_order_id"] != sell["paper_order_id"] or trade["exit_price"] != sell["fill_price"]
            or trade["pnl_usd"] != sell["realized_pnl"] or result["final_cash"] != engine.current_balance_usd):
        raise ValueError("The saved practice result does not match the recovered trade.")
