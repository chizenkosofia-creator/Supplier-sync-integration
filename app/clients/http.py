"""One place for talking HTTP to Xero: rate limits, retries and error messages."""

import logging
import random
import time
from collections.abc import Callable
from typing import Any

import httpx
import simplejson

from app.core.errors import (
    InvalidGrantError,
    XeroError,
    XeroNotFoundError,
    XeroRateLimitedError,
    XeroRejectedError,
    XeroUnauthorizedError,
    XeroUnavailableError,
)

logger = logging.getLogger(__name__)

RETRYABLE_SERVER_ERRORS = {500, 502, 503, 504}


class XeroHTTP:
    def __init__(
        self,
        client: httpx.Client,
        *,
        max_retries: int,
        max_wait: float,
        retry_budget: float,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client
        self._max_retries = max_retries
        self._max_wait = max_wait
        self._retry_budget = retry_budget
        self._sleep = sleep

    def request(
        self, method: str, url: str, *, safe_to_repeat: bool, **kwargs: Any
    ) -> httpx.Response:
        """Return a successful response or raise a XeroError.

        429 is always retried: Xero did not process the request. 5xx and network errors are
        retried only when `safe_to_repeat`, because Xero may already have acted.
        The budget keeps retries of one write inside the life of its Idempotency-Key.
        """
        waited = 0.0
        for retry in range(self._max_retries + 1):
            response: httpx.Response | None = None
            try:
                response = self._client.request(method, url, **kwargs)
            except httpx.TransportError as exc:
                error: XeroError = XeroUnavailableError(
                    f"Could not reach Xero ({type(exc).__name__})."
                )
                retryable, wait = safe_to_repeat, self._backoff(retry)
            else:
                if response.is_success:
                    return response
                error = _to_error(response)
                if response.status_code == 429:
                    retryable, wait = True, _retry_after(response) or self._backoff(retry)
                else:
                    retryable = safe_to_repeat and response.status_code in RETRYABLE_SERVER_ERRORS
                    wait = _retry_after(response) or self._backoff(retry)

            # A very long Retry-After (the daily limit) is reported, not slept through.
            if (
                not retryable
                or retry == self._max_retries
                or wait > self._max_wait
                or waited + wait > self._retry_budget
            ):
                raise error
            status = response.status_code if response is not None else "network error"
            logger.warning("Xero %s on %s; retrying in %.1fs", status, method, wait)
            self._sleep(wait)
            waited += wait
        raise AssertionError("unreachable")

    @staticmethod
    def _backoff(retry: int) -> float:
        return min(2**retry, 30) + random.uniform(0, 0.5)


def parse_json(response: httpx.Response) -> Any:
    """Numbers with a decimal point become Decimal, never float."""
    try:
        return simplejson.loads(response.text, use_decimal=True)
    except simplejson.JSONDecodeError as exc:
        raise XeroUnavailableError("Xero returned a response that is not JSON.") from exc


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return max(float(response.headers["Retry-After"]), 0.0)
    except (KeyError, ValueError):
        return None


def _validation_messages(node: Any) -> list[str]:
    """Collect every ValidationErrors[].Message, however deeply Xero nests it."""
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "ValidationErrors":
                found += [item["Message"] for item in value if item.get("Message")]
            else:
                found += _validation_messages(value)
    elif isinstance(node, list):
        for item in node:
            found += _validation_messages(item)
    return list(dict.fromkeys(found))


def _to_error(response: httpx.Response) -> XeroError:
    status = response.status_code
    try:
        body = simplejson.loads(response.text)
    except simplejson.JSONDecodeError:
        body = {}
    if not isinstance(body, dict):
        body = {}

    if body.get("error") == "invalid_grant":
        return InvalidGrantError("Xero rejected the grant (invalid_grant).")

    messages = (
        _validation_messages(body)
        or [str(body[key]) for key in ("Message", "Detail", "Title", "error") if body.get(key)][:1]
    )
    if not messages:
        messages = [response.text.strip()[:500] or f"HTTP {status}"]

    if status == 429:
        limit = response.headers.get("X-Rate-Limit-Problem", "unknown")
        wait = response.headers.get("Retry-After", "a few")
        return XeroRateLimitedError(
            f"Xero rate limit ({limit}) reached; try again in {wait} seconds.",
        )
    error_type: type[XeroError]
    if status in (401, 403):
        error_type = XeroUnauthorizedError
    elif status == 404:
        error_type = XeroNotFoundError
    elif status >= 500:
        error_type = XeroUnavailableError
    else:
        error_type = XeroRejectedError
    return error_type(f"Xero answered {status}: {'; '.join(messages)}", details=messages)
