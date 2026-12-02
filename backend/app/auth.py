import secrets

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBasic, HTTPBasicCredentials, HTTPBearer

bearer = HTTPBearer(auto_error=False)
basic = HTTPBasic(auto_error=False)


def same_secret(given: str, expected: str) -> bool:
    return secrets.compare_digest(given.encode(), expected.encode())


def require_agent(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> None:
    token = request.app.state.settings.agent_token
    if credentials is None or not same_secret(credentials.credentials, token):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid agent token")


def require_admin(
    request: Request,
    credentials: HTTPBasicCredentials | None = Depends(basic),
) -> None:
    settings = request.app.state.settings
    valid = (
        credentials is not None
        and same_secret(credentials.username, settings.admin_user)
        and same_secret(credentials.password, settings.admin_password)
    )
    if not valid:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "invalid admin login",
            headers={"WWW-Authenticate": "Basic"},
        )
