"""Domain errors. `main.py` turns any AppError into a JSON response."""


class AppError(Exception):
    status_code = 500
    code = "error"

    def __init__(self, message: str, *, details: list[str] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or []

    @property
    def messages(self) -> list[str]:
        """What to show the user and keep in history: Xero's own words when we have them."""
        return self.details or [self.message]


class NotConnectedError(AppError):
    status_code = 409
    code = "not_connected"

    def __init__(self, reason: str = "The app is not connected to Xero.") -> None:
        super().__init__(f"{reason} Open /xero/connect to connect.")


class OAuthError(AppError):
    status_code = 400
    code = "oauth_failed"


class XeroError(AppError):
    status_code = 502
    code = "xero_error"


class XeroRejectedError(XeroError):
    """Xero refused the request (400 and other 4xx). Retrying will not help."""

    status_code = 422
    code = "xero_rejected"


class XeroUnauthorizedError(XeroError):
    code = "xero_unauthorized"


class XeroNotFoundError(XeroError):
    code = "xero_not_found"


class XeroUnavailableError(XeroError):
    """5xx or network failure: a write may or may not have been applied."""

    code = "xero_unavailable"


class XeroRateLimitedError(XeroError):
    status_code = 503
    code = "xero_rate_limited"


class InvalidGrantError(XeroError):
    """Xero no longer accepts the refresh token or authorization code."""

    code = "invalid_grant"
