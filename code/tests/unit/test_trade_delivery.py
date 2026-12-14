"""Regression tests for trade attribution and the private report upload."""
import contextlib
from dataclasses import replace
from datetime import date
from decimal import Decimal
from math import sqrt
from statistics import stdev
from email import policy
from email.parser import BytesParser
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from shiny_alpha.interfaces.cli import main
from shiny_alpha.reporting.analysis import load_backtest_report
from shiny_alpha.reporting.telegram import TelegramDeliveryError, TelegramSettings, send_backtest_pdfs
from shiny_alpha.reporting.trade_analysis import (
    analyze_trades, monthly_macro_decisions, monthly_portfolio, monthly_trade_activity,
)
from shiny_alpha.reporting.trade_context import entry_decisions, macro_label
from tests.fixtures.report_run import SNAPSHOT, saved_report_run


class TradeDeliveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="shiny trade report ")
        self.addCleanup(directory.cleanup)
        self.paths, self.folder = saved_report_run(Path(directory.name) / "project")

    def test_fifo_and_close_weight_reconcile_fixture(self):
        report = analyze_trades(load_backtest_report(self.folder))
        buy, sell = report.fills
        self.assertEqual(buy.target_weight, 1)
        self.assertEqual(buy.close_weight, Decimal(4800) / Decimal(4900))
        self.assertEqual(sell.close_weight, 0)
        self.assertEqual(sell.exit_pnl, -200)
        self.assertEqual(sell.exit_return, Decimal(-200) / Decimal(4900))
        self.assertEqual(report.stocks["AAA"].pnl, -200)
        self.assertEqual(len(report.allocations), 2)
        trade, = report.closed_trades
        self.assertEqual((trade.buy_date, trade.sell_date, trade.quantity), (buy.date, sell.date, Decimal(48)))
        self.assertEqual((trade.buy_cost, trade.sell_net, trade.fees), (4900, 4700, 200))
        self.assertEqual(trade.net_return, sell.exit_return)

    def test_monthly_holdings_use_actual_close_and_volatility_excludes_funding(self):
        days = [date(2020, 1, 30), date(2020, 1, 31), date(2020, 2, 3)]
        data = SimpleNamespace(
            manifest={"configuration": {"initial_capital": 100}},
            equity=[{"date": day, "equity": equity, "cash": cash}
                    for day, equity, cash in zip(days, (180, 162, 162), (0, 54, 162))],
            holdings=[{"date": days[0], "ticker": "OLD", "market_value": 180},
                      {"date": days[1], "ticker": "ABC", "quantity": 3, "market_value": 108}],
            funding=[{"date": days[0], "session": "open", "amount": 100},
                     {"date": days[0], "session": "close", "amount": -40}],
        )
        january, february = monthly_portfolio(data)
        self.assertEqual((january.date, january.equity, january.cash, january.cash_weight),
                         (days[1], 162, 54, Decimal(1) / Decimal(3)))
        self.assertEqual(january.positions, [("ABC", 3, Decimal(2) / Decimal(3), 108)])
        self.assertAlmostEqual(january.annualized_volatility, stdev((.1, -.1)) * sqrt(252))
        self.assertEqual((february.date, february.cash_weight, february.positions), (days[2], 1, []))
        self.assertIsNone(february.annualized_volatility)

    def test_monthly_macro_uses_context_at_open_and_does_not_pull_forward_a_later_decision(self):
        months = [SimpleNamespace(first_session=date(2020, month, 3), date=date(2020, month, 28))
                  for month in (1, 2, 3)]
        opening = {"decision_date": date(2019, 12, 31), "execution_date": date(2020, 1, 3),
                   "macro_mode": "ridge", "macro_rate_value": "1.6", "macro_inflation_value": "2.4"}
        later = {**opening, "decision_date": date(2020, 2, 7), "execution_date": date(2020, 2, 10),
                 "macro_inflation_value": "2.6"}
        result = monthly_macro_decisions(months, [later, opening])
        self.assertEqual([result[month.date] for month in months], [opening, opening, later])

    def test_monthly_activity_combines_fills_by_ticker_and_uses_exit_month(self):
        report = load_backtest_report(self.folder)
        analysis = analyze_trades(report)
        buy, sell = analysis.fills
        february_fill = SimpleNamespace(date=date(2020, 2, 4), ticker=buy.ticker, side="sell",
                                        quantity=Decimal(3), exit_return=Decimal(".12"))
        december_fill = replace(sell, date=date(2019, 12, 31))
        activity = monthly_trade_activity([buy, buy, december_fill, december_fill, sell, february_fill], [], [])
        december = activity[buy.date.replace(day=1)][buy.ticker]
        self.assertEqual([event.quantity for event in december.entries], [buy.quantity] * 2)
        self.assertEqual([event.net_return for event in december.exits], [sell.exit_return] * 2)
        january = activity[sell.date.replace(day=1)][sell.ticker]
        self.assertEqual([event.net_return for event in january.exits], [sell.exit_return])
        self.assertFalse(january.entries)
        february = activity[date(2020, 2, 1)][buy.ticker]
        self.assertEqual([event.net_return for event in february.exits], [Decimal(".12")])
        self.assertFalse(february.entries)

    def test_monthly_activity_explains_share_changes_from_splits(self):
        day = date(2000, 3, 23)
        actions = [{"date": day, "ticker": "NTAP", "action": "split", "quantity": 18, "new_quantity": 36},
                   {"date": day, "ticker": "UNHELD", "action": "split", "quantity": 0, "new_quantity": 0}]
        march = monthly_trade_activity([], [], actions)[date(2000, 3, 1)]
        change, = march["NTAP"].entries
        self.assertEqual((change.date, change.split_from, change.quantity), (day, 18, 36))
        self.assertFalse(march["NTAP"].exits)
        self.assertNotIn("UNHELD", march)

    def test_closed_trade_context_uses_buy_decision_and_permanent_identity(self):
        data = load_backtest_report(self.folder)
        entry, exit = data.decisions
        entry.update(macro_mode="ridge", macro_inflation_value="3.251", macro_inflation_threshold="3.25",
                     macro_rate_value="4.00", macro_rate_threshold="4.00")
        exit.update(macro_mode="ridge", macro_inflation_value="1.00", macro_inflation_threshold="3.25")
        trade, = analyze_trades(data).closed_trades
        self.assertEqual(trade.security_id, "1")
        self.assertEqual(trade.buy_decision_date, date(2019, 12, 27))
        context = entry_decisions(data.decisions)[trade.buy_decision_date]
        self.assertEqual(macro_label(context, "inflation"), ("High: 3.25%", "Cutoff: 3.25%"))
        self.assertEqual(macro_label(context, "rate"), ("Not high: 4.00%", "Cutoff: 4.00%"))
        self.assertIsNone(macro_label({}, "rate"))

    def test_partial_exit_uses_fifo_cost_after_split(self):
        days = [date(2020, 1, day) for day in (2, 3, 6)]
        orders = [
            {"date": day, "decision_date": day, "ticker": "AAA", "security_id": "100",
             "status": "filled", "side": side,
             "quantity": quantity, "fill_price": price, "notional": quantity * price, "fees": fee}
            for day, side, quantity, price, fee in zip(
                days, ("buy", "buy", "sell"), (10, 10, 25), (10, 12, 7), (1, 1, 2)
            )
        ]
        data = SimpleNamespace(
            orders=orders, targets=[], metrics={}, manifest={"configuration": {"initial_capital": 1000}},
            actions=[{"date": days[2], "ticker": "AAA", "action": "split", "ratio": 2}],
            equity=[{"date": day, "equity": nav, "cash": cash}
                    for day, nav, cash in zip(days, (999, 1018, 1056), (899, 778, 951))],
            holdings=[{"date": day, "ticker": "AAA", "market_value": mark}
                      for day, mark in zip(days, (100, 240, 105))],
        )
        report = analyze_trades(data)
        self.assertEqual(report.fills[-1].exit_pnl, Decimal("41.75"))
        self.assertEqual(report.fills[-1].exit_return, Decimal("41.75") / Decimal("131.25"))
        self.assertEqual(report.stocks["AAA"].pnl, 56)
        first, second = report.closed_trades
        self.assertEqual((first.buy_date, first.sell_date, first.quantity), (days[0], days[2], 20))
        self.assertEqual((second.buy_date, second.sell_date, second.quantity), (days[1], days[2], 5))
        self.assertEqual((first.buy_decision_date, second.buy_decision_date), tuple(days[:2]))
        self.assertEqual((first.fees, second.fees), (Decimal("2.6"), Decimal("0.65")))
        self.assertEqual(first.pnl + second.pnl, Decimal("41.75"))
        self.assertEqual(second.net_return, Decimal("4.35") / Decimal("30.25"))

    def test_fill_timeline_uses_session_then_saved_sequence(self):
        first, second = date(2020, 1, 2), date(2020, 1, 3)
        orders = [{"date": day, "ticker": ticker, "side": side, "execution_session": session,
                   "status": "filled", "quantity": 1, "fill_price": price, "notional": price}
                  for day, ticker, side, session, price in (
                      (first, "ZZZ", "buy", "open", 10), (first, "AAA", "buy", "open", 10),
                      (second, "ZZZ", "buy", "close", 20), (second, "ZZZ", "sell", "open", 15),
                  )]
        holdings = [{"date": day, "ticker": ticker, "market_value": price}
                    for day, price in ((first, 10), (second, 20)) for ticker in ("ZZZ", "AAA")]
        data = SimpleNamespace(orders=orders, targets=[], actions=[], holdings=holdings, metrics={},
            manifest={"configuration": {"initial_capital": 1000}},
            equity=[{"date": first, "equity": 1000, "cash": 980}, {"date": second, "equity": 1015, "cash": 975}])
        report = analyze_trades(data)
        self.assertEqual([(fill.ticker, fill.session, fill.side) for fill in report.fills],
                         [("ZZZ", "open", "buy"), ("AAA", "open", "buy"),
                          ("ZZZ", "open", "sell"), ("ZZZ", "close", "buy")])
        trade, = report.closed_trades
        self.assertEqual((trade.ticker, trade.buy_date, trade.sell_date, trade.sell_session),
                         ("ZZZ", first, second, "open"))

    def test_command_precedes_the_ordered_document_album(self):
        names = ("backtest_compound.pdf", "backtest_fixed_notional.pdf",
                 "backtest_compound_trades.pdf", "backtest_fixed_notional_trades.pdf",
                 "backtest_timing.pdf")
        documents = [(name, self.folder / name) for name in names]
        for name, path in documents:
            path.write_bytes(name.encode())
        with patch("shiny_alpha.reporting.telegram.HTTPSConnection") as https:
            connection = https.return_value
            connection.getresponse.side_effect = [
                Mock(status=200, read=lambda: b'{"ok":true,"result":{}}'),
                Mock(status=200, read=lambda: b'{"ok":true,"result":[{},{},{},{},{}]}'),
            ]
            send_backtest_pdfs(TelegramSettings("123:fake", "-456"), documents,
                               command="NUMBA_NUM_THREADS=8 shiny-alpha --tag 'a<&b'", caption="Synthetic")
        https.assert_called_once_with("api.telegram.org", timeout=90)
        command, upload = connection.request.call_args_list
        self.assertEqual(command.args, ("POST", "/bot123:fake/sendMessage"))
        self.assertEqual(json.loads(command.kwargs["body"]),
                         {"chat_id": "-456", "parse_mode": "HTML",
                          "text": "<pre>NUMBA_NUM_THREADS=8 shiny-alpha --tag 'a&lt;&amp;b'</pre>"})
        self.assertEqual(upload.args, ("POST", "/bot123:fake/sendMediaGroup"))
        kwargs = upload.kwargs
        content_type = kwargs["headers"]["Content-Type"]
        message = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {content_type}\r\n\r\n".encode() + bytes(kwargs["body"]),
        )
        parts = {part.get_param("name", header="content-disposition"): part for part in message.iter_parts()}
        self.assertEqual(parts["chat_id"].get_content().strip(), "-456")
        media = json.loads(parts["media"].get_content())
        self.assertEqual([item["media"] for item in media], [f"attach://report_{i}" for i in range(5)])
        self.assertEqual([(parts[f"report_{i}"].get_filename(), parts[f"report_{i}"].get_content())
                          for i in range(5)], [(name, name.encode()) for name in names])

        with patch("shiny_alpha.reporting.telegram.HTTPSConnection") as https:
            https.return_value.request.side_effect = OSError("secret 123:fake")
            with self.assertRaises(TelegramDeliveryError) as failure:
                send_backtest_pdfs(TelegramSettings("123:fake", "-456"), documents,
                                   command="shiny-alpha backtest", caption="Synthetic")
            self.assertNotIn("123:fake", str(failure.exception))

    def test_telegram_splits_an_eleven_file_sweep_into_valid_albums(self):
        names = [f"report-{index}.pdf" for index in range(11)]
        documents = [(name, self.folder / name) for name in names]
        for name, path in documents:
            path.write_bytes(name.encode())
        with patch("shiny_alpha.reporting.telegram.HTTPSConnection") as https:
            connection = https.return_value
            payloads = [{}, [{} for _ in range(9)], [{}, {}]]
            connection.getresponse.side_effect = [
                Mock(status=200, read=lambda payload=payload: json.dumps({"ok": True, "result": payload}).encode())
                for payload in payloads
            ]
            send_backtest_pdfs(TelegramSettings("123:fake", "-456"), documents,
                               command="shiny-alpha backtest", caption="Synthetic comparison")
        command, *albums = connection.request.call_args_list
        self.assertTrue(command.args[1].endswith("/sendMessage"))
        delivered = []
        for album in albums:
            self.assertTrue(album.args[1].endswith("/sendMediaGroup"))
            kwargs = album.kwargs
            content_type = kwargs["headers"]["Content-Type"]
            message = BytesParser(policy=policy.default).parsebytes(
                f"Content-Type: {content_type}\r\n\r\n".encode() + bytes(kwargs["body"]))
            delivered.extend(part.get_filename() for part in message.iter_parts() if part.get_filename())
        self.assertEqual(delivered, names)

    def test_backtest_cli_sends_once_and_stdout_contains_only_run_folder(self):
        experiment = self.paths.code / "test.toml"
        experiment.write_text("[backtest]\n")
        (self.paths.code / ".env").write_text(
            "SHINY_ALPHA_TELEGRAM_BOT_TOKEN='123:fake'\n"
            "SHINY_ALPHA_TELEGRAM_CHAT_ID=456\n"
            "SHARADAR_API_KEY=unrelated\n",
            encoding="utf-8",
        )
        env = {"SHINY_ALPHA_TELEGRAM_CHAT_ID": "-789", "NUMBA_NUM_THREADS": "8"}
        args = ["--project-root", str(self.paths.root), "backtest", SNAPSHOT,
                "--universe", "all", "--strategy", "momentum", "--allocation", "equal_weight",
                "--experiment", str(experiment)]
        def saved_run(*args, command_line, **kwargs):
            path = self.folder / "manifest.json"
            manifest = json.loads(path.read_text())
            manifest["command_line"] = command_line
            path.write_text(json.dumps(manifest))
            return path

        filenames = ("backtest_report.pdf", "backtest_trades.pdf", "backtest_timing.pdf")
        documents = tuple((name, self.folder / name) for name in filenames)
        with patch.dict("os.environ", env, clear=True), patch(
            "shiny_alpha.backtest.run.run_backtest", side_effect=saved_run
        ), patch("shiny_alpha.reporting.pdf.ensure_pdf_support"), patch(
            "shiny_alpha.reporting.pdf.create_backtest_pdfs", return_value=documents
        ), patch("shiny_alpha.interfaces.cli.send_backtest_pdfs") as send, contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(args), 0)
            self.assertEqual(out.getvalue().splitlines(), [self.paths.get_display_uri(self.folder)])
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0], TelegramSettings("123:fake", "-789"))
            self.assertEqual(send.call_args.args[1], documents)
            command = send.call_args.kwargs["command"]
            self.assertTrue(command.startswith("NUMBA_NUM_THREADS=8 shiny-alpha"))
            self.assertIn("--universe all", command.replace(chr(92) + "\n", " "))
            self.assertNotIn("SHARADAR_API_KEY", os.environ)
            self.assertNotIn("SHINY_ALPHA_TELEGRAM_BOT_TOKEN", os.environ)
            with patch("shiny_alpha.reporting.telegram.read_env", side_effect=AssertionError("Delivery disabled")):
                self.assertEqual(main([*args, "--no-telegram"]), 0)
                self.assertEqual(main([*args, "--no-pdf"]), 0)
            send.assert_called_once()

    def test_failed_backtest_sends_error_even_without_pdf_and_respects_no_telegram(self):
        experiment = self.paths.code / "test.toml"
        experiment.write_text("[backtest]\n")
        path = self.folder / "manifest.json"
        manifest = json.loads(path.read_text())
        error = "BacktestDataError: Unsupported held action for TEST on 2020-01-03: acquisitionelectstock."
        manifest.update(status="failed", error=error)
        path.write_text(json.dumps(manifest))
        args = ["--project-root", str(self.paths.root), "backtest", SNAPSHOT,
                "--universe", "all", "--strategy", "momentum", "--allocation", "equal_weight",
                "--experiment", str(experiment), "--no-pdf"]
        settings = TelegramSettings("123:fake", "456")
        with patch("shiny_alpha.backtest.run.run_backtest", return_value=path), patch(
            "shiny_alpha.interfaces.cli.TelegramSettings.from_environment", return_value=settings
        ) as load_settings, patch("shiny_alpha.interfaces.cli.send_backtest_message") as message, patch(
            "shiny_alpha.interfaces.cli.send_backtest_pdfs", side_effect=AssertionError("Failed run")
        ), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(main(args), 1)
            self.assertIn(error, stderr.getvalue())
            message.assert_called_once()
            self.assertEqual(message.call_args.args[0], settings)
            self.assertIn(error, message.call_args.args[1])
            self.assertIn("shiny-alpha", message.call_args.args[1])
            self.assertEqual(main([*args, "--no-telegram"]), 1)
            load_settings.assert_called_once()
            message.assert_called_once()
