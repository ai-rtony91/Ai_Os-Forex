from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone

import pytest

from automation.forex_engine import journal, paper_execution
from automation.forex_engine.confidence import ConfidenceEngine
from automation.forex_engine.config import ForexEngineConfig
from automation.forex_engine.journal import JournalWriter
from automation.forex_engine.paper_execution import PaperExecutionEngine
from automation.forex_engine.risk import RiskEngine
from automation.forex_engine.signals import create_demo_signals


def setup_case(tmp_path, **options):
    config = ForexEngineConfig(**options)
    signal = create_demo_signals()[0]
    check = ConfidenceEngine(config).score_signal(signal)
    writer = JournalWriter(tmp_path)
    return config, signal, check, writer


def resume(config, writer):
    return PaperExecutionEngine.restartable(config, RiskEngine(config), writer)


def test_recovers_legacy_history_without_rewriting_it(tmp_path):
    config, signal, check, writer = setup_case(tmp_path)
    engine = PaperExecutionEngine(config, RiskEngine(config), writer)
    trade = engine.submit_signal(signal, check)
    engine.close_trade(trade.trade_id, signal.take_profit)
    original = writer.journal_path.read_bytes()
    with resume(config, writer) as restored:
        assert [item.trade_id for item in restored.closed_trades] == [trade.trade_id]
        assert restored.current_balance_usd == engine.current_balance_usd
        assert (restored.daily_trade_count, restored.daily_fill_count) == (1, 2)
    assert writer.journal_path.read_bytes() == original


def test_resumes_open_trade_and_retries_close_without_an_extra_fill(tmp_path):
    config, signal, check, writer = setup_case(tmp_path)
    with resume(config, writer) as engine:
        original = engine.submit_signal(signal, check, request_id="request-a")
    with resume(config, writer) as engine:
        assert asdict(engine.open_trades[0]) == asdict(original)
        closed = engine.close_trade(original.trade_id, signal.take_profit)
        assert (engine.daily_trade_count, engine.daily_fill_count) == (1, 2)
    contents = writer.journal_path.read_bytes()
    with resume(config, writer) as engine:
        assert asdict(engine.close_trade(original.trade_id, signal.take_profit)) == asdict(closed)
        assert writer.journal_path.read_bytes() == contents
        with pytest.raises(ValueError, match="different trade prices"):
            engine.submit_signal(replace(signal, take_profit=1.083), check, request_id="request-a")


def test_prior_day_counts_reset_but_history_and_balance_remain(tmp_path, monkeypatch):
    config, signal, check, writer = setup_case(tmp_path)
    now = datetime.now(timezone.utc)
    prior = now - timedelta(days=1)
    monkeypatch.setattr(journal, "utc_now_iso", prior.isoformat)
    with resume(config, writer) as engine:
        trade = engine.submit_signal(signal, check, request_id="yesterday")
        engine.close_trade(trade.trade_id, signal.take_profit, closed_at=prior.isoformat())
        balance = engine.current_balance_usd
    with resume(config, writer) as engine:
        assert [item.trade_id for item in engine.closed_trades] == [trade.trade_id]
        assert engine.current_balance_usd == balance
        assert (engine.daily_trade_count, engine.daily_fill_count) == (0, 0)


def test_restored_daily_loss_is_checked_before_new_trades(tmp_path):
    config, signal, check, writer = setup_case(tmp_path, max_daily_drawdown_pct=0.1)
    with resume(config, writer) as engine:
        trade = engine.submit_signal(signal, check, request_id="loss")
        engine.close_trade(trade.trade_id, signal.stop_loss)
    with resume(config, writer) as engine:
        with pytest.raises(ValueError, match="Daily drawdown limit reached"):
            engine.submit_signal(signal, check, request_id="new-after-loss")
        assert (engine.daily_trade_count, engine.daily_fill_count) == (1, 2)


def test_restart_refuses_corrupt_history_and_second_writer(tmp_path):
    config, _, _, writer = setup_case(tmp_path)
    with resume(config, writer):
        with pytest.raises(ValueError, match="already in use"):
            with resume(config, JournalWriter(tmp_path)):
                pytest.fail("A second engine acquired the same journal.")
    writer.journal_path.write_bytes(b'{"event_type":')
    with pytest.raises(ValueError, match="Unreadable PAPER_ONLY journal"):
        with resume(config, writer):
            pytest.fail("An engine started despite an unreadable journal.")
    assert writer.journal_path.read_bytes() == b'{"event_type":'


def test_failed_save_keeps_the_original_open_trade_and_file(tmp_path, monkeypatch):
    config, signal, check, writer = setup_case(tmp_path)
    with resume(config, writer) as engine:
        trade = engine.submit_signal(signal, check, request_id="request-a")
        saved = writer.journal_path.read_bytes()

        def fail_to_replace(source, destination):
            raise OSError("simulated save failure")

        monkeypatch.setattr(journal.os, "replace", fail_to_replace)
        with pytest.raises(OSError, match="simulated save failure"):
            engine.close_trade(trade.trade_id, signal.take_profit)
        assert engine.open_trades == [trade]
        assert not engine.closed_trades
        assert engine.daily_fill_count == 1
        assert writer.journal_path.read_bytes() == saved
        assert not list(tmp_path.glob("*.tmp"))
