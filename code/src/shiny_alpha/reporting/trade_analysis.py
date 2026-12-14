"""Trade attribution from completed, reconciled backtest ledgers."""

from bisect import bisect_right
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
import math
from statistics import stdev

ZERO = Decimal(0)
SHARE_TOLERANCE = Decimal("0.00000001")
TERMINAL = {"acquisitioncash", "acquisitionstock", "manual_cash_exit", "equitycancellation"}


def amount(row, key):
    return Decimal(str(row.get(key) or 0))


@dataclass
class Lot:
    quantity: Decimal
    cost: Decimal | None
    buy_date: date | None = None
    buy_session: str | None = None
    buy_fee: Decimal = ZERO
    buy_decision_date: date | None = None
    security_id: str | None = None


@dataclass
class StockTotals:
    buy_cost: Decimal = ZERO
    sell_net: Decimal = ZERO
    action_cash: Decimal = ZERO
    ending_mark: Decimal = ZERO
    stock_transfer: bool = False

    @property
    def pnl(self):
        return self.sell_net + self.action_cash + self.ending_mark - self.buy_cost

    @property
    def return_on_buy_cost(self):
        return self.pnl / self.buy_cost if self.buy_cost > 0 and not self.stock_transfer else None


@dataclass
class Fill:
    date: object
    ticker: str
    side: str
    session: str
    quantity: Decimal
    price: Decimal
    fee: Decimal
    target_weight: Decimal | None
    close_weight: Decimal | None
    exit_pnl: Decimal | None
    exit_return: Decimal | None
    reason: str


@dataclass(frozen=True)
class ClosedTrade:
    ticker: str
    buy_date: date
    sell_date: date
    buy_session: str
    sell_session: str
    quantity: Decimal
    buy_cost: Decimal
    sell_net: Decimal
    fees: Decimal
    sell_reason: str
    buy_decision_date: date | None = None
    security_id: str | None = None
    sell_decision_date: date | None = None

    @property
    def pnl(self):
        return self.sell_net - self.buy_cost

    @property
    def net_return(self):
        return self.pnl / self.buy_cost if self.buy_cost else None


@dataclass
class TradeAnalysis:
    stocks: dict
    fills: list
    allocations: list
    corporate_exits: list
    rejected_orders: int
    closed_trades: list[ClosedTrade]


@dataclass(frozen=True)
class MonthlyPortfolio:
    date: date
    first_session: date
    equity: Decimal
    cash: Decimal
    cash_weight: Decimal | None
    positions: list[tuple[str, Decimal, Decimal | None, Decimal]]
    annualized_volatility: float | None


def monthly_portfolio(data):
    """Use the last recorded close for holdings and all sessions for monthly risk."""
    flows, opening_flows = defaultdict(Decimal), defaultdict(Decimal)
    for row in data.funding or ():
        value = amount(row, "amount")
        flows[row["date"]] += value
        if row["session"] == "open":
            opening_flows[row["date"]] += value

    starts, closes, returns = {}, {}, defaultdict(list)
    previous = amount(data.manifest["configuration"], "initial_capital")
    for row in data.equity:
        day, nav = row["date"], amount(row, "equity")
        month = day.replace(day=1)
        starts.setdefault(month, day)
        closes[month] = row
        capital = previous + opening_flows[day]
        if capital > 0:
            returns[month].append(float((nav - previous - flows[day]) / capital))
        previous = nav

    dates = {row["date"] for row in closes.values()}
    positions_by_date = _by_date(row for row in data.holdings if row["date"] in dates)
    result = []
    for month, close in closes.items():
        day, nav, cash = close["date"], amount(close, "equity"), amount(close, "cash")
        holdings = sorted(positions_by_date[day], key=lambda row: (-amount(row, "market_value"), row["ticker"]))
        positions = []
        for row in holdings:
            market_value = amount(row, "market_value")
            weight = market_value / nav if nav > 0 else None
            positions.append((row["ticker"], amount(row, "quantity"), weight, market_value))
        volatility = stdev(returns[month]) * math.sqrt(252) if len(returns[month]) > 1 else None
        result.append(MonthlyPortfolio(day, starts[month], nav, cash, cash / nav if nav > 0 else None,
                                       positions, volatility))
    return result


def monthly_macro_decisions(months, decisions):
    """Find the last saved macro decision in force at the first session of each month."""
    effective_rows = sorted(
        ((row.get("execution_date") or row["decision_date"], row)
         for row in decisions if row.get("macro_mode") in {"observed", "ridge", "arima"}),
        key=lambda item: (item[0], item[1]["decision_date"]),
    )
    effective_dates = [day for day, _ in effective_rows]
    result = {}
    for month in months:
        index = bisect_right(effective_dates, month.first_session) - 1
        if index >= 0:
            result[month.date] = effective_rows[index][1]
    return result


@dataclass(frozen=True)
class MonthlyTradeEvent:
    date: date
    quantity: Decimal
    net_return: Decimal | None = None
    received: bool = False
    split_from: Decimal | None = None


@dataclass
class MonthlyTradeActivity:
    entries: list[MonthlyTradeEvent] = field(default_factory=list)
    exits: list[MonthlyTradeEvent] = field(default_factory=list)


def monthly_trade_activity(fills, corporate_exits, actions):
    """Group fills, stock transfers and splits by execution month and ticker."""
    months = defaultdict(lambda: defaultdict(MonthlyTradeActivity))
    for fill in fills:
        activity = months[fill.date.replace(day=1)][fill.ticker]
        events = activity.entries if fill.side == "buy" else activity.exits
        events.append(MonthlyTradeEvent(fill.date, fill.quantity, fill.exit_return))
    for day, ticker, shares, _, _, net_return, _ in corporate_exits:
        months[day.replace(day=1)][ticker].exits.append(MonthlyTradeEvent(day, shares, net_return))
    for action in actions:
        if action["action"] in {"spinoff", "acquisitionstock"} and amount(action, "new_quantity") > 0:
            day, ticker = action["date"], action["new_ticker"]
            months[day.replace(day=1)][ticker].entries.append(
                MonthlyTradeEvent(day, amount(action, "new_quantity"), received=True))
        if action["action"] == "split" and amount(action, "quantity") > 0:
            day, ticker = action["date"], action["ticker"]
            months[day.replace(day=1)][ticker].entries.append(
                MonthlyTradeEvent(day, amount(action, "new_quantity"), split_from=amount(action, "quantity")))
    return months


def _consume(lots, quantity):
    matches = []
    while lots and quantity > 0:
        lot = lots[0]
        matched = min(lot.quantity, quantity)
        fraction = matched / lot.quantity
        cost = lot.cost * fraction if lot.cost is not None else None
        fee = lot.buy_fee * fraction
        matches.append(Lot(matched, cost, lot.buy_date, lot.buy_session, fee,
                           lot.buy_decision_date, lot.security_id))
        if cost is not None:
            lot.cost -= cost
        lot.buy_fee -= fee
        quantity -= matched
        lot.quantity -= matched
        if lot.quantity <= SHARE_TOLERANCE:
            lots.popleft()
    if quantity > SHARE_TOLERANCE:
        raise ValueError("Trade report could not match the sold quantity to its recorded entries.")
    return matches


def _total_cost(matches):
    if any(match.cost is None for match in matches):
        return None
    return sum((match.cost for match in matches), ZERO)


def _closed_trade_rows(matches, order, quantity, proceeds, fee):
    for match in matches:
        # Allocate the sale across every consumed share, including shares with
        # no recorded buy. Carry balances so the last slice takes any residue.
        fraction = match.quantity / quantity
        net_part, fee_part = proceeds * fraction, fee * fraction
        proceeds -= net_part
        fee -= fee_part
        quantity -= match.quantity
        if match.buy_date is not None and match.cost is not None:
            yield ClosedTrade(order["ticker"], match.buy_date, order["date"], match.buy_session,
                              order.get("execution_session") or "open", match.quantity, match.cost,
                              net_part, match.buy_fee + fee_part, order.get("reason") or "",
                              match.buy_decision_date, match.security_id, order.get("decision_date"))


def _by_date(rows):
    result = defaultdict(list)
    for row in rows:
        result[row["date"]].append(row)
    return result


def order_time(row):
    return row["date"], row.get("execution_session") == "close"


def analyze_trades(data):
    stocks = defaultdict(StockTotals)
    lots = defaultdict(deque)
    orders = _by_date(sorted((row for row in data.orders if row["status"] == "filled"), key=order_time))
    actions, holdings = _by_date(data.actions), _by_date(data.holdings)
    weights = {(row.get("decision_date"), row["ticker"]): amount(row, "weight")
               for row in data.targets if row.get("weight") not in (None, "")}
    fills, allocations, corporate_exits, closed_trades = [], [], [], []
    for equity in data.equity:
        day = equity["date"]
        nav = amount(equity, "equity")
        close_weights = {row["ticker"]: amount(row, "market_value") / nav
                         for row in holdings[day]} if nav else {}
        terminal = {}
        for action in actions[day]:
            ticker, kind = action["ticker"], action["action"]
            cash = amount(action, "cash")
            if cash:
                stocks[ticker].action_cash += cash
            if kind == "split":
                for lot in lots[ticker]:
                    lot.quantity *= amount(action, "ratio")
            if kind in TERMINAL:
                if ticker not in terminal:
                    quantity = amount(action, "quantity")
                    terminal[ticker] = [quantity, _total_cost(_consume(lots[ticker], quantity)), ZERO, []]
                terminal[ticker][2] += cash
                terminal[ticker][3].append(kind)
            if kind in {"spinoff", "acquisitionstock"}:
                child = action["new_ticker"]
                lots[child].append(Lot(amount(action, "new_quantity"), None))
                stocks[ticker].stock_transfer = stocks[child].stock_transfer = True
        for ticker, (quantity, cost, cash, kinds) in terminal.items():
            if not quantity:
                continue
            stocks[ticker]
            pnl = cash - cost if cost is not None and "acquisitionstock" not in kinds else None
            corporate_exits.append((day, ticker, quantity, cash, pnl,
                                    pnl / cost if pnl is not None and cost else None, ", ".join(kinds)))

        for order in orders[day]:
            ticker, side = order["ticker"], order["side"]
            quantity, price = amount(order, "quantity"), amount(order, "fill_price")
            fee, notional = amount(order, "fees"), amount(order, "notional")
            pnl = result = None
            if side == "buy":
                cost = notional + fee
                lots[ticker].append(Lot(quantity, cost, day, order.get("execution_session") or "open", fee,
                                        order.get("decision_date"), order.get("security_id") or None))
                stocks[ticker].buy_cost += cost
            else:
                proceeds = notional - fee
                stocks[ticker].sell_net += proceeds
                matches = _consume(lots[ticker], quantity)
                closed_trades.extend(_closed_trade_rows(matches, order, quantity, proceeds, fee))
                cost = _total_cost(matches)
                if cost is not None:
                    pnl = proceeds - cost
                    result = pnl / cost if cost else None
            fills.append(Fill(
                day, ticker, side, order.get("execution_session") or "open", quantity, price, fee,
                weights.get((order.get("decision_date"), ticker)),
                close_weights.get(ticker, ZERO) if nav else None,
                pnl, result, order.get("reason") or "",
            ))

        if orders[day] or terminal or any(row["action"] == "spinoff" for row in actions[day]):
            allocations.append((day, amount(equity, "cash") / nav if nav else None,
                                sorted(close_weights.items(), key=lambda item: (-item[1], item[0]))))
    for row in holdings[data.equity[-1]["date"]]:
        stocks[row["ticker"]].ending_mark = amount(row, "market_value")

    fixed = data.metrics.get("fixed_notional")
    expected = (fixed["net_pnl_usd"] if fixed is not None else
                data.equity[-1]["equity"] - data.manifest["configuration"]["initial_capital"])
    total = sum((stock.pnl for stock in stocks.values()), ZERO)
    if not math.isclose(float(total), float(expected), abs_tol=.0001, rel_tol=1e-8):
        raise ValueError("Per-security P&L does not reconcile with the saved run.")
    return TradeAnalysis(dict(stocks), fills, allocations, corporate_exits,
                         sum(row["status"] == "rejected" for row in data.orders), closed_trades)
