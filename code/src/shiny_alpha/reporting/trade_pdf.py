"""A monthly-only PDF of portfolio holdings and trade activity."""

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import os
from pathlib import Path
import tempfile
from xml.sax.saxutils import escape

from shiny_alpha.data.ingestion import write_json
from shiny_alpha.reporting.analysis import file_hash, load_backtest_report, select_backtest
from shiny_alpha.reporting.trade_analysis import (
    analyze_trades, monthly_macro_decisions, monthly_portfolio, monthly_trade_activity,
)


TRADE_REPORT = "backtest_trades.pdf"


def _percent(value):
    return "-" if value is None else f"{value:.2%}"


def _shares(value):
    return f"{value:,.4f}".rstrip("0").rstrip(".")


def _macro_percent(decision, key):
    try:
        value = Decimal(str(decision.get(key)))
    except InvalidOperation:
        return "-"
    return f"{value:.2f}%" if value.is_finite() else "-"


def _build_trade_pdf(report, target, generated, analysis):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import KeepTogether, LongTable, Paragraph, SimpleDocTemplate, TableStyle

    page_width, page_height = A4
    margin = 34
    navy = colors.HexColor("#142D46")
    muted = colors.HexColor("#53687A")
    light = colors.HexColor("#EEF4F7")
    pale = colors.HexColor("#F6F8FA")
    teal = colors.HexColor("#087E82")
    title_style = ParagraphStyle("Monthly title", fontName="Helvetica-Bold", fontSize=19, leading=24,
                                 textColor=navy, spaceAfter=7, keepWithNext=True)
    note_style = ParagraphStyle("Monthly note", fontSize=8, leading=11, textColor=muted,
                                spaceAfter=11, keepWithNext=True)
    month_style = ParagraphStyle("Month", fontName="Helvetica-Bold", fontSize=10.5, leading=14, textColor=navy)
    metrics_style = ParagraphStyle("Metrics", fontSize=8, leading=11, textColor=navy)
    header_style = ParagraphStyle("Monthly header", fontName="Helvetica-Bold", fontSize=7.5, leading=10,
                                  textColor=colors.white)
    cell_style = ParagraphStyle("Monthly position", fontSize=8, leading=10.5, textColor=navy)

    def trade_cell(events, *, carried=False, exits=False):
        lines = ["Carried in"] if carried and not events else []
        for event in sorted(events, key=lambda item: item.date):
            line = f"{event.date.isoformat()} | {_shares(event.quantity)} sh"
            if event.split_from is not None:
                line = (f"{event.date.isoformat()} | split | "
                        f"{_shares(event.split_from)} to {_shares(event.quantity)} sh")
            elif event.received:
                line += " received"
            if exits:
                result = event.net_return
                if result is None:
                    line += " | -"
                else:
                    color = "#176044" if result >= 0 else "#9C3135"
                    line += f' | <font color="{color}"><b>{result:+.2%}</b></font>'
            lines.append(line)
        return Paragraph("<br/>".join(lines) or "-", cell_style)

    config = report.manifest["configuration"]
    mode = config.get("sizing_mode", "compound").replace("_", " ")
    if config.get("strategy") == "momentum" and "lookback_months" in config:
        mode += f" | {config['lookback_months']} months"
    macro_mode = config.get("macro_regime", "off")
    fixed = config.get("sizing_mode") == "fixed_notional"
    monthly_label, monthly_format = "Total return", "+.2%"
    if fixed:
        if report.manifest.get("execution_model") == "next_open":
            monthly_label, monthly_format = "Net P&L (USD)", "+,.2f"
        else:
            monthly_label = "P&L / daily budget"
    notes = (
        "Positions use the last recorded close. Closing value is each stock's market value in USD. "
        "Net exit returns include allocated buy and sell fees. "
        "Volatility is annualized from daily portfolio returns in the month. A dash means unavailable."
    )
    if macro_mode != "off":
        notes += " Macro figures are the saved inputs in force at the first recorded session of the month."
    if fixed:
        notes += " Daily returns adjust for external funding."
    story = [Paragraph(escape(f"Monthly portfolio holdings | {mode}"), title_style),
             Paragraph(escape(notes), note_style)]

    months = monthly_portfolio(report)
    macro = monthly_macro_decisions(months, report.decisions)
    activity = monthly_trade_activity(analysis.fills, analysis.corporate_exits, report.actions)
    carried = set()
    for month in months:
        monthly_activity = activity.get(month.date.replace(day=1), {})
        closing = {ticker: (quantity, weight, value) for ticker, quantity, weight, value in month.positions}
        symbols = [*closing, *sorted(monthly_activity.keys() - closing.keys())]
        context = macro.get(month.date, {})
        macro_label = {"ridge": " | Ridge forecast", "arima": " | ARIMA forecast"}.get(context.get("macro_mode"), "")
        stats = (f"<b>Equity</b> &#36;{month.equity:,.2f} &nbsp;&nbsp; "
                 f"<b>Cash</b> &#36;{month.cash:,.2f} ({_percent(month.cash_weight)}) &nbsp;&nbsp; "
                 f"<b>Annualized volatility</b> {_percent(month.annualized_volatility)}<br/>"
                 f'<b>Inflation YoY</b> {_macro_percent(context, "macro_inflation_value")} &nbsp;&nbsp; '
                 f'<b>Fed funds rate</b> {_macro_percent(context, "macro_rate_value")}{macro_label}')
        monthly_value = report.monthly.get((month.date.year, month.date.month), {}).get("equity")
        result = "-" if monthly_value is None else format(monthly_value, monthly_format)
        heading = f"{month.date:%B %Y} | Close {month.date.isoformat()} | {monthly_label} {result}"
        rows = [
            [Paragraph(escape(heading), month_style), "", "", "", "", ""],
            [Paragraph(stats, metrics_style), "", "", "", "", ""],
            [Paragraph(label, header_style) for label in
             ("Symbol", "Closing shares", "Closing weight", "Closing value $",
              "Entries / share changes", "Exits and net return")],
        ]
        for ticker in symbols:
            shares, weight, value = closing.get(ticker, (Decimal(0), Decimal(0), Decimal(0)))
            events = monthly_activity.get(ticker)
            rows.append([Paragraph(escape(ticker), cell_style), _shares(shares), _percent(weight), f"{value:,.2f}",
                         trade_cell(events.entries if events else (), carried=ticker in carried),
                         trade_cell(events.exits if events else (), exits=True)])
        if not symbols:
            rows.append([Paragraph("Cash only", cell_style), "", "", "", "", ""])

        leading_widths = [53, 65, 70, 73, 132]
        grid = LongTable(rows, colWidths=[*leading_widths, page_width - 2 * margin - 12 - sum(leading_widths)],
                         repeatRows=3, splitInRow=1, hAlign="LEFT", spaceAfter=12)
        grid.setStyle(TableStyle([
            ("SPAN", (0, 0), (-1, 0)),
            ("SPAN", (0, 1), (-1, 1)),
            ("BACKGROUND", (0, 0), (-1, 1), light),
            ("BACKGROUND", (0, 2), (-1, 2), navy),
            ("ROWBACKGROUNDS", (0, 3), (-1, -1), [colors.white, pale]),
            ("TEXTCOLOR", (1, 3), (3, -1), navy),
            ("FONTSIZE", (1, 3), (3, -1), 8),
            ("ALIGN", (1, 3), (3, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("LINEBELOW", (0, -1), (-1, -1), .4, light),
        ]))
        story.append(KeepTogether([grid]))
        carried = set(closing)

    def decor(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 8)
        canvas.setFillColor(navy)
        canvas.drawString(margin, page_height - 23, "SHINY ALPHA / MONTHLY HOLDINGS")
        canvas.setStrokeColor(teal)
        canvas.line(margin, page_height - 29, page_width - margin, page_height - 29)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(muted)
        canvas.drawString(margin, 20, f"Generated {generated} | USD")
        canvas.drawRightString(page_width - margin, 20, str(doc.page))
        canvas.restoreState()

    doc = SimpleDocTemplate(str(target), pagesize=A4, leftMargin=margin, rightMargin=margin, topMargin=38,
                            bottomMargin=32, title=f"Monthly portfolio holdings | {mode}",
                            author="Shiny Alpha", pageCompression=1)
    doc.build(story, onFirstPage=decor, onLaterPages=decor)


def create_trade_pdf(paths, snapshot, run="latest", output=None, emit=print):
    folder = select_backtest(paths, snapshot, run)
    report = load_backtest_report(folder)
    analysis = analyze_trades(report)
    target = Path(output).expanduser().resolve() if output is not None else folder / TRADE_REPORT
    if target.suffix.lower() != ".pdf":
        raise ValueError("Trade report output must have a .pdf extension.")
    target.parent.mkdir(parents=True, exist_ok=True)
    generated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    descriptor, filename = tempfile.mkstemp(prefix=".shiny-alpha-trades-", suffix=".pdf", dir=target.parent)
    os.close(descriptor)
    temporary = Path(filename)
    try:
        _build_trade_pdf(report, temporary, generated, analysis)
        if any(file_hash(folder / name) != digest for name, digest in report.hashes.items()):
            raise ValueError("Saved inputs changed during trade report generation.")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    write_json(target.with_suffix(".provenance.json"), {
        "schema_version": 1, "report_type": "saved_backtest_trades_pdf", "generated_at": generated,
        "experiment_id": folder.name, "source_snapshot": snapshot,
        "input_sha256": report.hashes,
        "pdf_sha256": file_hash(target),
    })
    emit(f"Trade PDF: {paths.get_display_uri(target)}")
    return target
