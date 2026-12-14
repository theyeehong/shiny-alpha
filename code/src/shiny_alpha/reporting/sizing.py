"""Read pinned sibling experiments without mixing funding with trading profits."""
import json
from shiny_alpha.reporting.analysis import load_backtest_report,select_backtest,file_hash,_component
from shiny_alpha.research.fixed_notional import pnl_points


def load_sizing_comparison(data):
    path=data.folder/'sizing_comparison.json'
    if not path.is_file():return [data]
    link=json.loads(path.read_text())
    if link.get('schema_version')!=1 or link.get('snapshot')!=data.manifest['source_run_id'] or set(link.get('runs',{}))!={'compound','fixed_notional'}:
        raise ValueError('Invalid sizing comparison link.')
    if data.folder.name not in link['runs'].values() or len(set(link['runs'].values()))!=2:
        raise ValueError('Sizing comparison does not identify two sibling experiments.')
    result=[]
    for mode,run in link['runs'].items():
        folder=data.folder.parent/_component(run)
        if not folder.resolve().is_relative_to(data.folder.parent.resolve()):raise ValueError('Comparison escaped the snapshot folder.')
        report=data if folder==data.folder else load_backtest_report(folder)
        if report.manifest['configuration'].get('sizing_mode','compound')!=mode or report.manifest['source_run_id']!=link['snapshot']:
            raise ValueError('Sizing comparison mode/snapshot mismatch.')
        expected=link['input_sha256'][run]
        if expected!=report.hashes or any(file_hash(folder/name)!=digest for name,digest in expected.items()):
            raise ValueError('Sizing comparison inputs changed; linked results are stale.')
        result.append(report)
    if result[0].metrics['start']!=result[1].metrics['start'] or result[0].metrics['end']!=result[1].metrics['end']:
        raise ValueError('Sizing comparison intervals differ.')
    return result


def sizing_label(data):
    cfg=data.manifest['configuration']
    budget = entry_budget(data.metrics.get("fixed_notional"))
    if budget is not None:
        return f"Fixed ${budget:,.2f} per entry"
    return f"Compound from ${cfg['initial_capital']:,.0f}"


def entry_budget(fixed_metrics):
    if fixed_metrics is not None:
        return fixed_metrics.get("entry_budget_usd", fixed_metrics.get("daily_budget_usd"))
    return None


def fixed_budget_description(execution_model):
    if execution_model == "next_open":
        return ("Each new position uses the same fee-inclusive budget. Whole-share quantities are calculated at the prior close. "
                "An opening buy that exceeds its budget after costs is rejected. Cash is reset before the open when there are new "
                "entries. Gains and losses leave the next entry budget unchanged. Open positions are marked at the end of the run.")
    return ("Fixed budgets include entry fees and slippage. Spare cash stays in the account until the next reset. "
            "Gains are withdrawn and losses topped up before the next close. Exit-fee shortfalls can receive an explicit top-up.")


def summary_rows(reports):
    result=[]
    for data in reports:
        fixed=data.metrics.get('fixed_notional')
        points=pnl_points(data)
        result.append({'Sizing':sizing_label(data),'Net P&L USD':points[-1]['cumulative_pnl'],
            'Entry budget USD':entry_budget(fixed),
            'Initial funding USD':data.manifest['configuration']['initial_capital'],
            'Extra deposits USD':fixed['external_deposits_usd'] if fixed else 0,
            'Withdrawals USD':fixed['external_withdrawals_usd'] if fixed else 0,
            'Fees USD':data.metrics['trading']['fees_usd'],
            'Filled orders':data.metrics['trading']['filled_orders']})
    return result
