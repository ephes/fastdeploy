"""
This module is just here to collect all the functions
that are used as dependencies for fastAPI routers.
"""

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jwt import InvalidTokenError
from sqlalchemy.exc import NoResultFound

from ..auth import (
    InvalidCredentials,
    deployment_from_token,
    service_from_token,
    user_from_token,
)
from ..config import settings
from ..domain.model import Deployment, Service, User
from .helper_models import Bus

OAUTH2_SCHEME = OAuth2PasswordBearer(tokenUrl="token")


def credentials_exception() -> HTTPException:
    """Each refusal owns its exception, headers and request traceback."""
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_active_user(
    token: str = Depends(OAUTH2_SCHEME),
    bus: Bus = Depends(),
) -> User:
    try:
        return await user_from_token(token, bus.uow)
    except (InvalidCredentials, InvalidTokenError, NoResultFound):
        raise credentials_exception() from None


async def get_current_active_service(
    token: str = Depends(OAUTH2_SCHEME),
    bus: Bus = Depends(),
) -> Service:
    try:
        return await service_from_token(token, bus.uow)
    except (InvalidCredentials, InvalidTokenError, NoResultFound):
        raise credentials_exception() from None


async def get_current_active_deployment(
    token: str = Depends(OAUTH2_SCHEME),
    bus: Bus = Depends(),
) -> Deployment:
    try:
        return await deployment_from_token(token, bus.uow)
    except (InvalidCredentials, InvalidTokenError, NoResultFound):
        raise credentials_exception() from None


def is_admin(user: User) -> bool:
    """Administrators are the users named in SERVICE_TOKEN_ADMIN_USERS."""
    return user.name is not None and user.name in settings.service_token_admin_users


def require_admin_user(user: User = Depends(get_current_active_user)) -> User:
    """Refuse authenticated users who are not administrators with 403."""
    if not is_admin(user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This action requires an administrator")
    return user
