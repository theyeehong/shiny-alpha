"""Download all ALFRED validity intervals through the FRED v1 API."""

import json
import re
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen


OBSERVATIONS_URL = "https://api.stlouisfed.org/fred/series/observations"


class FredError(RuntimeError):
    """Credential-free FRED/ALFRED diagnostic."""


class FredClient:
    def __init__(self, api_key, *, timeout=60, attempts=4, page_size=10000):
        if not re.fullmatch(r"[a-z0-9]{32}", api_key):
            raise FredError("Set your 32-character FRED_API_KEY in code/.env or the environment.")
        if min(timeout, attempts, page_size) < 1 or page_size > 100000:
            raise ValueError("Invalid FRED request settings.")
        self._api_key = api_key
        self.timeout, self.attempts, self.page_size = timeout, attempts, page_size

    def _get(self, parameters):
        query = urlencode({**parameters, "api_key": self._api_key, "file_type": "json"})
        for attempt in range(self.attempts):
            try:
                with urlopen(f"{OBSERVATIONS_URL}?{query}", timeout=self.timeout) as response:
                    return json.load(response)
            except HTTPError as error:
                code = error.code
                error.close()
                if code != 429 and not 500 <= code < 600 or attempt + 1 == self.attempts:
                    raise FredError(f"FRED request failed (HTTP {code}); check the key and request settings.") from None
            except (URLError, OSError) as error:
                if attempt + 1 == self.attempts:
                    raise FredError(f"FRED connection failed ({type(error).__name__}).") from None
            except (ValueError, UnicodeError):
                raise FredError("FRED returned an unreadable JSON response.") from None
            sleep(2 ** attempt)

    def pages(self, series, observation_start, as_of):
        offset, total = 0, None
        while True:
            payload = self._get({"series_id": series, "observation_start": observation_start.isoformat(),
                "observation_end": as_of.isoformat(), "realtime_start": "1776-07-04",
                "realtime_end": as_of.isoformat(), "output_type": 1, "units": "lin",
                "sort_order": "asc", "limit": self.page_size, "offset": offset})
            try:
                count, actual_offset = int(payload["count"]), int(payload["offset"])
                rows = payload["observations"]
            except (ValueError, TypeError, KeyError):
                raise FredError(f"Unexpected FRED response for {series}.") from None
            if (count < 1 or actual_offset != offset or not isinstance(rows, list) or not rows
                    or offset + len(rows) > count or (total is not None and count != total)):
                raise FredError(f"Empty or inconsistent vintage pages for {series}; retry the download.")
            yield payload
            offset += len(rows)
            total = count
            if offset == total:
                return
