"""Render the recorded wall-clock stages and portfolio timings."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from xml.sax.saxutils import escape

from shiny_alpha.data.ingestion import write_json
from shiny_alpha.reporting.analysis import file_hash
from shiny_alpha.reporting.momentum import MOMENTUM_COMPARISON


TIMING_REPORT = "backtest_timing.pdf"


def _label(name):
    return name.replace("_", " ").capitalize()


def _build_timing_pdf(target, runs, generation):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Table, TableStyle

    navy = colors.HexColor("#142D46")
    muted = colors.HexColor("#53687A")
    pale = colors.HexColor("#F1F5F8")
    teal = colors.HexColor("#087E82")
    width, height = A4
    title = ParagraphStyle("TimingTitle", fontName="Helvetica-Bold", fontSize=23, leading=28,
                           textColor=navy, spaceAfter=9)
    heading = ParagraphStyle("TimingHeading", fontName="Helvetica-Bold", fontSize=11, leading=14,
                             textColor=navy, spaceBefore=10, spaceAfter=4, keepWithNext=True)
    body = ParagraphStyle("TimingBody", fontSize=9, leading=12, textColor=muted, spaceAfter=7)
    story = []

    def line(value, style=body):
        story.append(Paragraph(escape(str(value)), style))

    def table(headers, rows, widths):
        grid = Table([headers, *rows], colWidths=widths, repeatRows=1, hAlign="LEFT")
        grid.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), navy),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("TEXTCOLOR", (0, 1), (-1, -1), navy),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, pale]),
            ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(grid)

    for index, (run_id, manifest, profile) in enumerate(runs):
        if index:
            story.append(PageBreak())
        config = manifest["configuration"]
        mode = _label(config.get("sizing_mode", "compound"))
        if config.get("strategy") == "momentum" and "lookback_months" in config:
            mode += f" | {config['lookback_months']} months"
        line(f"Backtest timing | {mode}", title)
        metrics = manifest.get("metrics", {})
        line(f"{config.get('strategy', 'momentum').upper()} | {config.get('universe', 'all')} universe | "
             f"{config.get('indicator_backend', 'cpu')} indicators")
        line(f"{metrics.get('start', config.get('start', '-'))} to "
             f"{metrics.get('end', config.get('end', '-'))} | Run {run_id}")
        if not profile:
            line("Timing was not recorded for this saved run.")
            continue

        elapsed = profile["elapsed_seconds"]
        stages = profile["stages"]
        line(f"Measured run time {elapsed:,.2f} s", heading)
        stage_rows = [[_label(stage["stage"]), f"{stage['seconds']:,.3f}",
                       f"{stage['seconds'] / elapsed:.1%}" if elapsed else "-"] for stage in stages]
        table(["Backtest stage", "Seconds", "Share of run"], stage_rows, [294, 102, 111])
        line("Run time includes setup and overhead outside the listed stages.")

        simulation = profile.get("simulation_breakdown")
        if simulation:
            line("Inside the simulation", heading)
            rows = [[_label(step["step"]), f"{step['calls']:,}", f"{step['seconds']:,.3f}"]
                    for step in simulation["steps"]]
            rows.append(["Other loop work", "-", f"{simulation['unattributed_seconds']:,.3f}"])
            table(["Simulation step", "Calls", "Seconds"], rows, [294, 102, 111])
            line("The simulation rows break down the simulation stage above. Nested work is counted once.")

    if generation:
        line("Report generation", heading)
        table(["PDF", "Seconds"], [[label, f"{seconds:,.3f}"] for label, seconds in generation], [396, 111])
        line("Measured during this export. Timing PDF rendering and Telegram delivery occur after these measurements.")

    def decorate(canvas, document):
        canvas.saveState()
        canvas.setFillColor(navy)
        canvas.setFont("Helvetica-Bold", 8)
        canvas.drawString(42, height - 28, "SHINY ALPHA / RUNTIME")
        canvas.setStrokeColor(teal)
        canvas.line(42, height - 34, width - 42, height - 34)
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(muted)
        canvas.drawString(42, 25, "Wall-clock seconds")
        canvas.drawRightString(width - 42, 25, str(document.page))
        canvas.restoreState()

    doc = SimpleDocTemplate(str(target), pagesize=A4, leftMargin=38, rightMargin=38,
                            topMargin=49, bottomMargin=40, title="Shiny Alpha | Backtest timing",
                            author="Shiny Alpha", pageCompression=1)
    doc.build(story, onFirstPage=decorate, onLaterPages=decorate)


def create_timing_pdf(folder, members, generation, paths, *, output=None, emit=print):
    target = output if output is not None else folder / TIMING_REPORT
    sources, runs = {}, []
    for name in ("sizing_comparison.json", MOMENTUM_COMPARISON):
        link = folder / name
        if link.is_file():
            sources[link] = file_hash(link)
    for member in members:
        manifest_path = member / "manifest.json"
        sources[manifest_path] = file_hash(manifest_path)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        profile_file = member / "profile.json"
        profile = manifest.get("profile")
        if profile_file.is_file():
            sources[profile_file] = file_hash(profile_file)
            profile = json.loads(profile_file.read_text(encoding="utf-8"))
        runs.append((member.name, manifest, profile))

    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".shiny-alpha-timing-", suffix=".pdf", dir=target.parent)
    os.close(descriptor)
    temporary = Path(name)
    try:
        _build_timing_pdf(temporary, runs, generation)
        if any(file_hash(path) != digest for path, digest in sources.items()):
            raise ValueError("Saved timing inputs changed during report generation.")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    write_json(target.with_suffix(".provenance.json"), {
        "schema_version": 1, "report_type": "saved_backtest_timing_pdf", "experiment_id": folder.name,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "input_sha256": {Path(os.path.relpath(path, folder)).as_posix(): digest for path, digest in sources.items()},
        "pdf_sha256": file_hash(target),
    })
    emit(f"Timing PDF: {paths.get_display_uri(target)}")
    return target
