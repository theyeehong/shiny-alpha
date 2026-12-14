"""Central strategy registration; CLI choices and required inputs come from here."""

from dataclasses import dataclass, replace
from typing import Callable

from shiny_alpha.signals.momentum import CompositeMomentumSignal, MomentumSignal
from shiny_alpha.signals.reversal import ReversalSignal
from shiny_alpha.signals.value import ValueSignal
from shiny_alpha.signals.indicators import BollingerSignal, RsiSignal


@dataclass(frozen=True)
class StrategyDefinition:
    factory: Callable
    required_tables: frozenset[str] = frozenset()
    assumptions: tuple[str, ...] = ()
    execution_model: str = "next_open"
    default_experiment: str = "configs/experiments/momentum.toml"
    manages_positions: bool = False
    fixed_notional_rebalance: bool = False
    lookback_mode: str | None = None
    signal_parameters: tuple[str, ...] = ()

    @property
    def supports_sizing(self):
        return self.manages_positions or self.fixed_notional_rebalance or self.execution_model == "close_to_open"


_MOMENTUM_PARAMETERS = ("lookback_months", "skip_months", "momentum_anchor")


STRATEGIES = {
    "momentum": StrategyDefinition(MomentumSignal, assumptions=(
        "Momentum ranks past fully adjusted closes using the configured calendar-month lookback, skip and anchor. Liquidity and risk windows end at the decision close.",
    ), fixed_notional_rebalance=True, lookback_mode="sweep", signal_parameters=_MOMENTUM_PARAMETERS),
    "composite_momentum": StrategyDefinition(
        CompositeMomentumSignal,
        assumptions=(
            "Within the eligible decision-date universe, each lookback ranks trailing fully adjusted returns from weakest to strongest. Exact ties receive their average rank.",
            "Composite score averages the lookback percentiles with equal weight. Every ranked stock needs valid data for every configured lookback. Liquidity and risk windows end at the decision close.",
        ),
        fixed_notional_rebalance=True,
        lookback_mode="composite",
        signal_parameters=_MOMENTUM_PARAMETERS,
        default_experiment="configs/experiments/composite_momentum.toml",
    ),
    "reversal": StrategyDefinition(
        ReversalSignal,
        assumptions=(
            "Short-term reversal ranks stocks from weakest to strongest over the configured number of sessions through the decision close.",
            "The ranking uses total returns from fully adjusted closes. The saved score is the negative of that trailing return.",
        ),
        default_experiment="configs/experiments/sp500_reversal.toml",
        signal_parameters=("reversal_lookback_sessions",),
    ),
    "value": StrategyDefinition(
        ValueSignal,
        required_tables=frozenset({"fundamentals", "daily"}),
        assumptions=(
            "Value ranks positive common earnings over market cap at the decision close.",
            "Earnings use the latest eligible as-reported trailing twelve months filed before the decision date. "
            "The filing-age limit is measured in calendar days.",
            "Market cap must be available on the decision session. Ambiguous identity and valuation matches "
            "are excluded.",
        ),
        default_experiment="configs/experiments/value.toml",
        signal_parameters=("value_max_filing_age_days",),
    ),
    "rsi": StrategyDefinition(
        RsiSignal,
        assumptions=(
            "Daily Wilder RSI entry below the configured threshold while the close is above its trend SMA.",
            "Exit on RSI recovery at or above the configured level or a close at or below the trend SMA.",
        ),
        default_experiment="configs/experiments/sp500_rsi.toml",
        signal_parameters=("rsi_period", "rsi_entry", "rsi_exit", "rsi_trend_sessions"),
        manages_positions=True,
    ),
    "bollinger": StrategyDefinition(
        BollingerSignal,
        assumptions=(
            "Daily entry at or below the lower Bollinger Band and exit at or above the upper band.",
            "Bands use the configured moving average and population standard deviation of split-adjusted closes.",
        ),
        default_experiment="configs/experiments/sp500_bollinger.toml",
        signal_parameters=("bollinger_period", "bollinger_width"),
        manages_positions=True,
    ),
}

# Lazy factory avoids importing configuration/market objects while registering.
def overnight_signal(config):
    from shiny_alpha.signals.overnight import OvernightSignal
    return OvernightSignal(config)

STRATEGIES['overnight']=StrategyDefinition(overnight_signal,frozenset({'funds'}),(
    'Unconditional long exposure from each regular-session close to the next session open, including weekends and holidays. No final close entry without an in-period next-session exit.',
    'Idealized closing-price sizing uses the final raw close plus slippage and fees to select affordable whole shares; not a causal market-on-close execution claim.',
    'Morning sale proceeds fund afternoon purchases. No settlement restrictions, cash interest, or external deposits are modeled.',
    'Raw opens are reconstructed from the source split-adjusted open times raw-close/split-adjusted-close. Source rounding and daily bars do not establish executable auction prices or capacity.',
),execution_model='close_to_open',default_experiment='configs/experiments/soxl_overnight.toml')


def overnight_down_day_signal(config):
    from shiny_alpha.signals.overnight import DownDayOvernightSignal
    return DownDayOvernightSignal(config)


STRATEGIES["overnight_down_day"] = replace(
    STRATEGIES["overnight"],
    factory=overnight_down_day_signal,
    assumptions=(
        "Enter at the regular close only when the same session's split-adjusted close is strictly below its split-adjusted open.",
        "Sell at the next regular open, including weekend and holiday gaps. The exit does not depend on the next day's signal.",
        "Flat and up sessions create no new entry. No final close entry without an in-period exit.",
        "The entry signal and whole-share sizing use the final close for that same close fill. This is an idealized execution assumption.",
        *STRATEGIES["overnight"].assumptions[2:],
    ),
    default_experiment="configs/experiments/soxl_overnight_down_day.toml",
)


def strategy_names():
    return tuple(sorted(STRATEGIES))


def strategy_definition(name):
    try:
        return STRATEGIES[name]
    except KeyError:
        raise ValueError(f"Unknown strategy {name!r}. Available: {', '.join(strategy_names())}.") from None
