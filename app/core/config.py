from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# offline_access gives a refresh token; reads are read-only, only invoices are written.
DEFAULT_SCOPES = (
    "offline_access accounting.contacts.read accounting.settings.read accounting.invoices"
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    xero_client_id: str
    xero_client_secret: SecretStr
    xero_redirect_uri: str
    database_url: str
    token_encryption_key: SecretStr | None = None
    xero_scopes: str = DEFAULT_SCOPES

    xero_max_retries: int = 4
    xero_max_retry_wait_seconds: float = 65.0
    xero_retry_budget_seconds: float = 240.0

    @field_validator("token_encryption_key", mode="before")
    @classmethod
    def blank_key_means_none(cls, value: object) -> object:
        return value or None
