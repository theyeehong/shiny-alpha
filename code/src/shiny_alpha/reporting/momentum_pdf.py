"""Render the saved lookback curves on separate scales by sizing method."""

from datetime import date
import os
from pathlib import Path
import tempfile
from xml.sax.saxutils import escape

from shiny_alpha.data.ingestion import write_json
from shiny_alpha.reporting.analysis import file_hash
from shiny_alpha.reporting.momentum import MODE_TITLES, MOMENTUM_COMPARISON, comparison_series


MOMENTUM_REPORT = "backtest_momentum_comparison.pdf"


def _build_pdf(target, reports):
    from reportlab.graphics.charts.lineplots import LinePlot
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Table, TableStyle

    series = comparison_series(reports)
    palette = [colors.HexColor(value) for value in
               ("#087E82", "#315B9B", "#B94D38", "#7D5191", "#427545", "#9D651D")]
    navy, grid = colors.HexColor("#142D46"), colors.HexColor("#DCE5EC")
    styles = getSampleStyleSheet()
    document = SimpleDocTemplate(str(target), pagesize=A4, leftMargin=38, rightMargin=38,
                                 title="Shiny Alpha | Momentum lookback comparison", author="Shiny Alpha")
    selected = reports[0]
    config = selected.manifest["configuration"]
    story = []
    for mode, curves in series.items():
        if story:
            story.append(PageBreak())
        fixed = mode == "fixed_notional"
        value_label = (lambda value: f"${value:,.0f}") if fixed else (lambda value: f"{value:.1%}")
        story.append(Paragraph("Momentum lookback comparison", styles["Title"]))
        story.append(Paragraph(escape(MODE_TITLES[mode]), styles["Heading2"]))
        story.append(Paragraph(f"{selected.metrics['start']} to {selected.metrics['end']} | "
                               f"{config['universe']} universe | Skip window {config['skip_months']}m",
                               styles["Normal"]))
        if fixed:
            story.append(Paragraph("Net P&amp;L excludes external cash deposits and withdrawals.", styles["Normal"]))
        drawing = Drawing(document.width - 12, 250)
        plot = LinePlot()
        plot.x, plot.y = 65, 33
        plot.width, plot.height = drawing.width - 76, drawing.height - 56
        plot.data = [[(day.toordinal(), value) for day, value in points] for points in curves.values()]
        first, last = plot.data[0][0][0], plot.data[0][-1][0]
        steps = min(6, last - first)
        plot.xValueAxis.valueMin, plot.xValueAxis.valueMax = first, last
        plot.xValueAxis.valueSteps = [first + round(index * (last - first) / steps) for index in range(steps + 1)]
        plot.xValueAxis.labelTextFormat = lambda value: date.fromordinal(round(value)).strftime("%b %Y" if last - first > 120 else "%d %b %y")
        plot.yValueAxis.labelTextFormat = value_label
        plot.yValueAxis.maximumTicks = 6
        plot.yValueAxis.visibleGrid = True
        plot.yValueAxis.gridStrokeColor = grid
        plot.yValueAxis.gridStrokeWidth = 0.5
        for axis in (plot.xValueAxis, plot.yValueAxis):
            axis.labels.fontName = "Helvetica"
            axis.labels.fontSize = 8
            axis.strokeColor = grid
        headers = ["Lookback", "Ending net P&L" if fixed else "Total return", "Run ID"]
        rows, table_styles = [headers], [
            ("BACKGROUND", (0, 0), (-1, 0), navy), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("ALIGN", (1, 0), (1, -1), "RIGHT"), ("FONTSIZE", (0, 0), (-1, -1), 9),
        ]
        by_period = {report.manifest["configuration"]["lookback_months"]: report.folder.name
                     for report in reports if report.manifest["configuration"]["sizing_mode"] == mode}
        for index, (months, points) in enumerate(curves.items()):
            color = palette[index % len(palette)]
            plot.lines[index].strokeColor, plot.lines[index].strokeWidth = color, 1.3
            if index % 2 or index >= len(palette):
                plot.lines[index].strokeDashArray = [2 + index // 2, 2]
            rows.append([f"{months} months", value_label(points[-1][1]), by_period[months]])
            table_styles.append(("TEXTCOLOR", (0, index + 1), (0, index + 1), color))
        drawing.add(plot)
        story.append(drawing)
        table = Table(rows, colWidths=[110, 125, 230], repeatRows=1)
        table.setStyle(TableStyle(table_styles))
        story.append(table)
    document.build(story)


def create_momentum_comparison_pdf(folder, reports, *, output=None):
    output = output or folder / MOMENTUM_REPORT
    sources = {folder / MOMENTUM_COMPARISON: file_hash(folder / MOMENTUM_COMPARISON)}
    sources.update({report.folder / name: digest for report in reports for name, digest in report.hashes.items()})
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".momentum-comparison-", suffix=".pdf", dir=output.parent)
    os.close(descriptor)
    temporary = Path(name)
    try:
        _build_pdf(temporary, reports)
        if any(file_hash(path) != digest for path, digest in sources.items()):
            raise ValueError("Saved momentum inputs changed during comparison report generation.")
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)
    write_json(output.with_suffix(".provenance.json"), {
        "schema_version": 1, "pdf_sha256": file_hash(output),
        "input_sha256": {path.relative_to(folder.parent).as_posix(): digest for path, digest in sources.items()},
    })
    return output
