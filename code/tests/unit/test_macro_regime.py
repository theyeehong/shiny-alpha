from contextlib import redirect_stdout
from dataclasses import replace
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from shiny_alpha.interfaces.cli import main
from shiny_alpha.research.macro_regime import evaluate_regime, percentile, ridge_predict, shift_month
from shiny_alpha.universe.macro_filter import MacroSectorFilter
from shiny_alpha.universe.selection import MembershipSelection, UniverseFilteredSignal


def history():
    start = date(1980, 1, 1)
    return [(shift_month(start, i), 2 + i / 100, None, 1 + i / 100) for i in range(243)]


class MacroRegimeTests(unittest.TestCase):
    def test_backtest_selects_an_independent_profile_for_each_macro_mode(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            profiles = root / "code/configs/macro"
            profiles.mkdir(parents=True)
            (root / "data").mkdir()
            experiment = root / "code/experiment.toml"
            experiment.write_text("[backtest]\n", encoding="utf-8")
            manifest = root / "data/manifest.json"
            manifest.write_text('{"status": "complete"}', encoding="utf-8")
            (profiles / "ridge.toml").write_text(
                "[macro]\nmacro_percentile = 0.65\nmacro_horizon_months = 6\n", encoding="utf-8",
            )
            (profiles / "observed.toml").write_text(
                "[macro]\nmacro_percentile = 0.70\nmacro_window_months = 84\n", encoding="utf-8",
            )
            args = ["--project-root", str(root), "backtest", "snapshot", "--experiment", str(experiment),
                    "--universe", "all", "--strategy", "reversal", "--allocation", "equal_weight",
                    "--no-pdf", "--no-telegram"]
            cases = (("ridge", 0.65, 120, 6), ("observed", 0.70, 84, 3), ("off", 0.75, 120, 3))
            with patch("shiny_alpha.backtest.run.run_backtest", return_value=manifest) as runner:
                for mode, percentile_value, window, horizon in cases:
                    with self.subTest(mode=mode), redirect_stdout(StringIO()):
                        self.assertEqual(main([*args, "--macro-regime", mode]), 0)
                        config = runner.call_args.args[2]
                        self.assertEqual((config.macro_regime, config.macro_percentile,
                                          config.macro_window_months, config.macro_horizon_months),
                                         (mode, percentile_value, window, horizon))

                experiment.write_text('[backtest]\nmacro_regime = "ridge"\nmacro_percentile = 0.55\n',
                                      encoding="utf-8")
                with redirect_stdout(StringIO()):
                    self.assertEqual(main(args), 0)
                config = runner.call_args.args[2]
                self.assertEqual((config.macro_percentile, config.macro_horizon_months), (0.55, 6))

    def test_percentile_and_ridge_against_hand_computed_values(self):
        self.assertEqual(percentile([4, 1, 3, 2], 0.75), 3.25)
        self.assertAlmostEqual(ridge_predict([(-1,), (1,)], [1, 5], (1,), 2), 4)
        self.assertAlmostEqual(ridge_predict([(10,), (10,)], [1, 5], (10,), 2), 3)

    def test_fit_uses_only_available_targets_and_forecast_level_drives_regime(self):
        cutoff = date(2000, 1, 31)
        rows = history()
        # Last complete input is Dec 1999; the requested target is April
        # 2000 (four months after Dec). Latest eligible training input is Aug.
        with patch("shiny_alpha.research.macro_regime.ridge_predict", side_effect=[4.1, 3.1]) as fit:
            decision = evaluate_regime(rows, cutoff, mode="ridge")
        self.assertEqual(decision.feature_month, date(1999, 12, 1))
        self.assertEqual(decision.target_month, date(2000, 4, 1))
        for (call, last_rate) in zip(fit.call_args_list, (4.39, 3.39)):
            features, outcomes, point, _ = call.args
            self.assertAlmostEqual(features[-1][0], 4.35)
            self.assertAlmostEqual(outcomes[-1], last_rate)
            self.assertGreater(point[0], decision.rate_value)
        self.assertTrue(decision.defensive)
        self.assertFalse(replace(decision, inflation_value=decision.inflation_threshold).defensive)

    def test_arima_keeps_calendar_gaps_and_uses_each_series_release_lag(self):
        rows = [(month, rate, cpi, None if month.month == 12 and month.year == 1999 else inflation)
                for month, rate, cpi, inflation in history()]
        rows = [row for row in rows if row[0] != date(1995, 8, 1)]
        with patch("shiny_alpha.research.macro_regime.arima_predict", side_effect=[4.8, 3.5]) as fit:
            decision = evaluate_regime(rows, date(2000, 1, 31), mode="arima",
                                       arima_settings=(((1, 1, 1), 120), ((1, 0, 0), 240)))
        self.assertEqual(decision.target_month, date(2000, 4, 1))
        self.assertEqual((decision.rate_month, decision.inflation_month),
                         (date(1999, 12, 1), date(1999, 11, 1)))
        rate, inflation = [call.args for call in fit.call_args_list]
        self.assertEqual((len(rate[0]), rate[1:]), (120, (4, (1, 1, 1))))
        self.assertEqual((len(inflation[0]), inflation[1:]), (240, (5, (1, 0, 0))))
        self.assertAlmostEqual(rate[0][-1], 4.39)
        self.assertAlmostEqual(inflation[0][-1], 3.38)
        self.assertEqual(decision.rate_training_rows, 119)
        self.assertEqual(decision.inflation_training_rows, 238)
        self.assertTrue(decision.defensive)

    def test_monthly_overlay_preserves_strategy_exits_and_applies_sector_before_ranking(self):
        from types import SimpleNamespace
        from shiny_alpha.signals.base import Candidate

        defensive = evaluate_regime(history(), date(2000, 1, 31), mode="observed")
        unrestricted = replace(defensive, rate_value=0)
        first, second, in_between = date(2000, 1, 31), date(2000, 2, 29), date(2000, 2, 3)
        market = SimpleNamespace(sessions=[first, date(2000, 2, 1), second, date(2000, 3, 1)],
                                 security_id={"TECH": "T", "UTILITY": "U"}.get)
        regime = SimpleNamespace(at={first: defensive, second: unrestricted}.__getitem__)
        candidate = Candidate("UTILITY", "U", 1, 10, 0.1, 1000000)
        strategy = SimpleNamespace(rank_in_universe=lambda _, __, ids: ids,
                                   trade_intents=lambda _m, _d, _h: ([candidate], {"UTILITY": "strategy_exit"}))
        universe = SimpleNamespace(select=lambda _d: MembershipSelection(frozenset({"T", "U"})))
        with patch("shiny_alpha.universe.macro_filter.defensive_ids", return_value=frozenset({"U", "OUTSIDE"})):
            signal = UniverseFilteredSignal(strategy, universe, MacroSectorFilter(market, regime))
        self.assertEqual(signal.candidates(market, in_between), {"U"})
        self.assertEqual(signal.decision_metadata["macro_decision_date"], first)
        self.assertEqual(signal.trade_intents(market, in_between, {"TECH", "UTILITY"})[1],
                         {"UTILITY": "strategy_exit", "TECH": "macro_defensive_exit"})
        self.assertEqual(signal.candidates(market, second), {"T", "U"})
