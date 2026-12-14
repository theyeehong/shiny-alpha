"""Paired research results with separate funding and trading P&L."""
def render_sizing_results(paths,record,data,reports):
    import pandas as pd
    import streamlit as st
    from shiny_alpha.dashboard import figures
    from shiny_alpha.reporting.sizing import fixed_budget_description, sizing_label, summary_rows
    from shiny_alpha.research.fixed_notional import pnl_points
    st.info(fixed_budget_description(data.manifest.get("execution_model")))
    st.caption(f"{data.metrics['start']} to {data.metrics['end']} | All amounts USD | Fees, slippage and dividend withholding remain active unless the cost scenario explicitly disables trading costs.")
    for report,column in zip(reports,st.columns(len(reports))):
        with column:
            fixed=report.metrics.get('fixed_notional')
            st.metric(sizing_label(report)+' - net P&L',f"${pnl_points(report)[-1]['cumulative_pnl']:,.2f}")
            if fixed:
                st.caption(f"Additional deposits ${fixed['external_deposits_usd']:,.2f} | Withdrawals ${fixed['external_withdrawals_usd']:,.2f} | No account CAGR")
            else:
                result=report.metrics['strategy_estimated_after_costs']
                st.caption(f"Account return {result['total_return']:.2%} | CAGR {result['cagr']:.2%} | Ending equity ${result['final_equity']:,.2f}")
    st.dataframe(pd.DataFrame(summary_rows(reports)),hide_index=True,width='stretch')
    with st.sidebar:
        interval=st.date_input('Chart date range',value=(data.equity[0]['date'],data.equity[-1]['date']),
            min_value=data.equity[0]['date'],max_value=data.equity[-1]['date'],key=f'sizing_dates_{record.key}')
        from shiny_alpha.reporting.pdf import create_backtest_pdf
        if st.button('Refresh PDF with both methods',key=f'sizing_pdf_{record.key}',width='stretch'):
            try:
                create_backtest_pdf(paths,record.snapshot,record.run,emit=lambda _:None)
                st.rerun()
            except (ValueError,OSError,RuntimeError) as error:st.error(str(error))
        pdf=record.folder/'backtest_report.pdf'
        if pdf.is_file():st.download_button('Download PDF report',pdf.read_bytes(),file_name=f'{record.run}.pdf',mime='application/pdf',width='stretch')
    if len(interval)!=2:
        st.info('Choose both ends of the chart date range.')
        return
    start,end=interval
    def chart(fig,key):
        st.plotly_chart(fig,width='stretch',key=f'{record.key}:sizing:{key}',config={'displaylogo':False,'scrollZoom':True})
    pnl_tab,calendar_tab,costs_tab,ledgers_tab=st.tabs(['Performance','Calendar returns','Exposure & costs','Ledgers & assumptions'])
    with pnl_tab:
        chart(figures.sizing_pnl_figure(reports,start,end),'pnl')
        chart(figures.sizing_pnl_figure(reports,start,end,drawdown=True),'pnl_drawdown')
        st.caption('Daily P&L equals the change in marked account value minus net external funding. Trades and dividends enter P&L on their recorded sessions.')
        for report in reports:
            if report.manifest['configuration'].get('sizing_mode','compound')=='compound':
                chart(figures.equity_figure(report,start,end,False),'compound_equity')
                chart(figures.drawdown_figure(report,start,end),'compound_drawdown')
    with calendar_tab:
        for index,report in enumerate(reports):chart(figures.sizing_monthly_figure(report),f'pnl_monthly_{index}')
        chart(figures.sizing_annual_figure(reports),'pnl_annual')
        st.caption('Monthly/yearly net P&L is added in USD, never compounded. Periods at the beginning/end may be partial. Costs follow their booking dates.')
        for report in reports:
            if report.manifest['configuration'].get('sizing_mode','compound')=='compound':
                chart(figures.monthly_figure(report),'compound_monthly_returns')
                chart(figures.annual_figure(report),'compound_annual_returns')
        st.divider()
        if data.price_returns:
            chart(figures.price_monthly_figure(data),'price_only')
            st.caption('Shared signal-only reference: split-adjusted next-open / prior-close returns compounded by exit month. Ignores capital, whole shares, fees, slippage and distributions. This is theoretical price exposure.')
        elif data.price_returns_error:st.warning(data.price_returns_error)
    with costs_tab:
        for index,report in enumerate(reports):
            st.subheader(sizing_label(report))
            chart(figures.exposure_figure(report,start,end),f'exposure_{index}')
            chart(figures.costs_figure(report),f'fees_{index}')
            chart(figures.costs_figure(report,component=True),f'components_{index}')
            st.json(report.metrics['trading'])
    with ledgers_tab:
        index=st.selectbox('Sizing method',range(len(reports)),format_func=lambda i:sizing_label(reports[i]))
        report=reports[index]
        ledgers={'Orders':('orders.csv',report.orders),'Holdings':('holdings.csv',report.holdings),
            'Targets':('targets.csv',report.targets),'Actions':('actions.csv',report.actions),
            'Decisions':('decisions.csv',report.decisions)}
        if report.manifest['configuration'].get('sizing_mode')=='fixed_notional':ledgers['Funding']=('funding.csv',report.funding)
        name=st.selectbox('Ledger',list(ledgers))
        filename,rows=ledgers[name]
        filtered=[row for row in rows if start<=row.get('date',row.get('decision_date',start))<=end]
        st.dataframe(pd.DataFrame(filtered[:5000]),hide_index=True,width='stretch')
        st.download_button('Download full ledger',(report.folder/filename).read_bytes(),file_name=filename,mime='text/csv')
        with st.expander('Run settings, accounting and assumptions'):st.json(report.manifest)
        with st.expander('Independent cash/share replay'):
            if st.button('Replay selected sizing method',key=f'sizing_replay_{report.folder.name}'):
                from shiny_alpha.research.accounting import reconcile_ledgers
                try:
                    audit_file=reconcile_ledgers(report.folder,report.manifest['configuration']['initial_capital'])
                    import json
                    audit=json.loads(audit_file.read_text())
                    if audit['status']=='passed':st.success(f"Passed: {audit['sessions_checked']:,} sessions")
                    else:st.error('; '.join(audit['errors']))
                    st.json(audit)
                except (ValueError,OSError) as error:st.error(str(error))
        with st.expander('Experiment name, tags and notes'):
            from shiny_alpha.research.experiments import read_annotations,annotate_run
            annotation=read_annotations(report.folder)
            with st.form(f'sizing_annotations_{report.folder.name}'):
                name=st.text_input('Name',value=annotation.get('name',''))
                tags=st.text_input('Tags (comma-separated)',value=','.join(annotation.get('tags',[])))
                notes=st.text_area('Notes',value=annotation.get('notes',''))
                if st.form_submit_button('Save experiment notes'):
                    try:
                        annotate_run(report.folder,name=name.strip() or None,tags=[tag.strip() for tag in tags.split(',') if tag.strip()],notes=notes)
                        st.rerun()
                    except ValueError as error:st.error(str(error))
