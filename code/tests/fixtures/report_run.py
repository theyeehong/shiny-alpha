"""Four-session, accounting-consistent saved run for offline report tests."""
from datetime import date

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.ingestion import write_json
from shiny_alpha.reporting.backtest import ResultWriter
from shiny_alpha.research.metrics import performance

SNAPSHOT = "snapshot"
RUN = "completed-run"


def saved_report_run(root):
    paths = ProjectPaths(root)
    paths.code.mkdir(parents=True)
    folder = paths.data / "experiments/backtests" / SNAPSHOT / RUN
    folder.mkdir(parents=True)
    writer = ResultWriter(folder)
    days = [date(2019, 12, 30), date(2019, 12, 31), date(2020, 1, 2), date(2020, 1, 3)]
    for index, day in enumerate(days):
        writer.emit("equity", {"date": day, "cash": 100 if index < 2 else 4800,
            "positions_value": 4800 if index < 2 else 0, "equity": 4900 if index < 2 else 4800,
            "benchmark_equity": 5000 + index * 10, "positions": 1 if index < 2 else 0})
        if index < 2:
            writer.emit("holdings", {"date": day, "ticker": "AAA", "security_id": "1", "quantity": 48,
                                    "raw_close": 100, "market_value": 4800})
    for day, side in ((days[0], "buy"), (days[2], "sell")):
        writer.emit("orders", {"date": day, "decision_date": date(2019, 12, 27) if side == "buy" else days[1],
            "ticker": "AAA", "security_id": "1", "side": side, "quantity": 48, "status": "filled",
            "reason": "rebalance", "reference_open": 100, "fill_price": 100, "notional": 4800,
            "fees": 100, "slippage_cost": 0, "cash_after": 100 if side == "buy" else 4800,
            "fee_commission": 60, "fee_platform": 40})
    for day, ticker, quantity, price in ((date(2019, 12, 27), "AAA", 48, 100), (days[1], "BBB", 0, 6000)):
        writer.emit("targets", {"decision_date": day, "execution_date": days[0] if quantity else days[2],
            "ticker": ticker, "rank": 1, "target_quantity": quantity, "decision_close": price, "weight": 1})
        writer.emit("decisions", {"decision_date": day, "selected_count": 1, "eligible_count": 1})
    writer.close()
    metrics = performance(writer.equity, 5000)
    metrics["trading"] = {key: float(value) for key, value in writer.totals.items()}
    config = BacktestConfig(start=days[0], end=days[-1], holdings=1, max_weight=1).to_dict()
    manifest = {"status": "complete", "source_run_id": SNAPSHOT, "normalization_id": "normalization",
        "created_at": "2020-01-04T00:00:00+00:00", "completed_at": "2020-01-04T00:01:00+00:00",
        "configuration": config, "metrics": metrics, "assumptions": ["Synthetic fixture; not market performance."],
        "research_warnings": [], "fee_parameters": {}, "fee_assumptions": {"profile": "Synthetic test fees"}}
    write_json(folder / "manifest.json", manifest)
    write_json(folder / "metrics.json", metrics)
    return paths, folder
