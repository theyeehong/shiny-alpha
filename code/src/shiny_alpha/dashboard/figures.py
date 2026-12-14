"""Plotly figures with explicit dates, units and hover values; no data fetching."""

from shiny_alpha.dashboard.data import equity_points

TEAL, SLATE, RED = "#087E82", "#65798E", "#BE4858"


def _figure(title, percent=False):
    import plotly.graph_objects as go
    figure = go.Figure()
    figure.update_layout(title=dict(text=title, x=0, y=.99, yanchor="top"), template="plotly_white", height=440,
        margin=dict(l=20, r=20, t=85, b=25), font=dict(family="Arial", size=12, color="#18324A"),
        hovermode="x unified", legend=dict(orientation="h", y=1.02, yanchor="bottom", x=0),
        xaxis=dict(title=None, showgrid=False), yaxis=dict(title=None, gridcolor="#E5ECF1"),
        uirevision=title)
    if percent:
        figure.update_yaxes(tickformat=".0%")
    return figure


def equity_figure(data, start=None, end=None, logarithmic=False):
    import plotly.graph_objects as go
    rows = equity_points(data, start, end, anchor=True)
    figure = _figure("Portfolio equity")
    figure.add_trace(go.Scatter(x=[row["date"] for row in rows], y=[row["equity"] for row in rows],
        name="Strategy - after costs", mode="lines", line=dict(color=TEAL, width=2),
        customdata=[[row["cash"], row["positions_value"], row["positions"]] for row in rows],
        hovertemplate="Equity: $%{y:,.2f}<br>Cash: $%{customdata[0]:,.2f}<br>Positions: $%{customdata[1]:,.2f}<br>Holdings: %{customdata[2]:.0f}<extra>Strategy</extra>"))
    figure.add_trace(go.Scatter(x=[row["date"] for row in rows], y=[row["benchmark_equity"] for row in rows],
        name=f"{data.manifest['configuration']['benchmark']} - gross reference", mode="lines",
        line=dict(color=SLATE, width=1.5, dash="dot"), hovertemplate="$%{y:,.2f}<extra>Gross benchmark</extra>"))
    if logarithmic and all(row["equity"] > 0 and row["benchmark_equity"] > 0 for row in rows):
        figure.update_yaxes(type="log", dtick=1)
    figure.update_yaxes(tickprefix="$", separatethousands=True)
    figure.update_xaxes(type="date", tickformat="%b %Y", hoverformat="%Y-%m-%d", rangeslider=dict(visible=True, thickness=.08))
    return figure


def drawdown_figure(data, start=None, end=None):
    import plotly.graph_objects as go
    figure = _figure("Drawdown from the full-run equity peak", percent=True)
    indices = [index for index, row in enumerate(data.equity)
               if (start is None or row["date"] >= start) and (end is None or row["date"] <= end)]
    for name, field, color in (("Strategy", "equity", TEAL), ("Benchmark", "benchmark_equity", SLATE)):
        figure.add_trace(go.Scatter(x=[data.equity[index]["date"] for index in indices],
            y=[data.drawdowns[field][index] for index in indices], name=name, mode="lines",
            line=dict(color=color), hovertemplate="%{y:.2%}<extra>" + name + "</extra>"))
    figure.update_xaxes(hoverformat="%Y-%m-%d")
    return figure


def monthly_figure(data):
    return _monthly_heatmap(sorted(data.annual),lambda year,month:data.monthly.get((year,month),{}).get('equity'),
        'Monthly strategy returns')


def price_monthly_figure(data):
    series=data.price_returns
    if series is None:
        raise ValueError('No capital-independent price-return calendar is available.')
    return _monthly_heatmap(sorted(series.annual),lambda year,month:series.monthly.get((year,month)),
        'Monthly overnight price returns (no capital or costs)')


def _monthly_heatmap(years,value,title):
    import plotly.graph_objects as go
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    figure = _figure(title, percent=True)
    figure.add_trace(go.Heatmap(x=months, y=[str(year) for year in years],
        z=[[value(year,month) for month in range(1,13)] for year in years],
        colorscale=[[0, RED], [.5, "#F5F7FA"], [1, TEAL]], zmin=-.15, zmax=.15, hoverongaps=False,
        colorbar=dict(tickformat=".0%", title="Return"),
        hovertemplate="%{y} %{x}<br>Return: %{z:.2%}<extra></extra>"))
    figure.update_layout(height=max(350, min(900, len(years) * 24 + 125)), hovermode="closest")
    figure.update_yaxes(type="category", autorange="reversed", tickformat=None, dtick=1)
    return figure


def annual_figure(data):
    import plotly.graph_objects as go
    figure = _figure("Calendar-year returns", percent=True)
    years = sorted(data.annual)
    for name, field, color in (("Strategy", "equity", TEAL), ("Gross benchmark", "benchmark_equity", SLATE)):
        figure.add_trace(go.Bar(x=[str(year) for year in years], y=[data.annual[year][field] for year in years],
            name=name, marker_color=color, hovertemplate="%{x}<br>%{y:.2%}<extra>" + name + "</extra>"))
    figure.update_layout(barmode="group")
    return figure


def exposure_figure(data, start=None, end=None):
    import plotly.graph_objects as go
    rows = equity_points(data, start, end)
    figure = _figure("Invested exposure", percent=True)
    figure.add_trace(go.Scatter(x=[row["date"] for row in rows],
        y=[row["positions_value"] / row["equity"] if row["equity"] > 0 else 0 for row in rows],
        mode="lines", name="Invested fraction", line=dict(color=TEAL),
        customdata=[[row["cash"], row["positions_value"], row["positions"]] for row in rows],
        hovertemplate="Invested: %{y:.2%}<br>Cash: $%{customdata[0]:,.2f}<br>Positions: $%{customdata[1]:,.2f}<br>Holdings: %{customdata[2]:.0f}<extra></extra>"))
    figure.update_yaxes(range=[0, 1.05])
    figure.update_xaxes(hoverformat="%Y-%m-%d")
    return figure


def costs_figure(data, component=False):
    import plotly.graph_objects as go
    figure = _figure("Fee components (USD)" if component else "Fees by calendar year (USD)")
    if component:
        pairs = sorted(data.diagnostics["fee_components"].items(), key=lambda item: item[1], reverse=True)
    else:
        pairs = [(str(year), data.diagnostics["fees_by_year"].get(year, 0)) for year in sorted(data.annual)]
    figure.add_trace(go.Bar(x=[key.upper() if key in {"sst", "sec", "taf", "cat"} else key.title() for key, _ in pairs],
        y=[value for _, value in pairs], marker_color=TEAL, name="Fees",
        hovertemplate="%{x}<br>Recorded fees: $%{y:,.2f}<extra></extra>"))
    figure.update_yaxes(tickprefix="$")
    return figure


def comparison_figure(reports):
    import plotly.graph_objects as go
    figure = _figure("Growth of $100 - each run's saved interval")
    palette = [TEAL, SLATE, RED, "#7B61A8"]
    for index, data in enumerate(reports):
        config = data.manifest["configuration"]
        name = f"{config.get('universe','all')} / {config.get('strategy','momentum')} / {config['allocation']} / {data.folder.name}"
        rows = equity_points(data, anchor=True)
        figure.add_trace(go.Scatter(x=[row["date"] for row in rows],
            y=[row["equity"] / data.diagnostics["initial_capital"] * 100 for row in rows],
            customdata=[[row["equity"], row["cash"]] for row in rows], name=name, mode="lines",
            line=dict(color=palette[index % len(palette)]),
            hovertemplate="Growth index: %{y:.2f}<br>Actual equity: $%{customdata[0]:,.2f}<br>Cash: $%{customdata[1]:,.2f}<extra>%{fullData.name}</extra>"))
    figure.update_layout(legend=dict(orientation="h", y=-.2), height=500)
    figure.update_xaxes(type="date", hoverformat="%Y-%m-%d")
    return figure


def sizing_pnl_figure(reports,start=None,end=None,drawdown=False):
    import plotly.graph_objects as go
    from shiny_alpha.research.fixed_notional import pnl_points
    from shiny_alpha.reporting.sizing import sizing_label
    figure=_figure('P&L drawdown from prior peak (USD)' if drawdown else 'Cumulative trading P&L (USD)')
    for index,data in enumerate(reports):
        points=pnl_points(data)
        peak=0
        for point in points:
            peak=max(peak,point['cumulative_pnl'])
            point['drawdown']=point['cumulative_pnl']-peak
        rows=[r for r in points if (start is None or r['date']>=start) and (end is None or r['date']<=end)]
        figure.add_trace(go.Scatter(x=[r['date'] for r in rows],
            y=[r['drawdown' if drawdown else 'cumulative_pnl'] for r in rows],
            customdata=[[r['daily_pnl'],r['external_flow']] for r in rows],name=sizing_label(data),mode='lines',
            line=dict(color=(TEAL,SLATE,RED)[index%3]),
            hovertemplate='$%{y:,.2f}<br>Daily P&L: $%{customdata[0]:,.2f}<br>External flow: $%{customdata[1]:,.2f}<extra>%{fullData.name}</extra>'))
    figure.update_yaxes(tickprefix='$',separatethousands=True)
    figure.update_xaxes(type='date',hoverformat='%Y-%m-%d',rangeslider=dict(visible=True,thickness=.08))
    return figure


def sizing_monthly_figure(data):
    import plotly.graph_objects as go
    from collections import defaultdict
    from shiny_alpha.research.fixed_notional import pnl_points
    from shiny_alpha.reporting.sizing import sizing_label
    values=defaultdict(float)
    for row in pnl_points(data):values[row['date'].year,row['date'].month]+=row['daily_pnl']
    years=sorted({year for year,month in values})
    scale=max([abs(value) for value in values.values()]+[1])
    figure=_figure(sizing_label(data)+' - monthly net P&L (USD)')
    figure.add_trace(go.Heatmap(x=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'],
        y=[str(year) for year in years],z=[[values.get((year,month)) for month in range(1,13)] for year in years],
        zmin=-scale,zmax=scale,colorscale=[[0,RED],[.5,'#F5F7FA'],[1,TEAL]],hoverongaps=False,
        colorbar=dict(title='USD',tickprefix='$'),hovertemplate='%{y} %{x}<br>Net P&L: $%{z:,.2f}<extra></extra>'))
    figure.update_layout(height=max(350,min(900,len(years)*24+125)),hovermode='closest')
    figure.update_yaxes(type='category',autorange='reversed',dtick=1)
    return figure


def sizing_annual_figure(reports):
    import plotly.graph_objects as go
    from collections import defaultdict
    from shiny_alpha.research.fixed_notional import pnl_points
    from shiny_alpha.reporting.sizing import sizing_label
    figure=_figure('Calendar-year trading P&L (USD)')
    for index,data in enumerate(reports):
        values=defaultdict(float)
        for row in pnl_points(data):values[row['date'].year]+=row['daily_pnl']
        years=sorted(values)
        figure.add_trace(go.Bar(x=[str(year) for year in years],y=[values[year] for year in years],name=sizing_label(data),
            marker_color=(TEAL,SLATE,RED)[index%3],hovertemplate='%{x}<br>Net P&L: $%{y:,.2f}<extra>%{fullData.name}</extra>'))
    figure.update_layout(barmode='group')
    figure.update_yaxes(tickprefix='$')
    return figure
