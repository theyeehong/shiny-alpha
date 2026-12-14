"""Complete sourced settlement packages, matched to immutable source leg contracts."""
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
import math
import tomllib
from shiny_alpha.backtest.models import Action, BacktestDataError


def metadata_action(kind):
    return kind in {'acquisitionby','acquisitionof','mergerto','mergerfrom','initiated','spacmerger','spacunitseparation'} or kind.startswith(
        ('tickerchange','namechange','sicchange','exchange','listed','delisted','relation'))


@dataclass(frozen=True)
class SettlementReview:
    security_id: str
    date: date
    source_legs: tuple[Action,...]
    receipts: tuple[Action,...]
    reason: str
    evidence: tuple[str,...]
    sequence: str = "terminal"
    timing: str = "effective"
    source_markers: tuple[Action, ...] = ()


def load_settlement_reviews(path):
    if path is None or not Path(path).is_file():
        return []
    data=tomllib.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('version')!=1 or data.get('provider')!='sharadar_direct':
        raise ValueError('Settlement reviews require version=1 and provider=sharadar_direct.')
    result,seen=[],set()
    for item in data.get('settlements',[]):
        identity=str(item['security_id']).strip()
        day=item['date'] if isinstance(item['date'],date) else date.fromisoformat(item['date'])
        evidence=tuple(item['evidence'])
        reason=item['reason'].strip()
        sequence = item.get("sequence", "terminal")
        timing = item.get("timing", "effective")
        if sequence not in {"terminal", "spinoff_before_split"} or timing not in {"effective", "after_last_trade"}:
            raise ValueError("Unknown reviewed settlement sequence or timing.")
        if (not identity or (identity,day) in seen or not reason or not evidence
                or any(not isinstance(link,str) or not link.startswith('https://') for link in evidence)
                or item.get('complete') is not True):
            raise ValueError('Settlement reviews need unique identity/date, complete=true, a reason and HTTPS evidence.')
        def legs(name):
            out=[]
            for leg in item.get(name, []):
                kind=leg['action']
                raw_value = leg.get("value")
                value = float(raw_value) if raw_value is not None else None
                target=leg.get('contraticker') or None
                marker = name == "source_markers"
                if (not kind or metadata_action(kind) != marker
                        or (value is None and not marker)
                        or (value is not None and (not math.isfinite(value) or value < 0))):
                    raise ValueError('Settlement legs must have finite nonnegative quantities.')
                if name=='receipts' and sequence == "terminal" and (kind not in {'acquisitioncash','acquisitionstock'}
                        or (kind=='acquisitionstock' and (value<=0 or target in {None,'N/A'}))):
                    raise ValueError('Receipts require exact USD cash or positively quantified mapped receiving securities.')
                out.append(Action('',day,kind,value,target))
            return tuple(out)
        source, receipts = legs('source_legs'), legs('receipts')
        markers = legs("source_markers")
        if not (source or markers) or not receipts:
            raise ValueError("A review must pin source rows and the complete final receipt package.")
        if timing == "after_last_trade" and (sequence != "terminal" or not any(
                marker.action == "delisted" for marker in markers)):
            raise ValueError("An after-last-trade settlement requires a pinned delisted marker and terminal sequence.")
        if sequence == "spinoff_before_split":
            for group in (source, receipts):
                _validate_spinoff_bundle(group)
            if next(leg.contraticker for leg in source if leg.action == "spinoff") != next(
                    leg.contraticker for leg in receipts if leg.action == "spinoff"):
                raise ValueError("A spinoff ordering review must preserve its receiving security.")
        result.append(SettlementReview(identity, day, source, receipts, reason, evidence,
                                       sequence, timing, markers))
        seen.add((identity,day))
    return result


def _validate_spinoff_bundle(legs):
    if sorted(leg.action for leg in legs) != ["spinoff", "spinoffdividend", "split"]:
        raise ValueError("Spinoff ordering needs one split and one paired stock distribution.")
    by_type = {leg.action: leg for leg in legs}
    child = by_type["spinoff"].contraticker
    if (child in {None, "N/A"} or by_type["spinoffdividend"].contraticker != child
            or by_type["split"].contraticker not in {None, "N/A"}
            or any(leg.value <= 0 for leg in legs)):
        raise ValueError("Spinoff ordering requires positive terms and a matched receiving security.")


def _signature(item):
    if item.value is None and metadata_action(item.action):
        return item.action, None, item.contraticker or ''
    if item.value is None or not math.isfinite(item.value):
        raise BacktestDataError('Invalid source value in a reviewed settlement package.')
    return item.action,Decimal(str(item.value)),item.contraticker or ''


def apply_settlement_reviews(events,reviews,after,through,securities):
    events=list(events)
    for review in reviews:
        labels=[ticker for ticker,identity in securities.items() if identity==review.security_id]
        if not after<review.date<=through or not labels:
            continue
        if len(labels)!=1:
            raise BacktestDataError('A settlement review maps to multiple priced identities.')
        ticker=labels[0]
        package=[item for item in events if item.ticker==ticker and item.date==review.date]
        economics=[item for item in package if not metadata_action(item.action)]
        observed = package if review.source_markers else economics
        expected = (*review.source_legs, *review.source_markers)
        if Counter(map(_signature, observed)) != Counter(map(_signature, expected)):
            raise BacktestDataError(f'Source package conflicts with settlement review for {ticker} on {review.date}; no partial or duplicate payout was accepted.')
        events=[item for item in events if item not in economics]
        timing = "source" if review.timing == "after_last_trade" else "effective"
        events = [replace(item, timing=timing) if item in package else item for item in events]
        reason=f'Complete reviewed settlement: {review.reason} Evidence: {"; ".join(review.evidence)}'
        events.extend(replace(item, ticker=ticker, timing=timing, reason=reason,
                              spinoff_before_split=review.sequence == "spinoff_before_split")
                      for item in review.receipts)
    return events
