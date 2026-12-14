"""Vector comparison pages shared by compound and fixed-budget PDF reports."""
from collections import defaultdict
from shiny_alpha.research.fixed_notional import pnl_points
from shiny_alpha.reporting.sizing import fixed_budget_description, sizing_label, summary_rows


def sizing_pages(reports,story,new_page,paragraph,table,line_chart,width):
    from reportlab.lib import colors
    from reportlab.platypus import Table,TableStyle
    execution_model = reports[0].manifest.get("execution_model")
    new_page('Compound and fixed-notional sizing' if len(reports)>1 else 'Fixed-notional results',
        'Trading P&L excludes external funding and includes modeled trading costs and withholding.')
    rows=[['Sizing policy','Net P&L USD','Extra deposits','Withdrawals','Fees USD']]
    for row in summary_rows(reports):
        rows.append([row['Sizing'],*[f"{row[key]:,.2f}" for key in ('Net P&L USD','Extra deposits USD','Withdrawals USD','Fees USD')]])
    table(rows,[width*.31,*[width*.1725]*4],small=True)
    paragraph(fixed_budget_description(execution_model), True)
    labels=['Fixed budget' if report.metrics.get('fixed_notional') else 'Compound account' for report in reports]
    points=[pnl_points(report) for report in reports]
    paragraph('Cumulative trading P&L (USD)')
    line_chart([[(r['date'],r['cumulative_pnl']) for r in values] for values in points],labels,chart_height=210)
    paragraph('Drawdown from prior P&L peak (USD)')
    drawdowns=[]
    for values in points:
        peak=0
        result=[]
        for row in values:
            peak=max(peak,row['cumulative_pnl'])
            result.append((row['date'],row['cumulative_pnl']-peak))
        drawdowns.append(result)
    line_chart(drawdowns,labels,chart_height=170)
    paragraph('Capital differs between policies. Dollar P&L compares the amounts earned or lost under each policy. Trades and dividends enter P&L on their recorded sessions.',True)
    for report,values in zip(reports,points):
        new_page(sizing_label(report)+' - monthly P&L',
            'Net P&L in USD, added rather than compounded. External deposits/withdrawals are excluded. Display values are rounded to whole dollars; original ledgers retain full precision.')
        months,annual=defaultdict(float),defaultdict(float)
        for row in values:
            day=row['date']
            months[day.year,day.month]+=row['daily_pnl']
            annual[day.year]+=row['daily_pnl']
        years=sorted(annual)
        grid=[['Year','Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']]
        for year in years:grid.append([str(year),*[f'{months[year,month]:,.0f}' if (year,month) in months else '-' for month in range(1,13)]])
        calendar=Table(grid,colWidths=[31]+[(width-31)/12]*12,repeatRows=1,rowHeights=18)
        commands=[('FONTNAME',(0,0),(-1,0),'Helvetica-Bold'),('FONTNAME',(0,1),(-1,-1),'Helvetica'),
            ('FONTSIZE',(0,0),(-1,-1),6.8),('TEXTCOLOR',(0,0),(-1,0),colors.white),
            ('BACKGROUND',(0,0),(-1,0),colors.HexColor('#142D46')),('ALIGN',(0,0),(-1,-1),'RIGHT'),
            ('LEFTPADDING',(0,0),(-1,-1),2),('RIGHTPADDING',(0,0),(-1,-1),2),('VALIGN',(0,0),(-1,-1),'MIDDLE')]
        for i,year in enumerate(years,1):
            for month in range(1,13):
                value=months.get((year,month),0)
                commands.append(('BACKGROUND',(month,i),(month,i),colors.HexColor('#D9EEEB' if value>0 else '#F5DFE2' if value<0 else '#F1F5F8')))
        calendar.setStyle(TableStyle(commands))
        story.append(calendar)
        paragraph('Annual net P&L (USD): '+ '; '.join(f'{year}: {annual[year]:,.2f}' for year in years),True)
        paragraph(f"Filled orders: {report.metrics['trading']['filled_orders']:,}; rejected orders: {report.metrics['trading']['rejected_orders']:,}; fees: USD {report.metrics['trading']['fees_usd']:,.2f}; slippage: USD {report.metrics['trading']['slippage_usd']:,.2f}.",True)
        fixed=report.metrics.get('fixed_notional')
        if fixed:
            ending = fixed["ending_equity_usd"] if execution_model == "next_open" else fixed["ending_trading_cash_usd"]
            paragraph(f"Initial funding USD {fixed['initial_funding_usd']:,.2f}. Additional deposits USD {fixed['external_deposits_usd']:,.2f}. Withdrawals USD {fixed['external_withdrawals_usd']:,.2f}. Ending account value USD {ending:,.2f}. Net P&L equals withdrawals plus ending account value minus all funding.", True)


def price_calendar_page(data,story,new_page,paragraph,width):
    from reportlab.lib import colors
    from reportlab.platypus import Table,TableStyle
    if data.price_returns is None:return
    series=data.price_returns
    new_page('Overnight price returns - no costs',series.metadata['description'])
    years=sorted(series.annual)
    rows=[['Year','Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']]
    for year in years:rows.append([str(year),*[f'{series.monthly[year,m]:.1%}' if (year,m) in series.monthly else '-' for m in range(1,13)]])
    table=Table(rows,colWidths=[31]+[(width-31)/12]*12,repeatRows=1,rowHeights=18)
    commands=[('FONTNAME',(0,0),(-1,-1),'Helvetica'),('FONTSIZE',(0,0),(-1,-1),6.8),
        ('BACKGROUND',(0,0),(-1,0),colors.HexColor('#142D46')),('TEXTCOLOR',(0,0),(-1,0),colors.white),
        ('ALIGN',(0,0),(-1,-1),'RIGHT'),('LEFTPADDING',(0,0),(-1,-1),2),('RIGHTPADDING',(0,0),(-1,-1),2)]
    for i,year in enumerate(years,1):
        for month in range(1,13):
            value=series.monthly.get((year,month),0)
            commands.append(('BACKGROUND',(month,i),(month,i),colors.HexColor('#D9EEEB' if value>0 else '#F5DFE2' if value<0 else '#F1F5F8')))
    table.setStyle(TableStyle(commands))
    story.append(table)
    paragraph('This theoretical price series is shared by both sizing methods. It is not an after-fee portfolio or a gross total-return calculation.',True)
