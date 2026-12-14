"""Report entry context using saved decisions and pinned security metadata."""

from decimal import Decimal, InvalidOperation
import json

from shiny_alpha.reporting.analysis import _component, file_hash


def entry_decisions(rows):
    result = {}
    for row in rows:
        if row.get("macro_mode") not in {"ridge", "observed", "arima"} and row.get("recession_probability") in (None, ""):
            continue
        day = row["decision_date"]
        if day in result:
            raise ValueError(f"Duplicate macro decision context on {day}.")
        result[day] = row
    return result


def macro_label(decision, field):
    """Values are already in percent, with a strict, unrounded high test."""
    try:
        value = Decimal(decision[f"macro_{field}_value"])
        threshold = Decimal(decision[f"macro_{field}_threshold"])
    except (KeyError, InvalidOperation, TypeError):
        return None
    if not value.is_finite() or not threshold.is_finite():
        return None
    return (f"{'High' if value > threshold else 'Not high'}: {value:.2f}%",
            f"Cutoff: {threshold:.2f}%")


def cash_policy_label(decision):
    try:
        probability = Decimal(str(decision["recession_probability"]))
        target = Decimal(str(decision["cash_target"]))
        spread = Decimal(str(decision["yield_curve_spread"]))
        risk = decision["recession_risk"]
        forecast_month = str(decision["yield_curve_target_month"])[:7]
    except (KeyError, InvalidOperation, TypeError):
        return None
    if not all(value.is_finite() for value in (probability, target, spread)) or risk not in {"low", "elevated", "high"}:
        return None
    lines = [f"{probability:.2%} ({risk})", f"Target month {forecast_month}",
             f"Spread {spread:+.2f} pp"]
    status = decision.get("credit_spread_status")
    if status == "ready":
        try:
            credit, lower, upper, curve_cash, credit_cash = (
                Decimal(str(decision[field])) for field in ("credit_spread", "credit_spread_lower_cutoff",
                    "credit_spread_upper_cutoff", "yield_curve_cash_target", "credit_spread_cash_target")
            )
        except (KeyError, InvalidOperation):
            lines.append("Credit unavailable")
        else:
            lines.extend([f"Credit {credit:.2f} pp", f"Cutoffs {lower:.2f}/{upper:.2f} pp",
                          f"Curve {curve_cash:.0%} / Baa {credit_cash:.0%}"])
    elif status:
        lines.append("Credit unavailable")
    return (*lines, f"Cash target {target:.2%}")


def load_trade_sectors(paths, report, trades):
    """Load sectors only from the exact normalization that generated the run."""
    manifest = report.manifest
    digest = manifest.get("normalized_manifest_sha256")
    if not digest or report.manifest["configuration"].get("universe") == "funds":
        return {}, {}
    if not any(trade.security_id for trade in trades):
        return {}, {}
    root = paths.data / "normalized/sharadar" / _component(manifest["source_run_id"]) / _component(manifest["normalization_id"])
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        return {}, {}
    if not root.resolve().is_relative_to((paths.data / "normalized/sharadar").resolve()):
        raise ValueError("Trade sector metadata is outside the normalized Sharadar directory.")
    if file_hash(manifest_path) != digest:
        raise ValueError("Pinned normalization manifest changed; cannot verify trade sectors.")
    source = json.loads(manifest_path.read_text(encoding="utf-8"))
    table = source.get("tables", {}).get("tickers", {})
    if "sector" not in table.get("types", {}):
        return {}, {}
    files = {manifest_path: digest}
    for entry in table["files"]:
        path = (root / entry["path"]).resolve()
        if not path.is_relative_to((root / "tickers").resolve()):
            raise ValueError("Trade sector metadata path is outside the pinned tickers dataset.")
        if not path.is_file():
            return {}, {}
        if file_hash(path) != entry["sha256"]:
            raise ValueError("Pinned tickers Parquet changed; cannot verify trade sectors.")
        files[path] = entry["sha256"]
    if len(files) == 1:
        return {}, {}
    try:
        import duckdb
    except ImportError:
        return {}, {}
    with duckdb.connect(config={"threads": "1"}) as connection:
        rows = connection.execute("""
            SELECT TRIM(permaticker), MIN(TRIM(sector))
            FROM read_parquet(?) WHERE LOWER(TRIM("table")) IN ('stocks', 'sep')
              AND permaticker IS NOT NULL AND NULLIF(TRIM(sector), '') IS NOT NULL
            GROUP BY TRIM(permaticker)
            HAVING COUNT(DISTINCT LOWER(TRIM(sector))) = 1
            """, [[str(path) for path in files if path != manifest_path]]).fetchall()
    return dict(rows), files
