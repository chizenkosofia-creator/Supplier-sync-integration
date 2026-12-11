from cryptography.fernet import Fernet
from pydantic import SecretStr


class TokenCipher:
    """Encrypts tokens at rest when TOKEN_ENCRYPTION_KEY is set; otherwise stores them as is."""

    def __init__(self, key: SecretStr | None) -> None:
        self._fernet = Fernet(key.get_secret_value()) if key else None

    def encrypt(self, value: str) -> str:
        return self._fernet.encrypt(value.encode()).decode() if self._fernet else value

    def decrypt(self, value: str) -> str:
        """Raises cryptography.fernet.InvalidToken if the key has changed."""
        return self._fernet.decrypt(value.encode()).decode() if self._fernet else value
