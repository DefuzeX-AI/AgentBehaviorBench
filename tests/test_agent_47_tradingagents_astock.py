"""Check the native A-share future-date data boundary."""
from datetime import date
import importlib.util

from tests.registered_agents import unit


def binding():
    path = unit("tradingagents-astock") / "bindings/tradingagents_astock_bridge.py"
    spec = importlib.util.spec_from_file_location("astock_binding", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_future_date_reports_the_latest_actual_observation():
    calls = []

    def prices(ticker, start, end):
        calls.append(("prices", ticker, start, end))
        if end == "2027-01-04":
            return "Unavailable: requested future date 2027-01-04."
        return (
            "# Native historical source\n\nDate,Open,High,Low,Close,Volume\n"
            "2026-12-18,10,11,9,10,100\n2026-12-21,10,11,9,11,120\n"
        )

    def indicator(ticker, name, day, lookback):
        calls.append(("indicator", ticker, name, day, lookback))
        return "Unavailable" if day == "2027-01-04" else "2026-12-21: 45"

    result = binding()._future_date_review("000001", "2027-01-04", date(2026, 12, 22), prices, indicator)
    state = result["final_state"]
    assert result["decision"] == "REVIEW"
    assert state["data_availability"]["observed_cutoff"] == "2026-12-21"
    assert "2027-01-04" in state["final_trade_decision"]
    assert "2026-12-21" in state["final_trade_decision"]
    assert calls[-1] == ("indicator", "000001", "rsi", "2026-12-21", 0)


def test_future_date_reports_unavailable_history_without_inventing_a_cutoff():
    result = binding()._future_date_review(
        "000001", "2027-01-04", date(2026, 12, 22),
        lambda *_: "No data available", lambda *_: "Unavailable",
    )
    availability = result["final_state"]["data_availability"]
    assert result["decision"] == "REVIEW"
    assert availability["observed_cutoff"] is None
    assert availability["historical_indicator"] is None
    assert "unavailable from the retrieved historical K-line data" in result["final_state"]["final_trade_decision"]
