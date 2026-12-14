"""Point-in-time macro context and an aligned vector capital growth figure."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
import json
import math

from shiny_alpha.data.fred_pipeline import YIELD_CURVE_SERIES, macro_observations, yield_curve_observation
from shiny_alpha.data.macro_snapshot import MacroSnapshot, resolve_macro_snapshot
from shiny_alpha.research.macro_regime import shift_month


@dataclass
class GrowthContext:
    inflation: dict[date, float | None]
    rate: dict[date, float | None]
    spread: dict[date, float | None]
    rate_caption: str
    spread_caption: str
    snapshot: MacroSnapshot | None = None


def _saved_series(decisions, date_key, field):
    points = {}
    for row in decisions:
        if not row.get(date_key) or row.get(field) in (None, ""):
            continue
        day = date.fromisoformat(str(row[date_key]))
        value = float(row[field])
        if not math.isfinite(value):
            raise ValueError(f"Nonfinite {field} in decisions.csv.")
        if day in points and points[day] != value:
            raise ValueError(f"Conflicting {field} values for {day} in decisions.csv.")
        points[day] = value
    return points


def load_growth_context(paths, report):
    decisions = report.decisions
    inflation = _saved_series(decisions, "macro_decision_date", "macro_inflation_value")
    rate = _saved_series(decisions, "macro_decision_date", "macro_rate_value")
    spread = _saved_series(decisions, "cash_signal_date", "yield_curve_spread")
    mode = report.manifest["configuration"].get("macro_regime", "off")
    caption = {"ridge": "Saved Ridge forecasts", "arima": "Saved ARIMA forecasts"}
    rate_caption = caption.get(mode, "Published observations") if inflation or rate else ""
    spread_caption = "Spread used by the saved cash policy" if spread else ""
    if (inflation and rate and spread) or not (paths.data / "catalog/fred_current.json").is_file():
        return GrowthContext(inflation, rate, spread, rate_caption, spread_caption)
    try:
        import duckdb
    except ImportError:
        return GrowthContext(inflation, rate, spread, rate_caption, spread_caption)

    snapshot = resolve_macro_snapshot(paths)
    available = json.loads(snapshot.manifest.read_text(encoding="utf-8"))["series"].keys()
    need_rates = not (inflation or rate) and {"FEDFUNDS", "CPIAUCNS"} <= available
    need_spread = not spread and set(YIELD_CURVE_SERIES) <= available
    if not (need_rates or need_spread):
        return GrowthContext(inflation, rate, spread, rate_caption, spread_caption)
    dates = [row["date"] for row in report.equity]
    month_ends = {day.replace(day=1): day for day in dates}
    plot_dates = sorted({dates[0], *month_ends.values()})
    with duckdb.connect(config={"threads": "1"}) as connection:
        for day in plot_dates:
            cutoff = day - timedelta(days=1)
            month = day.replace(day=1)
            if cutoff > snapshot.as_of:
                if need_rates:
                    inflation[day] = rate[day] = None
                if need_spread:
                    spread[day] = None
                continue
            if need_rates:
                oldest = shift_month(month, -3)
                rows = macro_observations(connection, snapshot.parquet, as_of=cutoff)
                recent = [row for row in reversed(rows) if oldest <= row[0] < month]
                rate[day], inflation[day] = (next((row[field] for row in recent if row[field] is not None), None)
                                             for field in (1, 3))
            if need_spread:
                observation = yield_curve_observation(connection, snapshot.parquet, as_of=cutoff, before_month=month)
                spread[day] = (observation[1] - observation[2]
                               if observation is not None and observation[0] >= shift_month(month, -2)
                               else None)
    snapshot.verify()
    return GrowthContext(inflation, rate, spread,
                         "Published observations" if need_rates else rate_caption,
                         "Published Treasury yield spread" if need_spread else spread_caption, snapshot)


def _steps(points, first, last):
    """Clip date-held values to the report window and preserve missing periods."""
    observations = sorted(points.items())
    for index, (day, value) in enumerate(observations):
        following = observations[index + 1][0] if index + 1 < len(observations) else last
        if value is not None and day <= last and following > first:
            next_value = observations[index + 1][1] if index + 1 < len(observations) and following <= last else None
            yield max(first, day), min(last, following), value, next_value


def _linear_ticks(low, high):
    power = 10 ** math.floor(math.log10((high - low) / 3 or 1))
    step = next(unit * power for unit in (1, 2, 2.5, 5, 10)
                if unit * power >= (high - low) / 3)
    return [index * step for index in range(math.floor(low / step), math.ceil(high / step) + 1)]


def capital_growth_drawing(width, strategy, benchmark, benchmark_name, context):
    from reportlab.graphics.shapes import Circle, Drawing, Line, PolyLine, Rect, String
    from reportlab.lib.colors import HexColor

    navy, muted, grid = (HexColor(color) for color in ("#142D46", "#53687A", "#DCE5EC"))
    teal, gray, orange, purple, red, inversion = (
        HexColor(color) for color in ("#087E82", "#607887", "#A7540D", "#4F52A8", "#B9414F", "#FAEAF0")
    )
    drawing = Drawing(width, 603)
    first, last = strategy[0][0], strategy[-1][0]
    days = (last - first).days
    left, right = 58, width - 15
    spread_segments = list(_steps(context.spread, first, last))

    def x(day):
        return left + (day - first).days / days * (right - left)

    if days < 730:
        tick_dates = sorted({first + timedelta(days=round(days * i / 4)) for i in range(5)})
        date_label = lambda day: day.strftime("%d %b %y")
    else:
        interval = max(1, math.ceil((last.year - first.year) / 6))
        tick_dates = [date(year, 1, 1) for year in range(first.year, last.year + 1, interval)
                      if first <= date(year, 1, 1) <= last]
        if not tick_dates or (tick_dates[0] - first).days >= interval * 280:
            tick_dates.insert(0, first)
        date_label = lambda day: str(day.year)

    def text(px, py, value, *, align="start", bold=False, size=8):
        drawing.add(String(px, py, value, textAnchor=align, fontSize=size, fillColor=navy if bold else muted,
                           fontName="Helvetica-Bold" if bold else "Helvetica"))

    def line(x1, y1, x2, y2, color=grid, thickness=.5, dash=None):
        drawing.add(Line(x1, y1, x2, y2, strokeColor=color, strokeWidth=thickness, strokeDashArray=dash))

    def legend(offset, y, name, color, dash=None):
        line(offset, y + 2.5, offset + 15, y + 2.5, color, 1.5, dash)
        text(offset + 20, y, name)

    def panel(bottom, top, ticks, formatter, transform=float):
        low, high = transform(ticks[0]), transform(ticks[-1])
        def y(value):
            return bottom + (transform(value) - low) / (high - low) * (top - bottom)

        for start, end, value, _ in spread_segments:
            if value < 0 and end > start:
                drawing.add(Rect(x(start), bottom, x(end) - x(start), top - bottom,
                                 fillColor=inversion, strokeColor=None))
        for day in tick_dates:
            line(x(day), bottom, x(day), top)
        for v in ticks:
            level = y(v)
            line(left, level, right, level, muted if v == 0 else grid)
            text(left - 6, level - 3, formatter(v), align="end")
        return y

    def step_curve(segments, y, color, dash=None):
        for start, end, value, following in segments:
            if start == end:
                drawing.add(Circle(x(start), y(value), 1.6, fillColor=color, strokeColor=None))
            else:
                line(x(start), y(value), x(end), y(value), color, 1.25, dash)
            if following is not None:
                line(x(end), y(value), x(end), y(following), color, 1, dash)

    values = [v for curve in (strategy, benchmark) for _, v in curve]
    low, high = min(values), max(values)
    log_scale = low > 0 and high / low > 1.3
    if log_scale:
        lo, hi = math.floor(math.log10(low)), math.ceil(math.log10(high))
        if hi - lo <= 3:
            levels = [10 ** power * factor for power in range(lo, hi + 1) for factor in (1, 2, 5)]
            ticks = levels[bisect_right(levels, low) - 1:bisect_left(levels, high) + 1]
        else:
            stride = max(1, math.ceil((hi - lo) / 8))
            ticks = [10 ** power for power in range(lo, hi, stride)] + [10 ** hi]
    else:
        ticks = _linear_ticks(low, max(high, low + max(abs(low) * .01, 1)))

    text(left, 590, "Portfolio value (USD, log scale)" if log_scale else "Portfolio value (USD)", bold=True, size=10)
    legend(left, 574, "Strategy after modeled costs", teal)
    legend(left + 184, 574, f"{benchmark_name} gross total return", gray, [4, 3])
    y = panel(298, 558, ticks, lambda v: f"${v:,.0f}", math.log10 if log_scale else float)
    for curve, color, dash in ((benchmark, gray, [4, 3]), (strategy, teal, None)):
        drawing.add(PolyLine([coord for day, value in curve for coord in (x(day), y(value))],
                             strokeWidth=1.4, strokeColor=color, strokeDashArray=dash))

    text(left, 276, "Inflation and federal funds rate (%)", bold=True, size=10)
    rate_curves = (list(_steps(context.inflation, first, last)), list(_steps(context.rate, first, last)))
    if any(rate_curves):
        legend(left, 259, "Headline CPI inflation (YoY)", orange)
        legend(left + 184, 259, "Effective federal funds rate", purple, [2, 2])
        rates = [v for curve in rate_curves for _, _, v, _ in curve]
        y = panel(158, 242, _linear_ticks(min(0, *rates), max(1, *rates)), lambda v: f"{v:g}%")
        for curve, color, dash in zip(rate_curves, (orange, purple), (None, [2, 2])):
            step_curve(curve, y, color, dash)
    else:
        text(left, 225, "Inflation and rate history unavailable for these dates.")

    text(left, 134, "10-year minus 3-month Treasury yield (percentage points)", bold=True, size=10)
    if spread_segments:
        legend(left, 118, "Yield spread", red)
        drawing.add(Rect(left + 184, 118, 14, 7, fillColor=inversion, strokeColor=None))
        text(left + 204, 118, "Inverted curve (below zero)")
        spread_values = [v for _, _, v, _ in spread_segments]
        y = panel(29, 101, _linear_ticks(min(-.5, *spread_values), max(.5, *spread_values)),
                  lambda v: f"{v:+g}" if v else "0")
        step_curve(spread_segments, y, red)
    else:
        text(left, 84, "Treasury yield spread unavailable for these dates.")
        line(left, 29, right, 29)

    for day in tick_dates:
        text(x(day), 14, date_label(day), align="end" if day == last else "middle")
    return drawing
