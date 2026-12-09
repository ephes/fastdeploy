"""Fixtures minted with python-jose 3.5.0, HS256 and test-secret-key before removal."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import jwt
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from deploy import auth
from deploy.config import Settings, settings
from deploy.entrypoints import dependencies

FIXTURES = json.loads((Path(__file__).parents[1] / "fixtures/python_jose_tokens.json").read_text())
# The fixtures predate the 32-byte minimum for SECRET_KEY; verify them with the key they were signed with.
FIXTURE_SECRET_KEY = "test-secret-key"


@pytest.fixture(autouse=True)
def fixture_secret_key(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", FIXTURE_SECRET_KEY)


@pytest.mark.parametrize("name", ["user", "service", "legacy", "deployment", "config", "no_exp"])
def test_old_library_tokens_verify(name):
    assert auth.token_to_payload(FIXTURES[name]["signed"]) == FIXTURES[name]["claims"]


@pytest.mark.parametrize("name", ["expired", "wrong_algorithm", "tampered", "none"])
def test_invalid_tokens_rejected(name):
    with pytest.raises(jwt.InvalidTokenError):
        auth.token_to_payload(invalid_token(name))


def invalid_token(name):
    if name == "tampered":
        signed = FIXTURES["user"]["signed"]
        header, payload, signature = signed.split(".")
        return ".".join([header, payload, ("A" if signature[0] != "A" else "B") + signature[1:]])
    if name == "none":
        return jwt.encode(FIXTURES["user"]["claims"], key="", algorithm="none")
    return FIXTURES[name]["signed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["expired", "wrong_algorithm", "tampered", "none"])
@pytest.mark.parametrize(
    "getter",
    [
        dependencies.get_current_active_user,
        dependencies.get_current_active_service,
        dependencies.get_current_active_deployment,
    ],
)
async def test_http_error_mapping(name, getter, in_memory_uow):
    with pytest.raises(HTTPException) as exc:
        await getter(token=invalid_token(name), bus=SimpleNamespace(uow=in_memory_uow))
    assert exc.value.status_code == 401
    assert exc.value.detail == "Could not validate credentials"
    assert exc.value.headers == {"WWW-Authenticate": "Bearer"}


def test_expiry_whole_second_boundary(monkeypatch):
    class Clock:
        @staticmethod
        def now(tz):
            return datetime.fromtimestamp(2000000000.75, timezone.utc)

    monkeypatch.setattr(auth, "datetime", Clock)
    assert auth.token_to_payload(jwt.encode({"exp": 2000000000}, settings.secret_key, algorithm="HS256"))
    with pytest.raises(jwt.ExpiredSignatureError):
        auth.token_to_payload(jwt.encode({"exp": 1999999999}, settings.secret_key, algorithm="HS256"))
    with pytest.raises(jwt.ImmatureSignatureError):
        auth.token_to_payload(jwt.encode({"nbf": 4102444800}, settings.secret_key, algorithm="HS256"))
    assert auth.token_to_payload(jwt.encode({"iat": 4102444800}, settings.secret_key, algorithm="HS256"))


@pytest.mark.parametrize(
    ("duration", "expected_offset"),
    [
        (None, 900),
        (timedelta(0), -1),
        (timedelta(seconds=60), 60),
        (timedelta(seconds=-60), -60),
        (timedelta(milliseconds=-500), -1),
        (timedelta(microseconds=-1), -1),
    ],
)
def test_access_token_issuance_expiry(
    monkeypatch: pytest.MonkeyPatch, duration: timedelta | None, expected_offset: int
) -> None:
    issued_second = 2000000000

    class Clock:
        @staticmethod
        def now(tz: timezone) -> datetime:
            return datetime.fromtimestamp(issued_second + 0.75, tz)

    monkeypatch.setattr(auth, "datetime", Clock)
    token = auth.create_access_token({"type": "user", "user": "synthetic"}, duration)
    claims = jwt.decode(
        token, settings.secret_key, algorithms=[settings.token_sign_algorithm], options={"verify_exp": False}
    )
    assert claims["exp"] == issued_second + expected_offset
    if expected_offset < 0:
        with pytest.raises(jwt.ExpiredSignatureError):
            auth.token_to_payload(token)
    else:
        assert auth.token_to_payload(token) == claims


@pytest.mark.parametrize("algorithm", ["none", "RS256", "bogus"])
def test_algorithm_configuration_rejects_unsupported_values(algorithm):
    with pytest.raises(ValidationError):
        Settings(
            secret_key="test-secret-key-with-at-least-32-bytes",
            path_for_deploy="/tmp/deploy",
            token_sign_algorithm=algorithm,
        )


@pytest.mark.asyncio
async def test_old_recorded_service_token_revocation(in_memory_uow, service, user):
    from deploy.domain.model import ServiceToken

    async with in_memory_uow:
        await in_memory_uow.services.add(service)
        await in_memory_uow.users.add(user)
        record = ServiceToken(
            jti="old-jti",
            service=service.name,
            user=user.name,
            origin="GitHub",
            issued_at=datetime.now(timezone.utc),
            expires_at=datetime.fromtimestamp(4102444800, timezone.utc),
        )
        await in_memory_uow.service_tokens.add(record)
        await in_memory_uow.commit()
    signed = FIXTURES["service"]["signed"]
    assert await auth.service_from_token(signed, in_memory_uow) == service
    record.revoked_at = datetime.now(timezone.utc)
    with pytest.raises(ValueError, match="revoked"):
        await auth.service_from_token(signed, in_memory_uow)


@pytest.mark.asyncio
async def test_old_legacy_service_token_grace(in_memory_uow, service, user, monkeypatch):
    async with in_memory_uow:
        await in_memory_uow.services.add(service)
        await in_memory_uow.users.add(user)
        await in_memory_uow.commit()
    monkeypatch.setattr(
        settings, "legacy_service_tokens_accepted_until", datetime.fromtimestamp(4102444800, timezone.utc)
    )
    assert await auth.service_from_token(FIXTURES["legacy"]["signed"], in_memory_uow) == service
    monkeypatch.setattr(settings, "legacy_service_tokens_accepted_until", datetime.fromtimestamp(1, timezone.utc))
    with pytest.raises(ValueError, match="legacy"):
        await auth.service_from_token(FIXTURES["legacy"]["signed"], in_memory_uow)


async def refusal(path, token, uow):
    """Return the refusal one interactive access path produces for a user token."""
    try:
        if path == "rest":
            await dependencies.get_current_active_user(token=token, bus=SimpleNamespace(uow=uow))
        else:
            await auth.user_from_token_with_expiry(token, uow)
    except HTTPException as exc:
        return exc.status_code
    except (auth.InvalidCredentials, jwt.InvalidTokenError) as exc:
        return type(exc).__name__
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["rest", "websocket"])
async def test_old_user_token_without_expiry_is_refused_interactively(in_memory_uow, user, path):
    async with in_memory_uow:
        await in_memory_uow.users.add(user)
        await in_memory_uow.commit()
    # The decoder still reads it (shared with service tokens), the user paths refuse it.
    assert auth.token_to_payload(FIXTURES["no_exp"]["signed"]) == FIXTURES["no_exp"]["claims"]
    expected = 401 if path == "rest" else "InvalidCredentials"
    assert await refusal(path, FIXTURES["no_exp"]["signed"], in_memory_uow) == expected
    assert await refusal(path, FIXTURES["user"]["signed"], in_memory_uow) is None
    with pytest.raises(auth.InvalidCredentials, match="expiry is required"):
        await auth.user_from_token(FIXTURES["no_exp"]["signed"], in_memory_uow)


@pytest.mark.asyncio
@pytest.mark.parametrize(("exp", "accepted"), [(2000000000, True), (1999999999, False), (10**20, False)])
async def test_rest_user_token_expiry_whole_second_boundary(in_memory_uow, user, monkeypatch, exp, accepted):
    """REST accepts a user token through the second of its exp (websocket: tests/e2e/websocket_api_test.py)."""

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(2000000000.75, tz)

    async with in_memory_uow:
        await in_memory_uow.users.add(user)
        await in_memory_uow.commit()
    monkeypatch.setattr(auth, "datetime", Clock)
    token = jwt.encode({"type": "user", "user": user.name, "exp": exp}, settings.secret_key, algorithm="HS256")
    assert await refusal("rest", token, in_memory_uow) == (None if accepted else 401)


@pytest.mark.asyncio
async def test_service_token_expiry_stays_bound_to_its_record(in_memory_uow, service, user):
    from deploy.domain.model import ServiceToken

    async with in_memory_uow:
        await in_memory_uow.services.add(service)
        await in_memory_uow.users.add(user)
        record = ServiceToken(
            jti="record-bound",
            service=service.name,
            user=user.name,
            origin="GitHub",
            issued_at=datetime.now(timezone.utc),
            expires_at=datetime.now(timezone.utc) + timedelta(days=1),
        )
        await in_memory_uow.service_tokens.add(record)
        await in_memory_uow.commit()
    claims = {"type": "service", "service": service.name, "user": user.name, "origin": "GitHub", "jti": "record-bound"}
    signed = jwt.encode(claims, settings.secret_key, algorithm="HS256")
    # Service tokens are not interactive: the recorded expiry bounds them, not a JWT claim.
    assert await auth.service_from_token(signed, in_memory_uow) == service
    record.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    with pytest.raises(ValueError, match="expired"):
        await auth.service_from_token(signed, in_memory_uow)
