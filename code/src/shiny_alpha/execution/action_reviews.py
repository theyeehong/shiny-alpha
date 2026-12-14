"""Versioned reviews of action and price data discrepancies."""

from dataclasses import dataclass
from datetime import date
import math
from pathlib import Path
import tomllib


@dataclass(frozen=True)
class SplitReview:
    security_id: str
    ticker: str
    date: date
    ratio: float
    reason: str
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class ActionAliasReview:
    security_id: str
    source_ticker: str
    issuer_name: str
    reason: str
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class AdjustedCloseReview:
    security_id: str
    date: date
    source_closeadj: float
    verified_close: float
    reason: str
    evidence: tuple[str, ...]


def _review_file(path):
    path = Path(path)
    if not path.is_file():
        return {}
    content = tomllib.loads(path.read_text(encoding="utf-8"))
    if content.get("provider") != "sharadar_direct" or content.get("version") != 1:
        raise ValueError("Action-review file must declare version=1 and provider=sharadar_direct.")
    return content


def load_action_reviews(path):
    result, seen = [], set()
    for item in _review_file(path).get("missing_splits", []):
        day = date.fromisoformat(item["date"]) if isinstance(item["date"], str) else item["date"]
        ratio = float(item["ratio"])
        evidence = tuple(item["evidence"])
        identity = str(item["security_id"]).strip()
        key = (identity, day)
        if (not isinstance(day, date) or not math.isfinite(ratio) or ratio <= 0 or key in seen
                or not identity or not item["ticker"].strip() or not item["reason"].strip()
                or not evidence or any(not isinstance(link, str) or not link.startswith("https://") for link in evidence)):
            raise ValueError("A split review needs a unique permanent identity/date, positive ratio, reason and HTTPS evidence.")
        seen.add(key)
        result.append(SplitReview(identity, item["ticker"], day, ratio, item["reason"], evidence))
    return result


def load_action_alias_reviews(path):
    result, seen = [], set()
    for item in _review_file(path).get("action_aliases", []):
        review = ActionAliasReview(item["security_id"].strip(), item["source_ticker"].strip(),
                                   item["issuer_name"].strip().upper(), item["reason"].strip(),
                                   tuple(item["evidence"]))
        if (not all((review.security_id, review.source_ticker, review.issuer_name, review.reason))
                or review.source_ticker in seen or not review.evidence
                or any(not isinstance(link, str) or not link.startswith("https://") for link in review.evidence)):
            raise ValueError("An action alias needs a unique source ticker, permanent ID, issuer, reason and HTTPS evidence.")
        seen.add(review.source_ticker)
        result.append(review)
    return result


def load_adjusted_close_reviews(path):
    result, seen = [], set()
    for row in _review_file(path).get("adjusted_close_corrections", []):
        review = AdjustedCloseReview(row["security_id"].strip(), row["date"], float(row["source_closeadj"]),
                                     float(row["verified_close"]), row["reason"].strip(),
                                     tuple(row["evidence"]))
        key = (review.security_id, review.date)
        if (type(review.date) is not date or key in seen or not review.security_id or not review.reason
                or not all(math.isfinite(price) and price > 0 for price in
                           (review.source_closeadj, review.verified_close))
                or review.source_closeadj == review.verified_close or not review.evidence
                or any(not isinstance(link, str) or not link.startswith("https://") for link in review.evidence)):
            raise ValueError("An adjusted-close correction needs a unique identity/date, distinct positive prices, reason and HTTPS evidence.")
        seen.add(key)
        result.append(review)
    return result
