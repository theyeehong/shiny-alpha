"""Validated experiment settings, independent of strategy implementation."""

from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
import math
import tomllib

from shiny_alpha.portfolio.construction import allocation_names
from shiny_alpha.portfolio.covariance import (
    DEFAULT_COVARIANCE_SESSIONS, DEFAULT_COVARIANCE_SHRINKAGE,
)
from shiny_alpha.portfolio.selection import SELECTION_METHODS
from shiny_alpha.research.arima import (
    ARIMA_MIN_OBSERVATIONS, ARIMA_ORDERS, DEFAULT_INFLATION_ARIMA, DEFAULT_RATE_ARIMA,
)


MACRO_REGIMES = ("off", "observed", "ridge", "arima")
ARIMA_SETTINGS = ("macro_arima_rate_order", "macro_arima_rate_window_months",
                  "macro_arima_inflation_order", "macro_arima_inflation_window_months")


def valid_cash_bands(cutoffs, targets):
    return (isinstance(cutoffs, (list, tuple)) and len(cutoffs) == 2
            and isinstance(targets, (list, tuple)) and len(targets) == 3
            and all(type(value) in (int, float) and math.isfinite(value) for value in (*cutoffs, *targets))
            and 0 < cutoffs[0] < cutoffs[1] < 1
            and 0 <= targets[0] <= targets[1] <= targets[2] < 1)


@dataclass(frozen=True)
class BacktestConfig:
    start: date = date(2000, 1, 1)
    end: date = date(2025, 12, 31)
    initial_capital: float = 5000
    benchmark: str = "SPY"
    rebalance: str = "monthly"
    lookback_months: int | tuple[int, ...] = 12
    skip_months: int = 1
    momentum_anchor: str = "month_end"
    liquidity_sessions: int = 20
    volatility_sessions: int = 63
    min_price: float = 5
    min_average_dollar_volume: float = 5_000_000
    category_terms: tuple[str, ...] = ("Domestic Common Stock",)
    universe: str = "all"
    strategy: str = "momentum"
    indicator_backend: str = "cpu"
    allocation: str = "equal_weight"
    selection: str = "rank"
    selection_pool_size: int = 20
    holdings: int = 10
    max_weight: float = 0.20
    covariance_sessions: int = DEFAULT_COVARIANCE_SESSIONS
    covariance_shrinkage: float = DEFAULT_COVARIANCE_SHRINKAGE
    cash_reserve: float = 0.02
    slippage_bps: float = 10
    dividend_withholding: float = 0.30
    dividend_basis: str = "auto"
    source_price_tick: float = 0.001
    memory_limit: str = "8GB"
    threads: int = 4
    verify_input_hashes: bool = True
    fee_config: str = "configs/brokers/moomoo_malaysia.toml"
    outcome_overrides: str = ""
    tickers: tuple[str, ...] = ()
    sizing_mode: str = "compound"
    daily_budget: float = 1000
    entry_budget: float = 1000
    reversal_lookback_sessions: int = 5
    value_max_filing_age_days: int = 180
    rsi_period: int = 14
    rsi_entry: float = 30
    rsi_exit: float = 50
    rsi_trend_sessions: int = 200
    bollinger_period: int = 20
    bollinger_width: float = 2
    macro_regime: str = "off"
    macro_horizon_months: int = 3
    macro_window_months: int = 120
    macro_percentile: float = 0.75
    macro_ridge_penalty: float = 1.0
    macro_arima_rate_order: tuple[int, int, int] = DEFAULT_RATE_ARIMA[0]
    macro_arima_rate_window_months: int = DEFAULT_RATE_ARIMA[1]
    macro_arima_inflation_order: tuple[int, int, int] = DEFAULT_INFLATION_ARIMA[0]
    macro_arima_inflation_window_months: int = DEFAULT_INFLATION_ARIMA[1]
    cash_policy: str = "off"
    yield_curve_probability_cutoffs: tuple[float, float] = (0.15, 0.30)
    yield_curve_cash_targets: tuple[float, float, float] = (0.02, 0.15, 0.30)
    credit_spread_window_months: int = 120
    credit_spread_percentiles: tuple[float, float] = (0.80, 0.95)
    credit_spread_cash_targets: tuple[float, float, float] = (0.02, 0.15, 0.30)

    def __post_init__(self):
        from shiny_alpha.data.storage.engine import processing_config
        processing_config(self.memory_limit, self.threads, Path("."))
        for name in ("skip_months", "liquidity_sessions", "volatility_sessions",
                     "holdings", "reversal_lookback_sessions", "rsi_period",
                     "rsi_trend_sessions", "bollinger_period"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be an integer.")
        from shiny_alpha.strategies.registry import strategy_definition
        from shiny_alpha.universe.selection import universe_definition
        strategy_spec=strategy_definition(self.strategy)
        if self.cash_policy not in {"off", "yield_curve", "yield_curve_credit"}:
            raise ValueError("Cash policy must be off, yield_curve, or yield_curve_credit.")
        if self.cash_policy != "off":
            if (self.strategy not in {"momentum", "composite_momentum"} or self.rebalance != "monthly"
                    or self.sizing_mode != "compound"):
                raise ValueError("Cash policies require monthly momentum or composite momentum with compound sizing.")
            cutoffs = self.yield_curve_probability_cutoffs
            targets = self.yield_curve_cash_targets
            if not valid_cash_bands(cutoffs, targets):
                raise ValueError("Yield-curve cash policy needs two ascending probability cutoffs and three nondecreasing cash targets, as fractions.")
            object.__setattr__(self, "yield_curve_probability_cutoffs", tuple(cutoffs))
            object.__setattr__(self, "yield_curve_cash_targets", tuple(targets))
        if self.cash_policy == "yield_curve_credit":
            if type(self.credit_spread_window_months) is not int or self.credit_spread_window_months < 12:
                raise ValueError("Credit-spread percentile history must be at least 12 calendar months.")
            if not valid_cash_bands(self.credit_spread_percentiles, self.credit_spread_cash_targets):
                raise ValueError("Credit-spread cash policy needs two ascending percentiles and three nondecreasing cash targets, as fractions.")
            object.__setattr__(self, "credit_spread_percentiles", tuple(self.credit_spread_percentiles))
            object.__setattr__(self, "credit_spread_cash_targets", tuple(self.credit_spread_cash_targets))
        if self.macro_regime not in MACRO_REGIMES:
            raise ValueError("Macro regime must be off, observed, ridge or arima.")
        if self.macro_regime != "off" and (self.universe == "funds" or strategy_spec.execution_model != "next_open"):
            raise ValueError("The macro sector filter requires a stock universe.")
        if (type(self.macro_horizon_months) is not int or not 1 <= self.macro_horizon_months <= 24
                or type(self.macro_window_months) is not int or self.macro_window_months < 12
                or not 0 < self.macro_percentile < 1
                or not math.isfinite(self.macro_ridge_penalty) or not 1e-8 <= self.macro_ridge_penalty <= 1e8):
            raise ValueError("Invalid macro horizon, window, percentile or ridge penalty.")
        for series in ("rate", "inflation"):
            order_key = f"macro_arima_{series}_order"
            order = getattr(self, order_key)
            if (not isinstance(order, (list, tuple)) or any(type(term) is not int for term in order)
                    or tuple(order) not in ARIMA_ORDERS):
                raise ValueError(f"{order_key} must be one of {ARIMA_ORDERS}.")
            object.__setattr__(self, order_key, tuple(order))
            months = getattr(self, f"macro_arima_{series}_window_months")
            if type(months) is not int or months < ARIMA_MIN_OBSERVATIONS:
                raise ValueError(f"ARIMA {series} window must be at least {ARIMA_MIN_OBSERVATIONS} months.")
        if self.indicator_backend not in {"cpu", "batched_cpu", "cuda"}:
            raise ValueError("Indicator backend must be cpu, batched_cpu or cuda.")
        if self.indicator_backend != "cpu" and not (
            strategy_spec.lookback_mode or self.strategy in {"rsi", "bollinger"}
        ):
            raise ValueError("Batched and CUDA indicator backends apply to momentum, composite momentum, RSI and Bollinger.")
        if self.sizing_mode not in {'compound','fixed_notional'}:
            raise ValueError('Sizing mode must be compound or fixed_notional.')
        if not math.isfinite(self.daily_budget) or self.daily_budget<=0:
            raise ValueError('Daily budget must be finite and positive.')
        if not math.isfinite(self.entry_budget) or self.entry_budget <= 0:
            raise ValueError("Entry budget must be finite and positive.")
        if self.sizing_mode=='fixed_notional':
            overnight = strategy_spec.execution_model == "close_to_open"
            if not strategy_spec.supports_sizing:
                raise ValueError("Fixed-notional sizing requires momentum, composite momentum, RSI, Bollinger or an overnight strategy.")
            budget = self.daily_budget if overnight else self.entry_budget
            if self.initial_capital != budget or self.cash_reserve != 0:
                raise ValueError("Fixed-notional runs require initial_capital equal to the applicable budget and cash_reserve=0.")
            if not overnight and self.allocation != "equal_weight":
                raise ValueError("Fixed entries use equal dollar budgets per position.")
        universe_definition(self.universe)
        if len(set(self.tickers))!=len(self.tickers) or any(not isinstance(ticker,str) or not ticker.strip() for ticker in self.tickers):
            raise ValueError('Specify unique nonempty target tickers.')
        if strategy_spec.execution_model=='close_to_open' and (self.universe!='funds' or not self.tickers or self.holdings<len(self.tickers)):
            raise ValueError('Overnight requires universe=funds, explicit tickers and holdings covering the whole basket; use configs/experiments/soxl_overnight.toml.')
        if self.universe=='funds' and strategy_spec.execution_model!='close_to_open':
            raise ValueError('The explicit fund universe requires a close-to-open strategy.')
        if self.start >= self.end:
            raise ValueError("Backtest start must precede end.")
        numbers = (self.initial_capital, self.min_price, self.min_average_dollar_volume,
                   self.max_weight, self.cash_reserve, self.slippage_bps, self.dividend_withholding,
                   self.source_price_tick)
        if not all(math.isfinite(value) for value in numbers):
            raise ValueError("Backtest numeric settings must be finite.")
        if self.initial_capital <= 0 or self.min_price <= 0 or self.min_average_dollar_volume < 0:
            raise ValueError("Capital/price must be positive; liquidity cannot be negative.")
        if self.source_price_tick <= 0:
            raise ValueError("Source price rounding increment must be positive.")
        if isinstance(self.lookback_months, (list, tuple)):
            if not strategy_spec.lookback_mode:
                raise ValueError("A lookback_months array requires momentum or composite momentum.")
            object.__setattr__(self, "lookback_months", tuple(self.lookback_months))
        periods = self.momentum_lookbacks
        if not periods or any(type(period) is not int or not 0 <= self.skip_months < period for period in periods):
            raise ValueError("Each lookback_months value must be an integer greater than skip_months, which must be nonnegative.")
        if len(set(periods)) != len(periods):
            raise ValueError("Momentum lookback_months values must be unique.")
        if strategy_spec.lookback_mode == "composite" and len(periods) < 2:
            raise ValueError("Composite momentum requires at least two lookback_months values.")
        if type(self.value_max_filing_age_days) is not int or not 1 <= self.value_max_filing_age_days <= 3660:
            raise ValueError("Value filing age must be an integer between 1 and 3660 calendar days.")
        if self.reversal_lookback_sessions < 1:
            raise ValueError("Reversal lookback must be at least one session.")
        if min(self.rsi_period, self.rsi_trend_sessions, self.bollinger_period) < 2:
            raise ValueError("Indicator lookbacks must be at least two sessions.")
        if not 0 < self.rsi_entry < self.rsi_exit < 100:
            raise ValueError("Require 0 < rsi_entry < rsi_exit < 100.")
        if not math.isfinite(self.bollinger_width) or self.bollinger_width <= 0:
            raise ValueError("Bollinger width must be finite and positive.")
        if self.liquidity_sessions < 1 or self.volatility_sessions < 2 or self.holdings < 1:
            raise ValueError("Lookback windows and holdings count must be positive.")
        if not 0 < self.max_weight <= 1 or not 0 <= self.cash_reserve < 1:
            raise ValueError("Invalid position cap or cash reserve.")
        if not 0 <= self.slippage_bps < 10000 or not 0 <= self.dividend_withholding <= 1:
            raise ValueError("Invalid slippage or dividend withholding assumption.")
        daily = strategy_spec.execution_model == 'close_to_open' or strategy_spec.manages_positions
        schedules = {'daily'} if daily else {'monthly', 'weekly'}
        if self.strategy == "value":
            schedules = {"quarterly"}
        if self.rebalance not in schedules:
            raise ValueError(f"Allowed decision schedules for {self.strategy}: {', '.join(sorted(schedules))}.")
        if self.momentum_anchor not in {"month_end", "rolling_calendar"}:
            raise ValueError("Momentum anchor must be month_end or rolling_calendar.")
        if self.allocation not in allocation_names():
            raise ValueError("Unknown portfolio constructor.")
        if self.allocation == "minimum_variance":
            if daily or self.sizing_mode != "compound":
                raise ValueError("Minimum variance requires scheduled stock rebalances with compound sizing.")
        if self.selection not in SELECTION_METHODS:
            raise ValueError("Unknown portfolio selection method.")
        if self.selection == "low_variance":
            if daily:
                raise ValueError("Low-variance selection requires scheduled stock rebalances.")
            if type(self.selection_pool_size) is not int or self.selection_pool_size < self.holdings:
                raise ValueError("The selection pool size must be an integer at least as large as holdings.")
        if self.allocation == "minimum_variance" or self.selection == "low_variance":
            if type(self.covariance_sessions) is not int or self.covariance_sessions < 2:
                raise ValueError("Covariance estimation needs at least two sessions.")
            if (type(self.covariance_shrinkage) not in (int, float)
                    or not 0 < self.covariance_shrinkage <= 1):
                raise ValueError("Covariance shrinkage must be greater than zero and at most one.")
        if self.dividend_basis not in {"auto", "raw", "split_adjusted"}:
            raise ValueError("Dividend basis must be auto, raw or split_adjusted.")
        if not self.benchmark.strip() or any(not term.strip() for term in self.category_terms):
            raise ValueError("Benchmark and configured category terms cannot be blank.")

    @property
    def uses_fred(self):
        return self.macro_regime != "off" or self.cash_policy != "off"

    @property
    def momentum_lookbacks(self):
        return self.lookback_months if isinstance(self.lookback_months, tuple) else (self.lookback_months,)

    @classmethod
    def load(cls, path: Path, processing=None, *, overrides=None, macro_dir: Path | None = None):
        with path.open("rb") as handle:
            values = tomllib.load(handle)["backtest"]
        if processing is not None:
            for name, value in processing.to_dict().items():
                values.setdefault(name, value)
        values.update(overrides or {})
        mode = values.get("macro_regime", "off")
        if macro_dir is not None and macro_dir.is_dir() and mode in ("ridge", "observed", "arima"):
            profile = macro_dir / f"{mode}.toml"
            with profile.open("rb") as handle:
                settings = tomllib.load(handle).get("macro")
            if settings is None or not isinstance(settings, dict):
                raise ValueError(f"Expected a [macro] table in {profile.name}.")
            allowed = {"macro_window_months", "macro_percentile"}
            if mode == "ridge":
                allowed.update(("macro_horizon_months", "macro_ridge_penalty"))
            elif mode == "arima":
                allowed.update(("macro_horizon_months", *ARIMA_SETTINGS))
            if unknown := settings.keys() - allowed:
                raise ValueError(f"Unknown {mode} macro settings: {', '.join(sorted(unknown))}.")
            for name, value in settings.items():
                values.setdefault(name, value)
        cash_policy = values.get("cash_policy", "off")
        if macro_dir is not None and cash_policy in {"yield_curve", "yield_curve_credit"}:
            with (macro_dir / "yield_curve_cash.toml").open("rb") as handle:
                cash = tomllib.load(handle).get("cash")
            if not isinstance(cash, dict) or cash.keys() != {"probability_cutoffs", "cash_targets"}:
                raise ValueError("yield_curve_cash.toml needs probability_cutoffs and cash_targets under [cash].")
            values.update(yield_curve_probability_cutoffs=cash["probability_cutoffs"],
                          yield_curve_cash_targets=cash["cash_targets"])
        if macro_dir is not None and cash_policy == "yield_curve_credit":
            with (macro_dir / "credit_spread_cash.toml").open("rb") as handle:
                credit = tomllib.load(handle).get("cash")
            if not isinstance(credit, dict) or credit.keys() != {"window_months", "percentiles", "cash_targets"}:
                raise ValueError("credit_spread_cash.toml needs window_months, percentiles and cash_targets under [cash].")
            values.update(credit_spread_window_months=credit["window_months"],
                          credit_spread_percentiles=credit["percentiles"],
                          credit_spread_cash_targets=credit["cash_targets"])
        for name in ("start", "end"):
            if isinstance(values.get(name), str):
                values[name] = date.fromisoformat(values[name])
        if "category_terms" in values:
            values["category_terms"] = tuple(values["category_terms"])
        if 'tickers' in values:
            values['tickers']=tuple(values['tickers'])
        return cls(**values)

    def to_dict(self):
        result = asdict(self)
        if self.selection == "rank":
            result.pop("selection")
            result.pop("selection_pool_size")
        if self.allocation != "minimum_variance" and self.selection != "low_variance":
            result.pop("covariance_sessions")
            result.pop("covariance_shrinkage")
        if self.strategy != "value":
            result.pop("value_max_filing_age_days")
        if self.macro_regime == "off":
            result = {key: value for key, value in result.items() if not key.startswith("macro_")}
        elif self.macro_regime == "arima":
            result.pop("macro_ridge_penalty")
        else:
            for name in ARIMA_SETTINGS:
                result.pop(name)
        if self.cash_policy == "off":
            result = {key: value for key, value in result.items()
                      if key != "cash_policy" and not key.startswith("yield_curve_")}
        if self.cash_policy != "yield_curve_credit":
            result = {key: value for key, value in result.items() if not key.startswith("credit_spread_")}
        result.update(start=self.start.isoformat(), end=self.end.isoformat())
        return result
