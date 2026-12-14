"""Explicit missing-input requirements for every unhandled source action case."""
from collections import Counter,defaultdict
from datetime import date,timedelta
from shiny_alpha.execution.action_types import supported_source_action
from shiny_alpha.execution.fx import CASH_CURRENCIES
from shiny_alpha.execution.otc_notices import notice_open_price
from shiny_alpha.research.readiness import query_rows
from shiny_alpha.backtest.models import BacktestDataError


def requirement(kind):
    if kind.startswith('acquisitionbesteffort'):
        return 'incomplete_source','Complete final package, verified dates and missing components; omitted components are unknown, not zero.'
    if kind.startswith('acquisitionestimated'):
        return 'estimated_source','Corroborated exact quantities, holder rounding, receiving identity/quotes and settlement dates.'
    if kind.startswith('acquisitionelect'):
        return 'election_allocation','Filed final non-election/elected allocation including proration; offered alternatives are not final additive receipts.'
    if kind in CASH_CURRENCIES or kind.startswith('acquisitionalternative'):
        return 'historical_fx','Dated local USD-per-foreign-unit references; default/alternative routes are mutually exclusive.'
    if kind.startswith('acquisitiondistribution'):
        return 'distribution_schedule','Original-target entitlements retained across later dates, per-distribution holder rounding and usable receipt valuations.'
    if kind.startswith(('acquisitioncohort','acquisitionqualification')):
        return 'holder_qualification','Registered/beneficial-holder status, eligibility, complete class mapping, rounding and receiving-security quotes.'
    if kind=='acquisitionterminalcashusd':
        return 'depositary_payment','Verified payment timing and remaining-ADS cohort; program termination date alone is not payment.'
    if kind=='acquisitiondividendusd':
        return 'dividend_entitlement','Record/payment dates, original-unit entitlement, withholding and ordinary-dividend duplication reconciliation.'
    if kind.startswith('reorganization'):
        return 'reorganization_terms','Predecessor consolidation, holder-level rounding, complete receiving classes and quotes.'
    return 'unknown_contract','Reviewed source unit/timing contract and complete sourced economic treatment.'


def _merger_exit_session(market, ticker, event_date, notice):
    if notice is None or notice.kind != "merger_election":
        return None
    if event_date not in (notice.last_exchange_session, market.next_session(notice.last_exchange_session)):
        return None
    # Opening actions can run before the sale. Require a prior session with a usable quote.
    session = market.next_session(notice.publication_date)
    while session is not None and session < event_date:
        if notice_open_price(market.bars(session, {ticker}).get(ticker)) is not None:
            return session
        session = market.next_session(session)
    return None


def inspect_action_requirements(market,inventory,*,otc_notices=None):
    otc_notices = otc_notices or {}
    kinds=[row['action'] for row in inventory if not supported_source_action(str(row['action'] or '').lower())]
    columns=market.catalog.types.get('actions',{})
    contra='contraticker' if 'contraticker' in columns else 'CAST(NULL AS VARCHAR) AS contraticker'
    name='contraname' if 'contraname' in columns else 'CAST(NULL AS VARCHAR) AS contraname'
    projection=f'ticker,date,action,value,{contra},{name}'
    records=query_rows(market.connection,
        f'SELECT {projection} FROM actions WHERE date BETWEEN ? AND ? AND action IN ('+
        ','.join('?' for _ in kinds)+') ORDER BY ticker,date,action',
        [market.dates[0],market.dates[-1],*kinds]) if kinds else []
    receipts=query_rows(market.connection,f'SELECT {projection} FROM actions WHERE date BETWEEN ? AND ? '
        "AND action IN ('acquisitionstock','acquisitioncommon','acquisitionpreferred','acquisitionwarrant','acquisitionspecial','spinoff')",
        [market.dates[0],market.dates[-1]])
    known=set(getattr(market,'_execution_tickers',{}).values())
    unpriced=[row for row in receipts if getattr(market,'_execution_tickers',{}).get(row['contraticker'],row['contraticker']) not in known]
    records.extend(unpriced)
    grouped=defaultdict(list)
    for row in records:
        source_ticker = row['ticker']
        ticker = getattr(market, '_execution_tickers', {}).get(source_ticker, source_ticker)
        identity = getattr(market, 'source_security_ids', {}).get(source_ticker)
        grouped[(ticker, identity, row['date'])].append(row)
    resolutions={(item.security_id,item.date):item for item in getattr(market,'settlement_reviews',[])}
    cases,resolved,fx_scenarios=[],[],[]
    reviewed_exits = []
    for (ticker,identity,day),rows in grouped.items():
        event_day=date.fromisoformat(day)
        reviewed=resolutions.get((identity,event_day))
        if reviewed:
            # Validate against the actual full package, not only its type name.
            market.actions(event_day-timedelta(days=1),event_day,[ticker])
            resolved.append({'ticker':ticker,'security_id':identity,'date':day,
                'source_types':[row['action'] for row in rows],'reason':reviewed.reason,'evidence':list(reviewed.evidence)})
            continue
        if all(row['action'] in set(CASH_CURRENCIES)|{'acquisitionalternativecommon','acquisitionalternativewarrant'} for row in rows):
            try:
                package=market.actions(event_day-timedelta(days=1),event_day,[ticker])
                if not package or not all(any(item.action==row['action'] for item in package) for row in rows):
                    raise BacktestDataError('Source identity/package is not mapped for this FX case.')
                market.fx.resolve(package)
            except BacktestDataError:
                pass
            else:
                fx_scenarios.append({'ticker':ticker,'date':day,'source_types':[row['action'] for row in rows],
                    'policy':'Exact native foreign cash converted using dated local FX research reference; not reconstructed broker conversion.'})
                continue
        requirements={('receiving_prices','Verified receiving listing and actual price history; N/A is not a zero-value receipt.')
            if supported_source_action(row['action']) else requirement(row['action']) for row in rows}
        case = {'ticker':ticker,'security_id':identity,'date':day,'source_rows':rows,
                'requirements':[{'category':category,'needed':needed} for category,needed in sorted(requirements)]}
        if {category for category, _ in requirements} == {"election_allocation"}:
            notice = otc_notices.get(identity)
            exit_day = _merger_exit_session(market, ticker, event_day, notice)
            if exit_day is not None:
                reviewed_exits.append({
                    **case, "published_at": notice.published_at.isoformat(),
                    "first_usable_exit": exit_day.isoformat(), "reason": notice.order_reason,
                    "evidence": [notice.source, notice.exchange_session_source],
                })
                continue
        cases.append(case)
    count=Counter(row['action'] for item in cases for row in item['source_rows'])
    families=Counter(req['category'] for item in cases for req in item['requirements'])
    return {'unresolved_cases':len(cases),'unresolved_source_rows':sum(count.values()),
        'source_type_counts':dict(sorted(count.items())),'requirement_case_counts':dict(sorted(families.items())),
        'reviewed_settlements':resolved,'reviewed_exit_notices':reviewed_exits,'cases':cases,
        'fx_scenarios':fx_scenarios,
        'unmapped_or_unpriced_receiving_rows':len(unpriced),
        'scope':'All unhandled source action rows in the benchmark-scoped interval. A reviewed exit identifies a usable prior open under the notice policy; settlement terms still require evidence. Recognized actions can still fail on missing terms, prices or linked-event ordering.'}
