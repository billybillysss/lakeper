"""HTTP adapter with bounded read retries and no automatic write replay."""

import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from uuid import uuid4

import requests

from ..config import RetryOptions
from ..exceptions import HTTPError, ProtocolError, TransportError

FABRIC_SCOPE = "https://api.fabric.microsoft.com/.default"
POWERBI_SCOPE = "https://analysis.windows.net/powerbi/api/.default"
GRAPH_SCOPE = "https://graph.microsoft.com/.default"


def retry_delay(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        result = float(value)
        return result if 0 <= result < float("inf") else None
    except (ValueError, TypeError):
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0.0, (date - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return None


class Transport:
    def __init__(
        self, credential, session, *, retry: RetryOptions, timeout: float, interval: float
    ):
        self.credential = credential
        self.session = session
        self.retry = retry
        self.timeout = timeout
        self.interval = interval
        self._last_request: float | None = None
        self._not_before = 0.0

    def request(
        self, method: str, url: str, scope: str, *,
        json: dict | None = None, headers: dict[str, str] | None = None,
    ):
        read = method == "GET"
        for attempt in range((self.retry.read_retries if read else 0) + 1):
            delay = self._not_before - time.monotonic()
            if delay > 0:
                if delay > self.retry.max_wait:
                    raise HTTPError(429, retry_after=delay)
                time.sleep(delay)
            if self._last_request is not None:
                wait = self.interval - (time.monotonic() - self._last_request)
                if wait > 0:
                    time.sleep(wait)
            try:
                token = self.credential.get_token(scope).token
            except Exception:
                raise TransportError("Credential token acquisition failed") from None
            request_headers = {
                **(headers or {}),
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "RequestId": str(uuid4()),
                "ActivityId": str(uuid4()),
            }
            if scope == POWERBI_SCOPE:
                request_headers["x-powerbi-hostenv"] = "Power BI Web App"
            try:
                self._last_request = time.monotonic()
                response = self.session.request(
                    method,
                    url,
                    headers=request_headers,
                    json=json,
                    timeout=self.timeout,
                    allow_redirects=False,
                )
            except requests.RequestException:
                if read and attempt < self.retry.read_retries:
                    time.sleep(min(self.retry.backoff * 2**attempt, self.retry.max_wait))
                    continue
                raise TransportError(
                    "Network request failed; no write was automatically replayed"
                ) from None
            if 200 <= response.status_code < 300:
                return response
            status = response.status_code
            wait = retry_delay(response.headers.get("Retry-After")) if status == 429 else None
            response.close()
            if status == 429:
                wait = wait if wait is not None else self.retry.backoff * 2**attempt
                self._not_before = max(self._not_before, time.monotonic() + wait)
            if read and attempt < self.retry.read_retries and (status == 429 or status >= 500):
                if status == 429 and wait > self.retry.max_wait:
                    raise HTTPError(status, retry_after=wait)
                if status != 429:
                    time.sleep(min(self.retry.backoff * 2**attempt, self.retry.max_wait))
                continue
            raise HTTPError(status, retry_after=wait)
        raise AssertionError("unreachable")

    def get_json(
        self, url: str, scope: str, *, headers: dict[str, str] | None = None,
    ) -> dict:
        response = self.request("GET", url, scope, headers=headers)
        try:
            data = response.json()
        except ValueError:
            raise ProtocolError("Expected an upstream JSON object") from None
        finally:
            response.close()
        if not isinstance(data, dict):
            raise ProtocolError("Expected an upstream JSON object")
        return data
