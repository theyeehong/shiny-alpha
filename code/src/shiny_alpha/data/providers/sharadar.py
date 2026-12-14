"""Direct Sharadar API; no Nasdaq Data Link endpoints or credentials."""

from contextlib import contextmanager
from http.client import HTTPException
import json
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from shiny_alpha.core.config import DownloadSettings


BASE_URL = "https://api.sharadar.com/v1.0"
TABLES = frozenset({
    "descriptions", "tickers", "actions", "stocks", "fundamentals", "daily",
    "events", "sp500", "funds", "metrics", "insiders", "holdings",
    "holdings_ticker", "holdings_investor",
})
REQUIRED_COLUMNS = {
    "descriptions": {"table", "indicator"},
    "tickers": {"ticker", "permaticker", "isdelisted"},
    "actions": {"date", "action", "ticker"},
    "stocks": {"ticker", "date", "close", "closeadj", "closeunadj"},
    "funds": {"ticker", "date", "close", "closeadj", "closeunadj"},
    "fundamentals": {"ticker", "dimension", "reportperiod"},
    "daily": {"ticker", "date", "marketcap"},
    "events": {"ticker", "date", "eventcodes"},
    "sp500": {"ticker", "date", "action"},
    "metrics": {"ticker", "date"},
    "insiders": {"ticker"},
    "holdings": {"ticker", "investorid", "date"},
    "holdings_ticker": {"ticker", "date"},
    "holdings_investor": {"investorid", "date"},
}


class ProviderError(RuntimeError):
    """Safe-to-display provider failure; never contains URLs or credentials."""


class RetryableError(ProviderError):
    pass


class SecureRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise ProviderError("Provider redirected to a non-HTTPS URL; request refused.")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            redirected.remove_header("X-api-key")
            redirected.remove_header("Authorization")
        return redirected


class SharadarClient:
    def __init__(self, api_key: str, settings: DownloadSettings, opener=None):
        api_key = api_key.strip()
        if not api_key:
            raise ProviderError("Missing SHARADAR_API_KEY. Set it in code/.env or your environment.")
        self._key = api_key
        self.settings = settings
        self._opener = opener or build_opener(SecureRedirects())

    @contextmanager
    def _response(self, table: str, params: dict):
        if table not in TABLES:
            raise ProviderError("Unknown Sharadar table; check your download configuration.")
        request = Request(f"{BASE_URL}/data/{table}?{urlencode(params)}")
        # Unredirected headers are not forwarded to pre-signed storage URLs.
        request.add_unredirected_header("x-api-key", self._key)
        request.add_header("User-Agent", "shiny-alpha/0.1.0")
        request.add_header("Accept-Encoding", "identity")
        try:
            with self._opener.open(request, timeout=self.settings.timeout_seconds) as response:
                yield response
        except HTTPError as error:
            status = error.code
            error.close()
            if status in {401, 403}:
                raise ProviderError(
                    f"HTTP {status}: check your direct Sharadar API key and Full History Bundle entitlement."
                ) from None
            if status in {408, 429} or status >= 500:
                raise RetryableError(f"Transient provider HTTP {status}.") from None
            raise ProviderError(f"Provider returned HTTP {status}.") from None
        except (URLError, TimeoutError, HTTPException, ConnectionError) as error:
            raise RetryableError(f"Network transfer failed ({type(error).__name__}).") from None

    def _retry(self, operation):
        for attempt in range(self.settings.attempts):
            try:
                return operation()
            except RetryableError:
                if attempt + 1 == self.settings.attempts:
                    raise
                time.sleep(min(self.settings.retry_delay_seconds * 2**attempt, 30))

    def status(self, table: str) -> dict:
        def fetch():
            with self._response(table, {"status": "True"}) as response:
                try:
                    payload = json.loads(response.read(1024 * 1024))
                except (ValueError, UnicodeError):
                    raise ProviderError("Unexpected bulk-status response; no data downloaded.") from None
            # Do not persist signed URLs or arbitrary remote response fields.
            if not isinstance(payload, dict):
                raise ProviderError("Unexpected bulk-status response shape.")
            return {key: payload[key] for key in ("table", "name", "size", "sizeLabel", "modified")
                    if key in payload and isinstance(payload[key], (str, int, float, type(None)))}
        return self._retry(fetch)

    def download_bulk(self, table: str, target: Path, progress=lambda written, total: None) -> dict:
        if self._key == "test-api-key":
            raise ProviderError("The public sample key cannot be used for a full-history download.")

        def transfer():
            written = 0
            with self._response(table, {"years": self.settings.history}) as response:
                raw_length = response.headers.get("Content-Length")
                try:
                    total = int(raw_length) if raw_length is not None else None
                except ValueError:
                    total = None
                with target.open("wb") as output:
                    while chunk := response.read(self.settings.chunk_bytes):
                        output.write(chunk)
                        written += len(chunk)
                        progress(written, total)
                if total is not None and written != total:
                    raise RetryableError("Transfer was truncated; retrying this table from the beginning.")
                if written == 0:
                    raise RetryableError("Provider returned an empty download.")
                return {"bytes": written, "http_last_modified": response.headers.get("Last-Modified")}
        return self._retry(transfer)

    def sample(self, table: str) -> bytes:
        if table not in {"stocks", "fundamentals"}:
            raise ProviderError("Samples are limited to stocks and fundamentals.")

        def fetch():
            with self._response(table, {"ticker": "AAPL", "format": "csv", "limit": 5}) as response:
                content = response.read(1024 * 1024)
                if not content.strip():
                    raise ProviderError("Provider returned an empty sample.")
                return content
        return self._retry(fetch)