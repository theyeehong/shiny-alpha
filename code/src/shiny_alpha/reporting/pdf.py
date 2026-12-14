"""Offline, vector PDF reports from reconciled saved experiment ledgers."""

from datetime import date, datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import tempfile
from time import perf_counter
from xml.sax.saxutils import escape

from shiny_alpha.reporting.analysis import file_hash, load_backtest_report, select_backtest
from shiny_alpha.reporting.capital_growth import capital_growth_drawing, load_growth_context


def _usd(value):
    return f"${value:,.2f}"


def _pct(value):
    return "n/a" if value is None else f"{0 if abs(value) < 0.0005 else value:.1%}"


def _text(value):
    return escape(str(value).replace("\u2013", "-").replace("\u2014", "-").replace("\u2011", "-"))


def ensure_pdf_support():
    """Fail before a long simulation if the default PDF dependency is missing."""
    try:
        from reportlab.pdfgen import canvas
    except ImportError as error:
        raise RuntimeError('Automatic PDF support requires ReportLab. From code/, install: python -m pip install -e ".[research,reports]". Use --no-pdf to run without a PDF.') from error


def _build_pdf(data, output, generated, reports, growth_context):
    try:
        import reportlab
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER, TA_LEFT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.platypus import BaseDocTemplate, Frame, PageTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
        from reportlab.graphics.shapes import Drawing, String, Line
        from reportlab.graphics.charts.lineplots import LinePlot
        from reportlab.graphics.charts.barcharts import VerticalBarChart, HorizontalBarChart
    except ImportError as error:
        raise RuntimeError('PDF support is optional. From code/, install: python -m pip install -e ".[reports]"') from error
    navy, teal, red = colors.HexColor("#142D46"), colors.HexColor("#087E82"), colors.HexColor("#B9414F")
    muted, pale, grid = colors.HexColor("#53687A"), colors.HexColor("#F1F5F8"), colors.HexColor("#DCE5EC")
    width, height = A4
    w = width - 84
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle("SA_Title", fontName="Helvetica-Bold", fontSize=27, leading=31, textColor=navy, spaceAfter=10))
    styles.add(ParagraphStyle("SA_H1", fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=navy, spaceAfter=10))
    styles.add(ParagraphStyle("SA_H2", fontName="Helvetica-Bold", fontSize=11, leading=15, textColor=navy, spaceBefore=12, spaceAfter=6, keepWithNext=True))
    styles.add(ParagraphStyle("SA_Body", fontName="Helvetica", fontSize=9, leading=13, textColor=navy, spaceAfter=7))
    styles.add(ParagraphStyle("SA_Small", fontName="Helvetica", fontSize=7.8, leading=10.5, textColor=muted, spaceAfter=6))
    styles.add(ParagraphStyle("SA_Assumption", parent=styles["SA_Small"], spaceAfter=3))
    styles.add(ParagraphStyle("SA_Cell", fontName="Helvetica", fontSize=8, leading=10.5, textColor=navy))
    styles.add(ParagraphStyle("SA_Head", parent=styles["SA_Cell"], fontName="Helvetica-Bold", textColor=colors.white))
    styles.add(ParagraphStyle("SA_Hash", fontName="Courier", fontSize=7, leading=10.5, textColor=navy))
    styles.add(ParagraphStyle("SA_CardLabel", fontName="Helvetica", fontSize=8, leading=11, textColor=muted))
    styles.add(ParagraphStyle("SA_CardValue", fontName="Helvetica-Bold", fontSize=21, leading=27, textColor=navy))
    p = lambda text, style="SA_Body": Paragraph(_text(text), styles[style])
    story = []
    def heading(text):
        story.append(p(text, "SA_H2"))
    def paragraph(text, small=False):
        story.append(p(text, "SA_Small" if small else "SA_Body"))
    def new_page(title, description=""):
        if story:
            story.append(PageBreak())
        story.append(p(title, "SA_H1"))
        if description:
            paragraph(description)
    def table(rows, widths=None, header=True, small=False):
        converted = [[cell if isinstance(cell, Paragraph) else p(cell, "SA_Head" if header and i == 0 else "SA_Cell")
                      for cell in row] for i, row in enumerate(rows)]
        result = Table(converted, colWidths=widths, repeatRows=1 if header else 0, hAlign="LEFT")
        commands = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 4 if small else 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4 if small else 5),
                    ("LINEBELOW", (0, -1), (-1, -1), 0.5, grid)]
        if header:
            commands += [("BACKGROUND", (0, 0), (-1, 0), navy),
                         ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, pale])]
        else:
            commands += [("ROWBACKGROUNDS", (0, 0), (-1, -1), [colors.white, pale])]
        result.setStyle(TableStyle(commands))
        story.append(result)
        return result
    def line_chart(series, labels, chart_height=190, percent=False, bounds=None):
        drawing = Drawing(w, chart_height)
        plot = LinePlot()
        plot.x, plot.y, plot.width, plot.height = 53, 28, w - 66, chart_height - 55
        plot.data = [[(day.toordinal(), value) for day, value in values] for values in series]
        for index, label in enumerate(labels):
            color = (teal, muted, red)[index % 3]
            plot.lines[index].strokeColor = color
            plot.lines[index].strokeWidth = 1.35
            if index == 1:
                plot.lines[index].strokeDashArray = [3, 2]
            drawing.add(Line(53 + index * 217, chart_height - 10, 67 + index * 217, chart_height - 10, strokeColor=color, strokeWidth=2))
            drawing.add(String(72 + index * 217, chart_height - 13, label, fontName="Helvetica", fontSize=8, fillColor=color))
        all_x = [x for values in plot.data for x, _ in values]
        plot.xValueAxis.valueMin, plot.xValueAxis.valueMax = min(all_x), max(all_x)
        first, last = date.fromordinal(min(all_x)), date.fromordinal(max(all_x))
        if (last - first).days < 730:
            steps = sorted(set([min(all_x), (min(all_x) + max(all_x)) // 2, max(all_x)]))
            plot.xValueAxis.labelTextFormat = lambda n: date.fromordinal(round(n)).strftime("%d %b %y")
        else:
            interval = max(1, math.ceil((last.year - first.year) / 6))
            steps = [date(year, 1, 1).toordinal() for year in range(first.year, last.year + 1)
                     if year % interval == 0 and min(all_x) <= date(year, 1, 1).toordinal() <= max(all_x)]
            if not steps or steps[0] - min(all_x) > 365:
                steps.insert(0, min(all_x))
            plot.xValueAxis.labelTextFormat = lambda n: str(date.fromordinal(round(n)).year)
        plot.xValueAxis.valueSteps = steps
        if bounds:
            plot.yValueAxis.valueMin, plot.yValueAxis.valueMax = bounds
        plot.yValueAxis.labelTextFormat = (lambda n: f"{n:.0%}") if percent else (lambda n: f"{n:,.0f}")
        plot.yValueAxis.maximumTicks = 5
        for axis in (plot.xValueAxis, plot.yValueAxis):
            axis.strokeColor = grid
            axis.tickStrokeColor = grid
            axis.labels.fontName = "Helvetica"
            axis.labels.fontSize = 7.5
            axis.labels.fillColor = muted
        plot.yValueAxis.visibleGrid = True
        plot.yValueAxis.gridStrokeColor = grid
        plot.yValueAxis.gridStrokeWidth = 0.35
        drawing.add(plot)
        story.append(drawing)
    def bar_chart(labels, values, chart_height=155, horizontal=False):
        drawing = Drawing(w, chart_height)
        plot = HorizontalBarChart() if horizontal else VerticalBarChart()
        plot.x, plot.y = (90 if horizontal else 45), 27
        plot.width, plot.height = w - plot.x - 20, chart_height - 40
        plot.data = [values or [0]]
        plot.categoryAxis.categoryNames = labels or ["None"]
        plot.categoryAxis.labels.fontName = "Helvetica"
        plot.categoryAxis.labels.fontSize = 7.5
        plot.categoryAxis.labels.fillColor = muted
        plot.valueAxis.labels.fontName = "Helvetica"
        plot.valueAxis.labels.fontSize = 7.5
        plot.valueAxis.labels.fillColor = muted
        plot.valueAxis.valueMin = 0
        plot.valueAxis.valueMax = max(max(values, default=0) * 1.15, 1)
        plot.valueAxis.maximumTicks = 5
        plot.valueAxis.visibleGrid = True
        plot.valueAxis.gridStrokeColor = grid
        plot.valueAxis.gridStrokeWidth = 0.35
        plot.valueAxis.strokeColor = grid
        plot.categoryAxis.strokeColor = grid
        plot.bars[0].fillColor = teal
        plot.bars[0].strokeColor = None
        drawing.add(plot)
        story.append(drawing)
    def header(canvas, doc):
        canvas.saveState()
        canvas.setFillColor(navy)
        canvas.setFont("Helvetica-Bold", 9)
        canvas.drawString(42, height - 31, "SHINY ALPHA / RESEARCH")
        canvas.setFillColor(muted)
        canvas.setFont("Helvetica", 8)
        canvas.drawRightString(width - 42, height - 31, "SAVED BACKTEST / USD")
        canvas.setStrokeColor(teal)
        canvas.setLineWidth(1.3)
        canvas.line(42, height - 41, width - 42, height - 41)
        canvas.setStrokeColor(grid)
        canvas.setLineWidth(0.5)
        canvas.line(42, 34, width - 42, 34)
        canvas.setFillColor(muted)
        canvas.setFont("Helvetica", 7)
        canvas.drawString(42, 22, f"Completed experiment {data.folder.name}")
        canvas.drawRightString(width - 42, 22, f"{doc.page}")
        canvas.restoreState()
    config, diag, metrics = data.manifest["configuration"], data.diagnostics, data.metrics
    def finish(title):
        doc=BaseDocTemplate(str(output),pagesize=A4,leftMargin=42,rightMargin=42,topMargin=59,bottomMargin=44,
            title=title,author='Shiny Alpha',pageCompression=1)
        frame=Frame(doc.leftMargin,doc.bottomMargin,doc.width,doc.height,leftPadding=0,rightPadding=0,topPadding=0,bottomPadding=0)
        doc.addPageTemplates(PageTemplate(id='report',frames=[frame],onPage=header))
        doc.build(story)
        return reportlab.Version
    if config.get('sizing_mode')=='fixed_notional':
        from shiny_alpha.reporting.sizing_pdf import sizing_pages,price_calendar_page
        if config["strategy"] == "momentum":
            paragraph(f"Momentum lookback {config['lookback_months']} months", True)
        sizing_pages(reports,story,new_page,paragraph,table,line_chart,w)
        price_calendar_page(data,story,new_page,paragraph,w)
        new_page('Fixed-notional provenance and assumptions',f"Snapshot {data.manifest['source_run_id']} | Experiment {data.folder.name} | Generated {generated}")
        paragraph(f"Independent cash/share replay: {data.manifest.get('accounting',{}).get('status','not recorded')}. funding.csv records budget resets and any other external cash adjustments. This research scenario assumes unlimited funding.")
        table([['Setting','Value'],*[ [key,str(value)] for key,value in config.items()]], [w*.4,w*.6],small=True)
        new_page('Fixed-notional assumptions and fees')
        for item in data.manifest.get('assumptions',[]):paragraph('- '+item,True)
        for item in data.manifest.get('research_warnings',[]):paragraph('- '+item,True)
        table([['Fee parameter','Value'],*[[key,str(value)] for key,value in data.manifest.get('fee_parameters',{}).items()]],[w*.5,w*.5],small=True)
        strategy_name = config["strategy"].replace("_", " ").title()
        return finish(f"Shiny Alpha - {strategy_name} fixed-notional research")
    strategy, benchmark = metrics["strategy_estimated_after_costs"], metrics["benchmark_gross_total_return"]
    trading, initial = metrics["trading"], diag["initial_capital"]
    dates = [row["date"] for row in data.equity]
    anchor = dates[0] - timedelta(days=1)
    strategy_curve = [(anchor, initial)] + [(row["date"], row["equity"]) for row in data.equity]
    benchmark_curve = [(anchor, initial)] + [(row["date"], row["benchmark_equity"]) for row in data.equity]
    years = sorted(data.annual)
    strategy_label = config.get("strategy", "momentum").replace("_", " ").title()
    universe_label = {"all": "All eligible equities", "sp500": "Historical S&P 500"}.get(config.get("universe", "all"), config.get("universe"))
    story.append(p(f"{strategy_label} research report", "SA_Title"))
    paragraph(f"{config['allocation'].replace('_', ' ').title()} allocation | {metrics['start']} to {metrics['end']} | {metrics['sessions']:,} sessions")
    paragraph(f"Universe: {universe_label} | Strategy: {config.get('strategy', 'momentum')}", True)
    if config.get("strategy") == "momentum" and "lookback_months" in config:
        paragraph(f"Momentum lookback {config['lookback_months']} months", True)
    if data.manifest.get('execution_model')=='close_to_open':
        paragraph('IDEALIZED CLOSE SIZING | Close entry / next-open exit; whole shares; same-day cash reuse.',True)
    paragraph(f"Completed run: {data.folder.name} | Snapshot: {data.manifest['source_run_id']}", True)
    cards = [("ENDING EQUITY", _usd(strategy["final_equity"])), ("TOTAL RETURN", _pct(strategy["total_return"])),
             ("MAXIMUM DRAWDOWN", _pct(strategy["max_drawdown"])), ("ANNUALIZED RETURN", _pct(strategy["cagr"])),
             ("RECORDED FEES", _usd(trading["fees_usd"])), ("ENDING CASH", _usd(diag["final_cash"]))]
    card_rows = []
    for offset in (0, 3):
        card_rows.append([[p(label, "SA_CardLabel"), p(value, "SA_CardValue")] for label, value in cards[offset:offset + 3]])
    card_table = Table(card_rows, colWidths=[w / 3] * 3)
    card_table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), pale), ("BOX", (0, 0), (-1, -1), 0.6, grid),
        ("INNERGRID", (0, 0), (-1, -1), 0.6, colors.white), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 9), ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ("LEFTPADDING", (0, 0), (-1, -1), 10)]))
    story.append(card_table)
    heading("What the saved ledgers establish")
    paragraph(f"Starting capital of {_usd(initial)} ended at {_usd(strategy['final_equity'])}. The gross {config['benchmark']} reference ended at {_usd(benchmark['final_equity'])}. This run's return is a result under its recorded assumptions, not a validated deployable strategy.")
    if diag["cash_only_since"] and data.manifest.get('execution_model')=='close_to_open':
        paragraph(f"Ending flat is required by the overnight schedule: there is no final-session closing purchase. The saved run has {diag['trailing_cash_sessions']:,} trailing cash-only closing observations; earlier cash-only periods can also reflect unaffordable entries. See the rejection and target diagnostics.")
    elif diag["cash_only_since"]:
        paragraph(f"The account held no securities from {diag['cash_only_since']} through the end ({diag['trailing_cash_sessions']:,} sessions). The last filled order was {diag['last_fill'] or 'never'}. The final decision assigned zero shares to {diag['last_zero_targets']} of {diag['last_target_count']} selections.")
    else:
        paragraph(f"Average invested exposure was {_pct(diag['average_invested_fraction'])}. {diag['zero_targets']:,} of {diag['target_count']:,} selected targets were zero shares under the whole-share sizing rules.")
    paragraph("Costs are already included in ending equity. Adding their totals back would not reconstruct a zero-cost strategy, because changing costs also changes future position sizes and trades.", True)

    new_page("Capital growth and macro conditions",
             "The portfolio, inflation, fed funds rate and 10-year minus 3-month Treasury spread share one date axis.")
    story.append(capital_growth_drawing(w, strategy_curve, benchmark_curve, config["benchmark"], growth_context))
    if growth_context.rate_caption:
        paragraph(f"Inflation and fed funds rate: {growth_context.rate_caption.lower()}. Values are shown from the date available to the report.", True)
    if growth_context.spread_caption:
        paragraph(f"Yield curve: {growth_context.spread_caption.lower()}. Shading marks periods when the spread was below zero.", True)
    if growth_context.snapshot is not None:
        paragraph(f"Supplemental observations use local FRED/ALFRED snapshot {growth_context.snapshot.snapshot} "
                  "and the vintage available through the prior calendar day. Gaps indicate unavailable observations.", True)

    new_page("Performance and risk", "Strategy statistics are estimated after recorded costs and withholding. The benchmark is gross total return.")
    rows = [["Metric", "Strategy", f"{config['benchmark']} reference"]]
    for label, key, formatter in (("Ending equity", "final_equity", _usd), ("Total return", "total_return", _pct),
            ("CAGR", "cagr", _pct), ("Annualized daily volatility", "annualized_volatility", _pct),
            ("Sharpe ratio (risk-free rate = 0)", "sharpe_risk_free_zero", lambda v: "n/a" if v is None else f"{v:.2f}"),
            ("Maximum drawdown", "max_drawdown", _pct)):
        rows.append([label, formatter(strategy[key]), formatter(benchmark[key])])
    table(rows, [w * .48, w * .26, w * .26])
    heading("Equity in USD - linear scale")
    line_chart([strategy_curve, benchmark_curve], ["Strategy", config["benchmark"]], 175)
    heading("Drawdown from the prior equity peak")
    curves = [[(anchor, 0)] + list(zip(dates, data.drawdowns[field])) for field in ("equity", "benchmark_equity")]
    line_chart(curves, ["Strategy", config["benchmark"]], 175, percent=True,
               bounds=(min(-0.05, math.floor(min(strategy["max_drawdown"], benchmark["max_drawdown"]) * 10) / 10), 0))
    paragraph("Both curves and drawdowns include initial capital before the first simulated session. The starting marker is an accounting anchor, not an additional trading observation. Volatility and Sharpe annualize daily returns with 252 sessions; CAGR uses elapsed calendar time.", True)

    new_page("Calendar returns", "Monthly strategy returns include the first session's costs. Annual columns compare strategy and gross benchmark over the same available observations.")
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    cells = [["Year", *months, "Year", config["benchmark"]]]
    for year in years:
        cells.append([str(year), *[_pct(data.monthly.get((year, month), {}).get("equity")) for month in range(1, 13)],
                      _pct(data.annual[year]["equity"]), _pct(data.annual[year]["benchmark_equity"])])
    heatmap = Table(cells, colWidths=[32] + [32] * 12 + [(w - 416) / 2] * 2, rowHeights=17.5, repeatRows=1)
    commands = [("FONTNAME", (0, 0), (-1, -1), "Helvetica"), ("FONTSIZE", (0, 0), (-1, -1), 6.8),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("BACKGROUND", (0, 0), (-1, 0), navy),
        ("BACKGROUND", (0, 1), (0, -1), pale), ("BACKGROUND", (13, 1), (-1, -1), pale),
        ("INNERGRID", (0, 0), (-1, -1), .4, colors.white), ("LEFTPADDING", (0, 0), (-1, -1), 1),
        ("RIGHTPADDING", (0, 0), (-1, -1), 1)]
    for row_index, year in enumerate(years, 1):
        for month in range(1, 13):
            value = data.monthly.get((year, month), {}).get("equity")
            color = pale if value is None else colors.linearlyInterpolatedColor(colors.white, teal if value >= 0 else red, 0, 1, min(abs(value) / .15, 1))
            commands += [("BACKGROUND", (month, row_index), (month, row_index), color)]
            if value is not None and abs(value) > .09:
                commands += [("TEXTCOLOR", (month, row_index), (month, row_index), colors.white)]
    heatmap.setStyle(TableStyle(commands))
    story.append(heatmap)
    paragraph("Teal = gain; red = loss. Colour intensity caps at +/-15% monthly; printed values retain the actual return. n/a = no observations or no positive starting capital. First/last calendar periods can be partial; see the exact date range above. Returns compound rather than add.", True)
    valid_months = [(key, row["equity"]) for key, row in data.monthly.items() if row["equity"] is not None]
    if valid_months:
        best, worst = max(valid_months, key=lambda pair: pair[1]), min(valid_months, key=lambda pair: pair[1])
        table([["Monthly observation", "Result"],
               [f"Best: {best[0][0]}-{best[0][1]:02d}", _pct(best[1])],
               [f"Worst: {worst[0][0]}-{worst[0][1]:02d}", _pct(worst[1])]], [w * .7, w * .3], small=True)

    if data.price_returns is not None:
        series=data.price_returns
        new_page('Overnight price returns - no costs','Capital-independent, split-adjusted price exposure. Account size, whole shares, cash depletion, fees and slippage do not constrain this series. Dividends and other distributions are excluded.')
        price_years=sorted(series.annual)
        price_cells=[['Year',*months,'Year']]
        for year in price_years:
            price_cells.append([str(year),*[_pct(series.monthly.get((year,month))) for month in range(1,13)],_pct(series.annual[year])])
        price_table=Table(price_cells,colWidths=[32]+[32]*12+[w-416],rowHeights=17.5,repeatRows=1)
        styling=[('FONTNAME',(0,0),(-1,-1),'Helvetica'),('FONTSIZE',(0,0),(-1,-1),6.8),
            ('ALIGN',(0,0),(-1,-1),'CENTER'),('VALIGN',(0,0),(-1,-1),'MIDDLE'),
            ('TEXTCOLOR',(0,0),(-1,0),colors.white),('BACKGROUND',(0,0),(-1,0),navy),
            ('BACKGROUND',(0,1),(0,-1),pale),('BACKGROUND',(-1,1),(-1,-1),pale),
            ('INNERGRID',(0,0),(-1,-1),.4,colors.white)]
        for index,year in enumerate(price_years,1):
            for month in range(1,13):
                value=series.monthly.get((year,month))
                color=pale if value is None else colors.linearlyInterpolatedColor(colors.white,teal if value>=0 else red,0,1,min(abs(value)/.15,1))
                styling.append(('BACKGROUND',(month,index),(month,index),color))
                if value is not None and abs(value)>.09:
                    styling.append(('TEXTCOLOR',(month,index),(month,index),colors.white))
        price_table.setStyle(TableStyle(styling))
        story.append(price_table)
        paragraph('Each overnight uses next-session split-adjusted open / prior split-adjusted close - 1. Desired positive basket weights are normalized to 100%, regardless of filled or rejected orders. Returns compound by exit month/year, including weekend and holiday gaps. Colour intensity caps at +/-15%; printed values retain the actual return.',True)
        paragraph('This is price-only theoretical exposure, not a fee-free replay of the funded portfolio and not total return. Source rounding and daily prices do not establish executable auction fills. Partial boundary periods remain partial.',True)
    elif data.price_returns_error:
        paragraph('Capital-independent price calendar unavailable: '+data.price_returns_error,True)

    new_page("Trading costs and cash flows", "Recorded charges reconcile to the saved order and action ledgers. These are scenario costs, not historical broker statements.")
    heading("Fee components - USD")
    components = sorted(diag["fee_components"].items(), key=lambda pair: pair[1])
    bar_chart([name.replace('_', ' ').title() for name, _ in components], [value for _, value in components], 165, True)
    heading("Fees paid by calendar year - USD")
    labels = [str(year) if index % 5 == 0 or index == len(years) - 1 else "" for index, year in enumerate(years)]
    bar_chart(labels, [diag["fees_by_year"].get(year, 0) for year in years], 145)
    table([["Recorded item", "Amount / count"],
        ["Filled / rejected orders", f"{trading['filled_orders']:,} / {trading['rejected_orders']:,}"],
        ["Broker / regulatory fees", _usd(trading["fees_usd"])],
        ["Estimated adverse slippage", _usd(trading["slippage_usd"])],
        ["Gross cash dividends / withholding", f"{_usd(trading['gross_dividends_usd'])} / {_usd(trading['withholding_usd'])}"],
        ["Absolute traded notional (buys + sells)", _usd(trading["traded_notional_usd"])],
        ["Cumulative fees / initial capital", _pct(trading["fees_usd"] / initial)]], [w * .65, w * .35], small=True)
    paragraph("Slippage is already embedded in simulated fill prices; fees and withholding are already debited. These figures are not independent losses to subtract again. Fee totals alone do not explain the entire return and do not measure a no-fee counterfactual. Cash acquisition proceeds are corporate-action consideration, not dividends.", True)
    if diag["rejections"]:
        heading("Rejected orders")
        table([["Reason", "Count"], *[[reason, count] for reason, count in sorted(diag["rejections"].items())]], [w * .8, w * .2], small=True)

    new_page("Exposure and trading feasibility", "Whole-share constraints can turn a ranked selection into a zero-share target. Cash exposure is measured from the saved portfolio marks.")
    heading("Invested portfolio fraction")
    line_chart([list(zip(dates, diag["exposures"]))], ["Positions value / equity"], 165, percent=True, bounds=(0, 1.05))
    heading("Filled orders by calendar year")
    bar_chart(labels, [diag["fills_by_year"].get(year, 0) for year in years], 130)
    table([["Diagnostic", "Observed"], ["Average daily invested exposure", _pct(diag["average_invested_fraction"])],
        ["Cash-only sessions / total sessions", f"{diag['cash_only_sessions']:,} / {metrics['sessions']:,}"],
        ["Selected targets assigned zero shares", f"{diag['zero_targets']:,} / {diag['target_count']:,}"],
        ["Last filled order", diag["last_fill"] or "None"],
        ["Final decision: zero targets / selections", f"{diag['last_zero_targets']} / {diag['last_target_count']} ({diag['final_decision'] or 'none'})"]], [w * .62, w * .38], small=True)
    heading("Ending portfolio")
    final_rows = [["Security", "Shares", "Marked value"]]
    final_rows += [[row["ticker"], f"{row['quantity']:,.6g}", _usd(row["market_value"])] for row in diag["final_holdings"]]
    final_rows += [["Cash", "-", _usd(diag["final_cash"])]]
    table(final_rows, [w * .45, w * .25, w * .3], small=True)
    if data.manifest.get('execution_model')=='close_to_open':
        paragraph('Closing targets use the final close plus modeled fees/slippage. Unaffordable whole-share entries are logged as rejections. A cash-only tail has no modeled interest; the final session deliberately has no new close entry.',True)
    else:
        paragraph("A flat, cash-only tail has no market exposure in this model and earns no cash interest. It is not evidence of stability while invested. Ranked zero-share targets remain in targets.csv; the engine does not resize them using future opening prices. Unheld zero targets create no orders.", True)

    new_page("Configuration and provenance", "This report reads saved artifacts only. It does not redownload data, rerun the strategy, or change the experiment's source files.")
    table([["Saved identity", "Value"], ["Experiment", data.folder.name], ["Snapshot", data.manifest["source_run_id"]],
        ["Normalization", data.manifest.get("normalization_id", "Not recorded")],
        ["PDF generated (UTC)", generated], ["Input verification", f"{len(data.hashes)} saved files hashed; equity, metrics, cash and trading totals reconciled"]], [w * .31, w * .69], small=True)
    heading("Experiment settings")
    items = list(config.items())
    config_rows = [["Parameter", "Value", "Parameter", "Value"]]
    for index in range(0, len(items), 2):
        row = []
        for key, value in items[index:index + 2]:
            row += [key.replace('_', ' '), json.dumps(value) if isinstance(value, (list, dict)) else str(value)]
        config_rows.append(row + (["", ""] if len(row) == 2 else []))
    table(config_rows, [w * .23, w * .27, w * .23, w * .27], small=True)
    heading("SHA-256 of report inputs")
    hash_rows = [["Artifact", "SHA-256"]]
    for name, digest in data.hashes.items():
        hash_rows.append([name, Paragraph(_text(digest), styles["SA_Hash"])])
    table(hash_rows, [w * .3, w * .7], small=True)

    new_page("Model assumptions and data warnings", "The following text is carried from this experiment's saved manifest, rather than inferred from the plotted performance.")
    heading("Research-check warnings retained with the run")
    for item in data.manifest.get("research_warnings", []) or ["No research-check warnings recorded."]:
        paragraph("- " + item, True)
    heading("Accounting and execution assumptions")
    for index, item in enumerate(data.manifest.get("assumptions", []), 1):
        story.append(p(f"{index}. {item}", "SA_Assumption"))
    heading("Corporate-action ledger counts")
    paragraph("; ".join(f"{key}: {value}" for key, value in sorted(diag["action_counts"].items())) or "No corporate-action rows.", True)
    paragraph("Rounding diagnostics in actions.csv do not create cash or shares. Unsupported held events still stop a run; only a completed manifest is accepted by this report generator.", True)

    new_page("Fee scenario and reading notes", "These inputs are copied from the saved run. Current external prices, tax treatment and broker rules are not looked up by this reporting command.")
    fee_rows = [["Fee parameter", "Recorded value"]] + [[key.replace('_', ' '), value] for key, value in data.manifest.get("fee_parameters", {}).items()]
    table(fee_rows, [w * .6, w * .4], small=True)
    heading("Fee assumptions")
    for key, value in data.manifest.get("fee_assumptions", {}).items():
        paragraph(f"{key.replace('_', ' ').title()}: {value}", True)
    heading("How to interpret the statistics")
    paragraph("CAGR describes compounded growth over the full calendar interval. Maximum drawdown measures the largest decline from a prior equity peak. Sharpe uses daily returns and a zero risk-free rate; a constant return series is reported as n/a. Long cash-only periods can materially change full-period volatility and Sharpe.", True)
    paragraph("The benchmark is a gross adjusted-price reference, while the strategy pays configured fees, slippage and withholding. Ending holdings are marked, not force-liquidated. No round-trip win rate or closed-trade profit attribution is inferred from order rows. Parameter selection or deployment decisions require separate research and validation.", True)
    if len(reports)>1:
        from shiny_alpha.reporting.sizing_pdf import sizing_pages
        sizing_pages(reports,story,new_page,paragraph,table,line_chart,w)
    return finish(f"Shiny Alpha - {strategy_label.lower()} research report")


def create_backtest_pdf(paths, snapshot, run="latest", output=None, emit=print, *, include_comparison=True):
    folder = select_backtest(paths, snapshot, run)
    emit(f"Reading completed backtest: {paths.get_display_uri(folder)}")
    from shiny_alpha.reporting.price_returns import ensure_price_calendar
    ensure_price_calendar(paths,folder,emit=emit)
    data = load_backtest_report(folder)
    from shiny_alpha.reporting.sizing import load_sizing_comparison
    reports = load_sizing_comparison(data) if include_comparison else [data]
    linked={}
    if len(reports)>1:
        linked['sizing_comparison.json']=file_hash(folder/'sizing_comparison.json')
        for report in reports:
            if report.folder!=folder:
                linked.update({f'../{report.folder.name}/{name}':digest for name,digest in report.hashes.items()})
    target = Path(output).expanduser().resolve() if output is not None else folder / "backtest_report.pdf"
    if target.suffix.lower() != ".pdf":
        raise ValueError("Report output must have a .pdf extension.")
    target.parent.mkdir(parents=True, exist_ok=True)
    growth_context = (None if data.manifest["configuration"].get("sizing_mode") == "fixed_notional"
                      else load_growth_context(paths, data))
    macro_source = growth_context.snapshot if growth_context is not None else None
    generated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    descriptor, temporary_name = tempfile.mkstemp(prefix=".shiny-alpha-report-", suffix=".pdf", dir=target.parent)
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        version = _build_pdf(data, temporary, generated, reports, growth_context)
        if macro_source is not None:
            macro_source.verify()
        if any(file_hash(folder / name) != digest for name, digest in {**data.hashes,**linked}.items()):
            raise ValueError("Saved inputs changed during report generation; PDF was not published.")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    provenance = {"schema_version": 1, "report_type": "saved_backtest_pdf", "generated_at": generated,
        "experiment_id": folder.name, "source_snapshot": data.manifest["source_run_id"],
        "normalization_id": data.manifest.get("normalization_id"), "status": "complete",
        "reportlab_version": version, "input_sha256": {**data.hashes,**linked}, "pdf_sha256": file_hash(target),
        "reconciliation": "equity, cash, saved metrics, trading totals and final holdings passed"}
    if macro_source is not None:
        provenance["macro_chart_inputs"] = macro_source.provenance(paths)
    sidecar = target.with_suffix(".provenance.json")
    sidecar.write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    emit(f"PDF report: {paths.get_display_uri(target)}")
    emit(f"Report provenance: {paths.get_display_uri(sidecar)}")
    return target


def create_backtest_pdfs(paths, snapshot, run="latest", output=None, emit=print):
    """Publish the PDFs and return their ordered Telegram filenames and local paths."""
    from shiny_alpha.reporting.momentum import MOMENTUM_COMPARISON, load_momentum_comparison
    from shiny_alpha.reporting.momentum_pdf import MOMENTUM_REPORT, create_momentum_comparison_pdf
    from shiny_alpha.reporting.sizing import load_sizing_comparison
    from shiny_alpha.reporting.timing_pdf import TIMING_REPORT, create_timing_pdf
    from shiny_alpha.reporting.trade_pdf import create_trade_pdf

    folder = select_backtest(paths, snapshot, run)
    members = [(None, folder)]
    sweep = []
    if (folder / MOMENTUM_COMPARISON).is_file():
        sweep = load_momentum_comparison(load_backtest_report(folder))
        members = [(f"{report.manifest['configuration']['lookback_months']}m_"
                    f"{report.manifest['configuration']['sizing_mode']}", report.folder)
                   for report in sweep]
    elif (folder / "sizing_comparison.json").is_file():
        linked = load_sizing_comparison(load_backtest_report(folder))
        members = sorted((report.manifest["configuration"]["sizing_mode"], report.folder) for report in linked)
    custom = Path(output).expanduser().resolve() if output is not None else None
    if custom is not None and custom.suffix.lower() != ".pdf":
        raise ValueError("Report output must have a .pdf extension.")

    files, generation = [], []
    for mode, member in members:
        destination = custom
        if custom is not None and member != folder:
            destination = custom.with_name(f"{custom.stem}_{mode}.pdf")
        started = perf_counter()
        summary = create_backtest_pdf(paths, snapshot, member.name, destination, emit=emit, include_comparison=False)
        generation.append((f"{mode.replace('_', ' ').title()} performance PDF" if mode else "Performance PDF",
                           perf_counter() - started))
        filename = f"backtest_{mode}.pdf" if mode else "backtest_report.pdf"
        files.append((filename, summary))

    trade_files = []
    for (mode, member), (_, summary) in zip(members, files):
        trade_output = summary.with_name(summary.stem + "_trades.pdf") if custom else None
        started = perf_counter()
        trades = create_trade_pdf(paths, snapshot, member.name, trade_output, emit=emit)
        generation.append((f"{mode.replace('_', ' ').title()} trade PDF" if mode else "Trade PDF",
                           perf_counter() - started))
        filename = f"backtest_{mode}_trades.pdf" if mode else "backtest_trades.pdf"
        trade_files.append((filename, trades))
    comparison_files = []
    if sweep:
        destination = custom.with_name(custom.stem + "_momentum_comparison.pdf") if custom else None
        started = perf_counter()
        comparison = create_momentum_comparison_pdf(folder, sweep, output=destination)
        generation.append(("Momentum lookback comparison PDF", perf_counter() - started))
        comparison_files.append((MOMENTUM_REPORT, comparison))
        emit(f"Momentum comparison PDF: {paths.get_display_uri(comparison)}")
    timing_output = custom.with_name(custom.stem + "_timing.pdf") if custom else None
    timing = create_timing_pdf(folder, [member for _, member in members], generation, paths,
                               output=timing_output, emit=emit)
    return (*files, *trade_files, *comparison_files, (TIMING_REPORT, timing))
