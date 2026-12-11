import logging

from app.core.logging import RedactingFormatter, redact


def test_secrets_are_redacted():
    text = (
        "GET /xero/callback?code=abc123&state=xyz789 Authorization: Bearer eyJ.a.b "
        '{"refresh_token": "r-456", "client_secret": "s3cr3t"}'
    )
    cleaned = redact(text)
    for secret in ("abc123", "xyz789", "eyJ.a.b", "r-456", "s3cr3t"):
        assert secret not in cleaned


def test_formatter_redacts_arguments():
    record = logging.LogRecord("x", 20, "", 0, "path %s", ("/cb?code=abc123",), None)
    assert "abc123" not in RedactingFormatter(logging.Formatter()).format(record)
