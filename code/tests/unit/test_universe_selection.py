from datetime import date
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from contextlib import redirect_stderr, redirect_stdout

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.engine import create_plan
from shiny_alpha.backtest.models import BacktestDataError, Portfolio, Bar
from shiny_alpha.interfaces.cli import main
from shiny_alpha.portfolio.construction.equal_weight import EqualWeight
from shiny_alpha.signals.base import Candidate
from shiny_alpha.strategies.registry import STRATEGIES, StrategyDefinition
from shiny_alpha.universe.selection import (
    Sp500History, AllEquities, MembershipSelection, UniverseFilteredSignal, prior_quarter_end,
)
from tests.fixtures.report_run import saved_report_run, SNAPSHOT
from tests.fixtures.backtest_market import MemoryMarket, MemoryRecorder
from decimal import Decimal


class UniverseSelectionTests(unittest.TestCase):
    def test_calendar_quarter_cutoff_includes_only_completed_quarters(self):
        for asof, expected in ((date(2020, 2, 29), date(2019, 12, 31)),
                                (date(2020, 3, 31), date(2020, 3, 31)),
                                (date(2020, 4, 1), date(2020, 3, 31)),
                                (date(2020, 12, 31), date(2020, 12, 31))):
            self.assertEqual(prior_quarter_end(asof), expected)

    def test_effective_additions_and_removals_apply_at_the_decision_close(self):
        history = Sp500History([(date(2018, 12, 31), "historical", "A"),
            (date(2018, 12, 31), "historical", "B"), (date(2019, 1, 15), "removed", "B"),
            (date(2019, 1, 15), "added", "C")])
        self.assertEqual(history.members(date(2019, 1, 14))[0], {"A", "B"})
        self.assertEqual(history.members(date(2019, 1, 15))[0], {"A", "C"})

    def test_current_and_future_constituents_never_seed_historical_membership(self):
        history = Sp500History([(date(2018, 12, 31), "current", "A"),
                               (date(2019, 3, 31), "historical", "B")])
        with self.assertRaisesRegex(BacktestDataError, "No current or future"):
            history.members(date(2019, 1, 15))

    def test_missing_quarter_does_not_silently_carry_stale_membership(self):
        history = Sp500History([(date(2018, 12, 31), "historical", "A")])
        with self.assertRaisesRegex(BacktestDataError, "2019-03-31"):
            history.members(date(2019, 4, 1))

    def test_quarter_snapshot_supersedes_events_on_its_own_date(self):
        history = Sp500History([(date(2019, 3, 31), "historical", "C"),
                               (date(2019, 3, 31), "added", "C"),
                               (date(2019, 3, 31), "removed", "B")])
        self.assertEqual(history.members(date(2019, 4, 1))[0], {"C"})

    def test_future_event_changes_do_not_change_past_universe(self):
        baseline = [(date(2018, 12, 31), "historical", "A")]
        changed = [*baseline, (date(2019, 2, 1), "removed", "A"),
                   (date(2019, 3, 31), "historical", "B"), (date(2026, 1, 1), "current", "Z")]
        self.assertEqual(Sp500History(baseline).members(date(2019, 1, 1)),
                         Sp500History(changed).members(date(2019, 1, 1)))

    def test_conflicting_or_invalid_past_events_stop(self):
        for events in (
            [(date(2019, 1, 1), "added", "A")],
            [(date(2019, 1, 1), "removed", "ABSENT")],
            [(date(2019, 1, 1), "added", "B"), (date(2019, 1, 1), "removed", "B")],
            [(date(2019, 1, 1), "unknown", "B")],
        ):
            with self.subTest(events=events), self.assertRaises(BacktestDataError):
                Sp500History([(date(2018, 12, 31), "historical", "A"), *events]).members(date(2019, 1, 2))

    def test_duplicate_snapshot_members_stop(self):
        history = Sp500History([(date(2018, 12, 31), "historical", "A")] * 2)
        with self.assertRaisesRegex(BacktestDataError, "Duplicate"):
            history.members(date(2019, 1, 1))

    def test_membership_filters_before_top_n_allocation_and_preserves_ranking(self):
        market, recorder = MemoryMarket(), MemoryRecorder()
        for day in market.sessions:
            market.prices[(day, "ACQ")] = Bar("ACQ", day, 100, 100, 100, 100, 1e6)
        class Signal:
            def candidates(self, market, asof):
                return [Candidate("AAA", "001", 2, 100, .2, 1e7), Candidate("ACQ", "002", 1, 100, .2, 1e7)]
        class Universe:
            def select(self, asof):
                return MembershipSelection(frozenset({"002"}), 1, date(2019, 12, 31))
        config = BacktestConfig(holdings=1, max_weight=1, universe="sp500")
        signal = UniverseFilteredSignal(Signal(), Universe())
        plan = create_plan(market.sessions[0], Portfolio(Decimal(5000), {}), Decimal(5000),
                           market, signal, EqualWeight(1), config, recorder.emit)
        self.assertEqual(plan.priority, ["ACQ"])
        self.assertEqual(recorder.rows["decisions"][0]["universe_size"], 1)
        all_signal = UniverseFilteredSignal(Signal(), AllEquities(market))
        self.assertEqual([row.ticker for row in all_signal.candidates(market, market.sessions[0])], ["AAA", "ACQ"])

    def test_legacy_experiment_uses_existing_defaults_and_rejects_unknown_names(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "legacy.toml"
            path.write_text("[backtest]\nholdings=5\n")
            config = BacktestConfig.load(path)
        self.assertEqual((config.universe, config.strategy), ("all", "momentum"))
        for changes in ({"universe": "unknown"}, {"strategy": "unknown"}):
            with self.assertRaises(ValueError):
                replace(config, **changes)

    def test_cli_registry_and_overrides_do_not_require_cli_code_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            paths, folder = saved_report_run(Path(temporary) / "project")
            experiment = paths.code / "experiment.toml"
            experiment.write_text('[backtest]\nuniverse="all"\nstrategy="momentum"\n')
            with patch.dict(STRATEGIES, {"test_strategy": StrategyDefinition(lambda config: None)}), patch(
                "shiny_alpha.backtest.run.run_backtest", return_value=folder / "manifest.json"
            ) as runner, patch("shiny_alpha.interfaces.cli.load_env", side_effect=AssertionError("No credentials")), redirect_stdout(io.StringIO()):
                result = main(["--project-root", str(paths.root), "backtest", SNAPSHOT,
                    "--experiment", str(experiment), "--universe", "sp500", "--strategy", "test_strategy",
                    "--allocation", "inverse_volatility", "--no-pdf", "--no-dashboard"])
            self.assertEqual(result, 0)
            config = runner.call_args.args[2]
            self.assertEqual((config.universe, config.strategy, config.allocation),
                             ("sp500", "test_strategy", "inverse_volatility"))

    def test_cli_requires_each_selector_before_reading_paths_or_running_backtest(self):
        choices = {"--universe": "all", "--strategy": "momentum", "--allocation": "equal_weight"}
        for missing in ((), ("--universe",), ("--strategy",), ("--allocation",)):
            arguments = ["backtest", "snapshot", "--experiment", "configured.toml"]
            if missing:
                for flag, value in choices.items():
                    if flag not in missing:
                        arguments.extend([flag, value])
            with self.subTest(missing=missing), patch(
                "shiny_alpha.interfaces.cli.ProjectPaths.discover", side_effect=AssertionError("Must reject before reading configuration")
            ), patch("shiny_alpha.backtest.run.run_backtest", side_effect=AssertionError("Must not simulate")), redirect_stderr(io.StringIO()) as errors:
                with self.assertRaises(SystemExit) as stopped:
                    main(arguments)
                self.assertEqual(stopped.exception.code, 2)
                for flag in missing or choices.keys():
                    self.assertIn(flag, errors.getvalue())
