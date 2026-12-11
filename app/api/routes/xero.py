from urllib.parse import urlparse

from fastapi import APIRouter, Cookie, Depends
from fastapi.responses import RedirectResponse

from app.api.deps import get_settings, get_token_service
from app.core.config import Settings
from app.core.errors import NotConnectedError, OAuthError, XeroError
from app.schemas.connection import ConnectionStatus
from app.services.token_service import TokenService

router = APIRouter(prefix="/xero", tags=["xero connection"])

STATE_COOKIE = "xero_oauth_state"


@router.get("/connect", summary="Start OAuth: open this in a browser")
def connect(
    tokens: TokenService = Depends(get_token_service),
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    url, state = tokens.start_authorization()
    response = RedirectResponse(url, status_code=302)
    # Ties the state to this browser, so nobody can finish their own flow in ours.
    response.set_cookie(
        STATE_COOKIE,
        state,
        max_age=600,
        httponly=True,
        samesite="lax",
        secure=urlparse(settings.xero_redirect_uri).scheme == "https",
    )
    return response


@router.get("/callback", response_model=ConnectionStatus)
def callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    xero_oauth_state: str | None = Cookie(default=None),
    tokens: TokenService = Depends(get_token_service),
) -> ConnectionStatus:
    if not state or state != xero_oauth_state:
        raise OAuthError("OAuth state does not match. Start again at /xero/connect.")
    tokens.complete_authorization(code, state, error)
    return _status(tokens)


@router.get("/status", response_model=ConnectionStatus)
def status(tokens: TokenService = Depends(get_token_service)) -> ConnectionStatus:
    return _status(tokens)


@router.post("/disconnect", response_model=ConnectionStatus)
def disconnect(tokens: TokenService = Depends(get_token_service)) -> ConnectionStatus:
    tokens.disconnect()
    return _status(tokens)


def _status(tokens: TokenService) -> ConnectionStatus:
    warning: str | None = None
    try:
        tokens.credentials()  # refreshes if due, so a revoked connection shows up here
    except NotConnectedError:
        pass
    except XeroError as exc:
        warning = f"Could not refresh the token right now: {exc.message}"
    connection = tokens.current()
    if connection is None or connection.refresh_token is None:
        reason = connection.disconnect_reason if connection else None
        return ConnectionStatus(
            connected=False,
            message=f"{reason or 'Not connected.'} Open /xero/connect to connect.",
        )
    return ConnectionStatus(
        connected=True,
        tenant_id=connection.tenant_id,
        tenant_name=connection.tenant_name,
        connected_at=connection.connected_at,
        access_token_expires_at=connection.expires_at,
        message=warning,
    )
