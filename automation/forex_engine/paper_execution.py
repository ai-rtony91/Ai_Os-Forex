"""PAPER_ONLY execution simulation for the AI_OS Forex Engine v1 scaffold."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from math import isfinite
from uuid import uuid4

from automation.forex_engine.models import Direction, EngineMode, PaperTrade, TradeOutcome, TradeStatus, utc_now_iso
from automation.forex_engine.signals import validate_signal


def _utc_day(timestamp):
    moment = datetime.fromisoformat(timestamp)
    if moment.tzinfo is None:
        raise ValueError("PAPER_ONLY journal timestamp needs a time zone.")
    return moment.astimezone(timezone.utc).date()


def _trade_terms(trade):
    return (trade.symbol, trade.timeframe, trade.direction, trade.entry_price, trade.stop_loss, trade.take_profit)


class PaperExecutionEngine:
    def __init__(self, config, risk_engine, journal_writer=None):
        self.config = config
        self.risk_engine = risk_engine
        self.journal_writer = journal_writer
        self.current_balance_usd = config.starting_balance_usd
        self.open_trades = []
        self.closed_trades = []
        self._request_trades = {}
        self._daily_totals = {}
        self._recovery_session = None

    @classmethod
    @contextmanager
    def restartable(cls, config, risk_engine, journal_writer):
        """Open a dedicated journal, recover its trades, and hold its writer lock."""
        if config.mode != EngineMode.PAPER_ONLY:
            raise ValueError("Restartable execution requires PAPER_ONLY mode.")
        with journal_writer.recovery_session():
            engine = cls(config, risk_engine, journal_writer)
            engine._recovery_session = True
            try:
                engine._restore_journal()
                journal_writer.keep_verified_views()
                yield engine
            finally:
                engine._recovery_session = False

    @property
    def daily_trade_count(self):
        return self._today_totals()[0]

    @property
    def daily_fill_count(self):
        opened, closed, _ = self._today_totals()
        return opened + closed

    def _today_totals(self):
        return self._daily_totals.get(_utc_day(utc_now_iso()), (0, 0, 0.0))

    def _record_fill(self, event_type, timestamp, pnl=0.0):
        day = _utc_day(timestamp)
        opened, closed, total_pnl = self._daily_totals.get(day, (0, 0, 0.0))
        if event_type == "paper_trade_opened":
            opened += 1
        else:
            closed += 1
        self._daily_totals[day] = (opened, closed, round(total_pnl + pnl, 2))

    def _restore_journal(self):
        open_by_id = {}
        saved_by_event = {}
        for record in self.journal_writer.trade_events():
            try:
                event_type = record["event_type"]
                timestamp = record["timestamp"]
                payload = record["payload"]
                trade_id = payload["trade_id"]
                if (not isinstance(trade_id, str) or not trade_id
                        or record["mode"] != EngineMode.PAPER_ONLY
                        or payload.get("mode", EngineMode.PAPER_ONLY) != EngineMode.PAPER_ONLY):
                    raise ValueError("Invalid PAPER_ONLY trade identity.")
                event_key = (trade_id, event_type)
                previous = saved_by_event.get(event_key)
                if previous is not None:
                    if previous != record:
                        raise ValueError(f"Conflicting saved trade event for {trade_id}.")
                    continue
                saved_by_event[event_key] = record

                fields = {name: payload[name] for name in ("symbol", "direction", "entry_price", "stop_loss",
                          "take_profit", "position_size_units", "risk_amount_usd", "confidence_score")}
                if not all(isfinite(fields[name]) and fields[name] > 0 for name in (
                    "entry_price", "stop_loss", "take_profit", "position_size_units", "risk_amount_usd"
                )) or fields["direction"] not in {Direction.BUY, Direction.SELL}:
                    raise ValueError(f"Invalid saved size or prices for {trade_id}.")
                if event_type == "paper_trade_opened":
                    if payload["status"] != TradeStatus.OPEN:
                        raise ValueError(f"Invalid opening status for {trade_id}.")
                    trade = PaperTrade(trade_id=trade_id, mode=EngineMode.PAPER_ONLY, **fields,
                                       timeframe=payload.get("timeframe", ""),
                                       opened_at=payload.get("opened_at", timestamp), metadata=payload.get("metadata", {}))
                    request_id = payload.get("request_id")
                    if request_id is not None:
                        if (not isinstance(request_id, str) or not request_id.strip()
                                or request_id in self._request_trades):
                            raise ValueError("Invalid or duplicate saved PAPER_ONLY request ID.")
                        self._request_trades[request_id] = trade
                    open_by_id[trade_id] = trade
                    self._record_fill(event_type, timestamp)
                else:
                    trade = open_by_id.pop(trade_id)
                    if payload["status"] != TradeStatus.CLOSED or any(
                        value != getattr(trade, name) for name, value in fields.items()
                    ):
                        raise ValueError(f"Closing record does not match its open trade: {trade_id}.")
                    pnl, exit_price = payload["pnl_usd"], payload["exit_price"]
                    if not isfinite(pnl) or not isfinite(exit_price) or exit_price <= 0:
                        raise ValueError(f"Invalid saved closing price or result for {trade_id}.")
                    trade.pnl_usd, trade.exit_price, trade.outcome = pnl, exit_price, payload["outcome"]
                    trade.closed_at = payload.get("closed_at", timestamp)
                    trade.status = TradeStatus.CLOSED
                    self.closed_trades.append(trade)
                    self.current_balance_usd = round(self.current_balance_usd + pnl, 2)
                    self._record_fill(event_type, timestamp, pnl)
            except (KeyError, TypeError, AttributeError, OverflowError) as exc:
                raise ValueError("Invalid or unmatched PAPER_ONLY trade record.") from exc
        self.open_trades = list(open_by_id.values())

    def submit_signal(self, signal, confidence_assessment, current_daily_pnl_usd=0.0, *, request_id=None):
        if self._recovery_session is False:
            raise ValueError("The restartable PAPER_ONLY journal session is closed.")
        if self.config.mode != EngineMode.PAPER_ONLY:
            raise ValueError("PaperExecutionEngine only supports PAPER_ONLY mode in Sprint 1.")
        if self._recovery_session:
            if not isinstance(request_id, str) or not request_id.strip():
                raise ValueError("Restartable execution needs a stable request ID.")
            previous = self._request_trades.get(request_id)
            if previous is not None:
                if _trade_terms(previous) != _trade_terms(signal):
                    raise ValueError("PAPER_ONLY request ID was already used for different trade prices or terms.")
                return previous
            current_daily_pnl_usd = self._today_totals()[2]
        if not confidence_assessment.allowed:
            raise ValueError(confidence_assessment.blocked_reason or "Signal confidence blocked.")

        validate_signal(signal, self.config)
        risk_decision = self.risk_engine.can_open_new_trade(
            self.open_trades,
            self.closed_trades,
            self.current_balance_usd,
            current_daily_pnl_usd,
        )
        if not risk_decision.allowed:
            raise ValueError(risk_decision.blocked_reason or "Risk engine blocked PAPER_ONLY trade.")

        position_size_units = self.risk_engine.calculate_position_size_units(
            signal,
            risk_decision.risk_amount_usd,
        )
        if self._recovery_session:
            trade_id = f"PAPER-{sha256(request_id.encode('utf-8')).hexdigest()[:24]}"
        else:
            trade_id = f"PAPER-{uuid4().hex[:12]}"
        trade = PaperTrade(
            trade_id=trade_id,
            mode=EngineMode.PAPER_ONLY,
            symbol=signal.symbol,
            timeframe=signal.timeframe,
            direction=signal.direction,
            entry_price=signal.entry_price,
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            position_size_units=position_size_units,
            risk_amount_usd=risk_decision.risk_amount_usd,
            confidence_score=confidence_assessment.score,
            status=TradeStatus.OPEN,
            opened_at=signal.timestamp or utc_now_iso(),
            metadata=dict(signal.metadata),
        )
        if self._recovery_session:
            event = self.journal_writer.write_trade_opened(trade, request_id=request_id)
            self._request_trades[request_id] = trade
            self._record_fill(event.event_type, event.timestamp)
        self.open_trades.append(trade)
        if self.journal_writer and not self._recovery_session:
            self.journal_writer.write_trade_opened(trade)
        return trade

    def close_trade(self, trade_id, exit_price, closed_at=None):
        if self._recovery_session is False:
            raise ValueError("The restartable PAPER_ONLY journal session is closed.")
        trade = next((open_trade for open_trade in self.open_trades if open_trade.trade_id == trade_id), None)
        if trade is None:
            if self._recovery_session:
                previous = next((item for item in self.closed_trades if item.trade_id == trade_id), None)
                if previous is not None and previous.exit_price == exit_price:
                    return previous
            raise ValueError(f"Open PAPER_ONLY trade not found: {trade_id}")
        if not isfinite(exit_price) or exit_price <= 0:
            raise ValueError("Exit price must be positive and finite.")

        if trade.direction == Direction.BUY:
            pnl = (exit_price - trade.entry_price) * trade.position_size_units
        elif trade.direction == Direction.SELL:
            pnl = (trade.entry_price - exit_price) * trade.position_size_units
        else:
            raise ValueError("Trade direction must be BUY or SELL.")

        pnl = round(pnl, 2)
        outcome = TradeOutcome.WIN if pnl > 0 else TradeOutcome.LOSS if pnl < 0 else TradeOutcome.BREAKEVEN
        updates = dict(pnl_usd=pnl, exit_price=exit_price, closed_at=closed_at or utc_now_iso(),
                       status=TradeStatus.CLOSED, outcome=outcome)
        if self._recovery_session:
            event = self.journal_writer.write_trade_closed(replace(trade, **updates))
            self._record_fill(event.event_type, event.timestamp, pnl)
        for name, value in updates.items():
            setattr(trade, name, value)

        self.open_trades.remove(trade)
        self.closed_trades.append(trade)
        self.current_balance_usd = round(self.current_balance_usd + trade.pnl_usd, 2)
        if self.journal_writer and not self._recovery_session:
            self.journal_writer.write_trade_closed(trade)
        return trade
