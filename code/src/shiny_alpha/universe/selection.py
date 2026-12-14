"""Independent candidate universes, evaluated at the strategy's decision close."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date

from shiny_alpha.backtest.models import BacktestDataError


@dataclass(frozen=True)
class MembershipSelection:
    security_ids: frozenset[str] | None
    source_count: int | None = None
    reference_date: date | None = None


def prior_quarter_end(asof):
    month = (asof.month - 1) // 3 * 3 + 3
    end = date(asof.year, month, monthrange(asof.year, month)[1])
    if end <= asof:
        return end
    month -= 3
    return date(asof.year if month else asof.year - 1, month or 12,
                monthrange(asof.year if month else asof.year - 1, month or 12)[1])


class Sp500History:
    """Replay effective events after the latest complete prior quarterly state.

    Current/refresh records are never historical seeds. Events on the seed
    date are already reflected by that complete snapshot and are not replayed.
    A missing expected quarter is an error, rather than a stale carry-forward.
    """
    def __init__(self, records):
        self.snapshots, self.events = {}, []
        for day, action, ticker in records:
            action = str(action or "").strip().lower()
            if action == "historical":
                self.snapshots.setdefault(day, []).append(ticker)
            elif action != "current":
                self.events.append((day, action, ticker))
        self.events.sort(key=lambda item: item[0])

    def members(self, asof):
        baseline = prior_quarter_end(asof)
        rows = self.snapshots.get(baseline)
        if not rows:
            raise BacktestDataError(f"S&P 500 requires a complete historical snapshot for {baseline}, on or before decision {asof}. No current or future member list was substituted.")
        if any(not isinstance(ticker, str) or not ticker.strip() or ticker.strip() == "N/A" for ticker in rows):
            raise BacktestDataError("Invalid ticker in S&P 500 historical snapshot.")
        members = set(rows)
        if len(members) != len(rows):
            raise BacktestDataError("Duplicate security labels in S&P 500 historical snapshot.")
        seen = set()
        for day, action, ticker in self.events:
            if day > asof:
                break
            if day <= baseline:
                continue
            if action not in {"added", "removed"} or not ticker or ticker == "N/A":
                raise BacktestDataError("Unsupported or invalid S&P 500 membership event before the decision cutoff.")
            if (day, ticker) in seen:
                raise BacktestDataError("Duplicate/conflicting S&P 500 membership events on one date.")
            seen.add((day, ticker))
            if action == "added":
                if ticker in members:
                    raise BacktestDataError(f"S&P 500 addition for existing member {ticker} on {day}; review source history.")
                members.add(ticker)
            else:
                if ticker not in members:
                    raise BacktestDataError(f"S&P 500 removal for absent member {ticker} on {day}; review source history.")
                members.remove(ticker)
        if not members:
            raise BacktestDataError("Historical S&P 500 membership is empty at the decision cutoff.")
        return frozenset(members), baseline


class AllEquities:
    def __init__(self, market):
        pass

    def select(self, asof):
        return MembershipSelection(None)


class ExplicitFunds:
    def __init__(self,market):
        self.market=market

    def select(self,asof):
        return MembershipSelection(frozenset(self.market.security_id(ticker) for ticker in self.market.config.tickers),len(self.market.config.tickers))


class HistoricalSp500:
    def __init__(self, market):
        self.market = market
        if not {"date", "action", "ticker"} <= set(market.catalog.types.get("sp500", {})):
            raise BacktestDataError("Historical S&P 500 universe requires date, action and ticker in normalized sp500.")
        rows = market.connection.execute(
            'SELECT date,action,ticker FROM sp500 WHERE date<=? ORDER BY date,ticker,action',
            [market.config.end]).fetchall()
        self.history = Sp500History(rows)

    def select(self, asof):
        members, baseline = self.history.members(asof)
        mapped = {}
        missing = []
        for ticker in members:
            security_id = self.market.source_security_ids.get(ticker)
            if security_id is None:
                missing.append(ticker)
            else:
                mapped[ticker] = security_id
        if missing:
            raise BacktestDataError(f"S&P 500 members lack unambiguous equity identities on {asof}: {', '.join(sorted(missing)[:8])}.")
        ids = frozenset(mapped.values())
        if len(ids) != len(members):
            raise BacktestDataError("Multiple S&P 500 member labels map to the same security identity.")
        return MembershipSelection(ids, len(members), baseline)


@dataclass(frozen=True)
class UniverseDefinition:
    factory: object
    required_tables: frozenset[str] = frozenset()
    assumptions: tuple[str, ...] = ()


UNIVERSES = {
    'funds': UniverseDefinition(ExplicitFunds,frozenset({'funds'}),(
        'An explicit research basket from funds/SFP, including any user-selected leveraged ETF; stock universe membership and momentum filters do not apply. Historical identities are retained and current active-status filters are not used.',
    )),
    "all": UniverseDefinition(AllEquities, assumptions=(
        "The all universe adds no index-membership restriction. Instrument-category, price, liquidity and history/risk requirements still determine signal eligibility.",
    )),
    "sp500": UniverseDefinition(HistoricalSp500, frozenset({"sp500"}), (
        "S&P 500 membership is reconstructed at each decision close from the latest complete quarter-end historical snapshot plus subsequent effective additions/removals through that close. Current refresh lists and future membership rows are not used.",
        "Source membership dates do not distinguish market open from close; effective changes are included at the decision close. Historical publication timestamps and original data vintages are not reconstructed. Missing required quarterly snapshots or identity mappings stop the run.",
        "Index membership filters new selections before top-N allocation. Existing positions and corporate-action receipts remain accounted for and are reconsidered at scheduled strategy decisions, without forced intraperiod index-change exits.",
    )),
}


def universe_names():
    return tuple(sorted(UNIVERSES))


def universe_definition(name):
    try:
        return UNIVERSES[name]
    except KeyError:
        raise ValueError(f"Unknown universe {name!r}. Available: {', '.join(universe_names())}.") from None


class UniverseFilteredSignal:
    """Apply membership to ranked candidates before the engine selects top N."""
    def __init__(self, signal, universe, macro_filter=None):
        self.signal, self.universe, self.macro_filter = signal, universe, macro_filter
        self.decision_metadata = {}
        self._defensive_ids = None

    def candidates(self, market, asof):
        selection = self._selection(asof)
        rank_in_universe = getattr(self.signal, "rank_in_universe", None)
        if rank_in_universe is not None:
            return rank_in_universe(market, asof, selection.security_ids)
        return self._filter(self.signal.candidates(market, asof), selection)

    def trade_intents(self, market, asof, held):
        selection = self._selection(asof)
        entries, exits = self.signal.trade_intents(market, asof, held)
        if self._defensive_ids is not None:
            exits = dict(exits)
            for ticker in held:
                if market.security_id(ticker) not in self._defensive_ids:
                    exits.setdefault(ticker, "macro_defensive_exit")
        return self._filter(entries, selection), exits

    def _selection(self, asof):
        selection = self.universe.select(asof)
        self.decision_metadata = {"universe_size": selection.source_count,
                                  "universe_reference_date": selection.reference_date}
        if self.macro_filter is not None:
            selection, metadata, self._defensive_ids = self.macro_filter.apply(selection, asof)
            self.decision_metadata.update(metadata)
        return selection

    @staticmethod
    def _filter(candidates, selection):
        if selection.security_ids is None:
            return candidates
        return [item for item in candidates if item.security_id in selection.security_ids]
