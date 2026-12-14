from contextlib import redirect_stdout
import csv
from dataclasses import replace
from datetime import date
from decimal import Decimal, ROUND_FLOOR
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.run import run_backtest
from shiny_alpha.execution.frozen import (_config, _frozen_configuration, extend_strategy,
                                         freeze_strategy, plan_strategy)
from shiny_alpha.interfaces.cli import main
from tests.fixtures.backtest_snapshot import prepare_backtest
from tests.fixtures.snapshot import RUN_ID


class FrozenConfigurationTests(unittest.TestCase):
    def test_only_selected_signal_parameters_survive_round_trip(self):
        groups = {
            "momentum": {"lookback_months": 6, "skip_months": 2, "momentum_anchor": "rolling_calendar"},
            "composite_momentum": {"lookback_months": [3, 6], "skip_months": 2,
                                   "momentum_anchor": "rolling_calendar"},
            "reversal": {"reversal_lookback_sessions": 9},
            "rsi": {"rsi_period": 9, "rsi_entry": 24, "rsi_exit": 54, "rsi_trend_sessions": 150},
            "bollinger": {"bollinger_period": 17, "bollinger_width": 2.5},
            "overnight": {},
            "overnight_down_day": {},
        }
        signal_keys = set().union(*(values.keys() for values in groups.values()))
        for strategy, selected in groups.items():
            with self.subTest(strategy=strategy):
                options = {"rsi_period": 8, "bollinger_period": 16, "reversal_lookback_sessions": 7,
                           **selected}
                if strategy in {"overnight", "overnight_down_day"}:
                    options.update(universe="funds", tickers=("SOXL",), rebalance="daily")
                elif strategy in {"rsi", "bollinger"}:
                    options["rebalance"] = "daily"
                config = BacktestConfig(strategy=strategy, holdings=3, **options)
                saved = json.loads(json.dumps(_frozen_configuration(config)))
                self.assertEqual({key: saved[key] for key in signal_keys & saved.keys()}, selected)
                restored = _config(saved)
                self.assertEqual(restored.tickers, config.tickers)
                self.assertEqual(restored.holdings, 3)
                self.assertEqual(_frozen_configuration(restored), _frozen_configuration(config))

    def test_freeze_includes_only_active_budget_and_policy_inputs(self):
        momentum = BacktestConfig(
            macro_regime="ridge", macro_percentile=0.65, macro_horizon_months=4,
            cash_policy="yield_curve_credit", credit_spread_window_months=96,
        )
        fixed = BacktestConfig(
            sizing_mode="fixed_notional", initial_capital=1500, entry_budget=1500, cash_reserve=0,
            macro_regime="observed", macro_window_months=96,
        )
        overnight = BacktestConfig(
            strategy="overnight", rebalance="daily", universe="funds", tickers=("SOXL",),
            sizing_mode="fixed_notional", initial_capital=750, daily_budget=750, cash_reserve=0,
        )
        for config in (momentum, fixed, overnight):
            with self.subTest(strategy=config.strategy, sizing=config.sizing_mode):
                self.assertEqual(_config(json.loads(json.dumps(_frozen_configuration(config)))), config)
        self.assertNotIn("entry_budget", _frozen_configuration(momentum))
        self.assertNotIn("daily_budget", _frozen_configuration(momentum))
        self.assertIn("credit_spread_window_months", _frozen_configuration(momentum))
        self.assertIn("yield_curve_probability_cutoffs", _frozen_configuration(momentum))
        self.assertNotIn("macro_horizon_months", _frozen_configuration(fixed))
        self.assertNotIn("daily_budget", _frozen_configuration(fixed))
        self.assertNotIn("entry_budget", _frozen_configuration(overnight))


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "Install the research extra")
class FrozenStrategyTests(unittest.TestCase):
    def test_freeze_folder_uri_then_extend_and_size_an_account(self):
        with tempfile.TemporaryDirectory(prefix="frozen strategy ") as temp:
            paths, _, _, _, config = prepare_backtest(Path(temp))
            decision = date(2019, 5, 31)
            original = run_backtest(paths, RUN_ID, replace(config, end=decision, allocation="inverse_volatility"),
                                    generate_pdf=False, emit=lambda _: None)
            original_bytes = original.read_bytes()
            source = json.loads(original_bytes)
            self.assertEqual(source["status"], "complete", source.get("error"))
            name = "test-v1"
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["--project-root", str(paths.root), "frozen-strategy", "freeze",
                                       name, original.parent.as_uri()]), 0, output.getvalue())
            profile = paths.data / "deployment/frozen_strategies" / name / "strategy.json"
            saved = json.loads(profile.read_text())["configuration"]
            self.assertEqual(_config(saved), _config(source["configuration"]))
            self.assertTrue({"rsi_period", "bollinger_period", "reversal_lookback_sessions"}.isdisjoint(saved))
            self.assertEqual(saved["lookback_months"], config.lookback_months)
            self.assertEqual(saved["cash_policy"], "off")
            with self.assertRaisesRegex(ValueError, "already exists"):
                freeze_strategy(paths, name, str(original.parent))
            # A mutable source fee file must not change the frozen execution setup.
            (paths.code / config.fee_config).write_text("changed source profile")
            extended = extend_strategy(paths, name, RUN_ID, date(2019, 6, 28), generate_pdf=False, emit=lambda _: None)
            replay = json.loads(extended.read_text())
            self.assertEqual(replay["status"], "complete", replay.get("error"))
            self.assertEqual(replay["configuration"]["allocation"], "inverse_volatility")
            self.assertEqual(replay["fee_profile_sha256"], source["fee_profile_sha256"])
            self.assertEqual(replay["metrics"]["end"], "2019-06-28")
            self.assertEqual(replay["frozen_strategy"]["origin"]["run"], original.parent.name)
            self.assertEqual(original.read_bytes(), original_bytes)

            preview = source["next_rebalance"]
            rank_only = plan_strategy(paths, name, RUN_ID, decision)
            model = json.loads(rank_only.read_text())
            self.assertEqual([(row["ticker"], row["stock_weight"]) for row in model["picks"]],
                             [(row["ticker"], str(row["weight"])) for row in preview["positions"] if row["rank"]])
            self.assertIsNone(model["account"])
            self.assertFalse((rank_only.parent / "orders.csv").exists())
            cash_line = (rank_only.parent / "plan.md").read_text(encoding="utf-8").splitlines()[-1]
            self.assertEqual([cell.strip() for cell in cash_line.split("|")[1:-1]], ["—", "Cash", "2.00%", "—"])

            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["--project-root", str(paths.root), "frozen-strategy", "plan",
                                       name, RUN_ID, "--asof", str(decision), "--equity", "5000"]),
                                 0, output.getvalue())
            table = [line for line in output.getvalue().splitlines() if line.startswith("|")]
            separators = [index for index, char in enumerate(table[0]) if char == "|"]
            for line in table[1:]:
                self.assertEqual([index for index, char in enumerate(line) if char == "|"], separators)
            self.assertEqual([cell.strip() for cell in table[0].split("|")[1:-1]],
                             ["Rank", "Symbol", "Target %", "Close USD", "Target USD", "Shares", "Est. USD"])
            sized_preview = plan_strategy(paths, name, RUN_ID, decision, equity="5000")
            estimate = json.loads(sized_preview.read_text())
            self.assertIsNone(estimate["account"])
            self.assertFalse((sized_preview.parent / "orders.csv").exists())
            stock_value = Decimal(0)
            for pick, ranked in zip(estimate["picks"], model["picks"], strict=True):
                self.assertEqual(pick["ticker"], ranked["ticker"])
                self.assertEqual(pick["equity_weight"], ranked["equity_weight"])
                price = Decimal(pick["decision_close"])
                budget = Decimal(5000) * Decimal(pick["equity_weight"])
                shares = (budget / price).to_integral_value(rounding=ROUND_FLOOR)
                self.assertEqual(Decimal(pick["target_usd"]), budget)
                self.assertEqual(Decimal(pick["target_shares"]), shares)
                self.assertEqual(Decimal(pick["estimated_value_usd"]), shares * price)
                stock_value += shares * price
            cash_estimate = estimate["cash_allocation"]
            self.assertEqual(Decimal(cash_estimate["target_usd"]),
                             Decimal(5000) - sum(Decimal(pick["target_usd"]) for pick in estimate["picks"]))
            self.assertEqual(Decimal(cash_estimate["target_usd"]).quantize(Decimal("0.01")), Decimal(100))
            self.assertEqual(Decimal(cash_estimate["estimated_value_usd"]), Decimal(5000) - stock_value)
            self.assertEqual([cell.strip() for cell in table[-1].split("|")[1:-1]],
                             ["—", "Cash", "2.00%", "—", "100.00", "—", f"{5000 - stock_value:,.2f}"])
            for invalid in ("0", "-1", "NaN", "bad"):
                with self.subTest(equity=invalid), self.assertRaisesRegex(ValueError, "positive USD amount"):
                    plan_strategy(paths, name, RUN_ID, decision, equity=invalid)
            with self.assertRaisesRegex(ValueError, "Use --equity"):
                plan_strategy(paths, name, RUN_ID, decision, equity="5000", cash="1000")

            holdings = Path(temp) / "holdings.csv"
            quotes = Path(temp) / "quotes.csv"
            holdings.write_text("date,ticker,quantity\n2019-05-31,OTHER,4\n")
            quotes.write_text("date,ticker,price\n2019-05-31,OTHER,50\n"
                              "2019-05-31,AAPL,20\n2019-05-31,OLD,30\n")
            sized = plan_strategy(paths, name, RUN_ID, decision, holdings=holdings, quotes=quotes, cash="5000")
            plan = json.loads(sized.read_text())
            self.assertEqual(plan["account"]["equity_usd"], "5200")
            self.assertEqual(plan["account"]["reserved_usd"], "104.00")
            with (sized.parent / "orders.csv").open(newline="") as stream:
                orders = list(csv.DictReader(stream))
            self.assertEqual((orders[0]["ticker"], orders[0]["side"], orders[0]["quantity"]), ("OTHER", "sell", "4"))
            self.assertTrue(any(row["side"] == "buy" and row["status"] == "draft_not_submitted" for row in orders))
            self.assertGreaterEqual(float(plan["account"]["estimated_cash_after_drafts_usd"]), 104)
            self.assertEqual(plan_strategy(paths, name, RUN_ID, decision, holdings=holdings, quotes=quotes, cash="5000"), sized)
            with self.assertRaisesRegex(ValueError, "month-end"):
                plan_strategy(paths, name, RUN_ID, date(2019, 5, 30))
            with self.assertRaisesRegex(ValueError, "after"):
                extend_strategy(paths, name, RUN_ID, decision, generate_pdf=False, emit=lambda _: None)

