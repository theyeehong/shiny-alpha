"""Reviewed announcements for upcoming exchange exits."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import math
from pathlib import Path
import tomllib
from urllib.parse import urlsplit

from shiny_alpha.backtest.models import BacktestDataError


def published_before_open(timestamp: date | datetime) -> bool:
    return (isinstance(timestamp, datetime)
            and timestamp.utcoffset() in {timedelta(hours=-5), timedelta(hours=-4)}
            and timestamp.time() < time(9, 30))


def notice_open_price(bar):
    """Return the executable raw opening price for a notice exit, if usable."""
    if bar is None or bar.volume is None or not math.isfinite(bar.volume) or bar.volume <= 0:
        return None
    try:
        return bar.raw_open
    except (ValueError, BacktestDataError):
        return None


@dataclass(frozen=True)
class OtcNotice:
    security_id: str
    published_at: date | datetime
    last_exchange_session: date
    source: str
    exchange_session_source: str
    kind: str = "otc_move"
    resume_on: date | None = None
    allow_same_day_open: bool = False

    @property
    def publication_date(self) -> date:
        return self.published_at.date() if isinstance(self.published_at, datetime) else self.published_at

    @property
    def order_reason(self) -> str:
        return f"announced_{self.kind}"

    def active_on(self, session: date) -> bool:
        if self.resume_on is not None and session >= self.resume_on:
            return False
        return (self.publication_date < session
                or (self.allow_same_day_open and session == self.publication_date
                    and published_before_open(self.published_at)))

    def provenance(self) -> dict:
        result = {"security_id": self.security_id, "kind": self.kind,
                  "published_at": self.published_at.isoformat(),
                  "last_exchange_session": self.last_exchange_session.isoformat(),
                  "source": self.source, "exchange_session_source": self.exchange_session_source}
        if self.resume_on is not None:
            result["resume_on"] = self.resume_on.isoformat()
        if self.allow_same_day_open:
            result["allow_same_day_open"] = True
        return result


def load_otc_notices(path: Path) -> dict[str, OtcNotice]:
    if not path.is_file():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != 1:
        raise ValueError("OTC notices require version=1.")
    notices = {}
    for row in data.get("notices", []):
        item = OtcNotice(**row)
        if (not isinstance(item.security_id, str) or not item.security_id.strip()
                or item.security_id in notices
                or not isinstance(item.published_at, date)
                or (isinstance(item.published_at, datetime)
                    and item.published_at.utcoffset() not in {timedelta(hours=-5), timedelta(hours=-4)})
                or type(item.last_exchange_session) is not date
                or item.kind not in {"otc_move", "unit_retirement", "merger_election", "spinoff"}
                or (item.kind == "spinoff" and (type(item.resume_on) is not date
                    or not item.publication_date < item.last_exchange_session < item.resume_on))
                or (item.kind != "spinoff" and item.resume_on is not None)
                or type(item.allow_same_day_open) is not bool
                or (item.allow_same_day_open and (item.kind != "otc_move"
                    or not published_before_open(item.published_at)))
                or any(urlsplit(link).scheme != "https" or not urlsplit(link).hostname
                       for link in (item.source, item.exchange_session_source))):
            raise ValueError("Exchange exit notices need a unique security ID, a supported kind, an Eastern "
                             "publication date or timestamp, a last exchange session and HTTPS evidence. "
                             "Same-day OTC exits require a verified timestamp before 9:30 a.m. Eastern.")
        notices[item.security_id] = item
    return notices
