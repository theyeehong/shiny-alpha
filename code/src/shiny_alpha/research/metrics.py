"""Daily return metrics with an explicit initial-capital anchor."""

from math import sqrt
from statistics import mean, stdev


def performance(rows, initial_capital):
    if len(rows) < 2:
        raise ValueError("At least two daily equity observations are required.")

    def series(field):
        previous, peak, drawdown, returns = initial_capital, initial_capital, 0.0, []
        for row in rows:
            value = float(row[field])
            if value < 0 or (previous == 0 and value != 0):
                raise ValueError("Negative equity or an unfunded rebound from bankruptcy cannot be measured by this cash-only model.")
            returns.append(value / previous - 1 if previous > 0 else 0.0)
            peak = max(peak, value)
            drawdown = min(drawdown, value / peak - 1)
            previous = value
        days = (rows[-1]["date"] - rows[0]["date"]).days + 1
        ratio = previous / initial_capital
        volatility = stdev(returns) * sqrt(252) if len(returns) > 1 else 0
        sharpe = mean(returns) * 252 / volatility if volatility > 0 else None
        return {"total_return": ratio - 1, "cagr": ratio ** (365.25 / days) - 1,
                "annualized_volatility": volatility, "sharpe_risk_free_zero": sharpe,
                "max_drawdown": drawdown, "final_equity": previous}

    return {"strategy_estimated_after_costs": series("equity"),
            "benchmark_gross_total_return": series("benchmark_equity"),
            "sessions": len(rows), "start": rows[0]["date"].isoformat(), "end": rows[-1]["date"].isoformat()}
