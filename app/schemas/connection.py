from datetime import datetime

from pydantic import BaseModel


class ConnectionStatus(BaseModel):
    connected: bool
    tenant_id: str | None = None
    tenant_name: str | None = None
    connected_at: datetime | None = None
    access_token_expires_at: datetime | None = None
    message: str | None = None
