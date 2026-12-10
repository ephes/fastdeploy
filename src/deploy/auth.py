"""
This module contains a collection of authentication related
functions.
"""

import asyncio
import re
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from sqlalchemy.exc import NoResultFound

from . import views
from .config import settings
from .domain.model import SERVICE_TOKEN_JTI_MAX_LENGTH, Deployment, Service, ServiceToken, User
from .service_layer.unit_of_work import AbstractUnitOfWork

# bcrypt only reads the first 72 bytes of a password. passlib, which made the
# existing hashes, cut longer passwords to 72 bytes as well and refused
# passwords with a NUL byte or longer than 4096 characters; keep all three.
BCRYPT_MAX_PASSWORD_BYTES = 72
MAX_PASSWORD_LENGTH = 4096
# Modular crypt form: identifier, two-digit cost 04-31, 22 salt and 31 checksum characters.
BCRYPT_HASH = re.compile(r"\$2[aby]\$(?:0[4-9]|[12][0-9]|3[01])\$[./A-Za-z0-9]{53}")
BCRYPT_ALPHABET = "./ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


def _canonical_padding(hashed: str) -> str:
    """
    Clear the unused low bits of the last salt character (4 bits) and the last
    checksum character (2 bits), as passlib did before checking. Some older
    bcrypt implementations set them; bcrypt refuses such a salt ("Invalid salt")
    and compares such a checksum as different, which would lock those users out.
    """
    salt_last, checksum_last = hashed[28], hashed[59]
    salt_last = BCRYPT_ALPHABET[BCRYPT_ALPHABET.index(salt_last) & ~0b1111]
    checksum_last = BCRYPT_ALPHABET[BCRYPT_ALPHABET.index(checksum_last) & ~0b11]
    return hashed[:28] + salt_last + hashed[29:59] + checksum_last


def _password_bytes(plain: str) -> bytes:
    if not isinstance(plain, str):
        raise TypeError("password must be a string")
    if "\x00" in plain or len(plain) > MAX_PASSWORD_LENGTH:
        raise ValueError("password refused")
    return plain.encode("utf-8")[:BCRYPT_MAX_PASSWORD_BYTES]


def get_password_hash(plain: str) -> str:
    """Hash a password with bcrypt ($2b$) at the configured cost."""
    salt = bcrypt.gensalt(rounds=settings.password_hash_rounds)
    return bcrypt.hashpw(_password_bytes(plain), salt).decode("ascii")


def verify_password(plain: str, hashed: str) -> bool:
    """
    Check a password against a bcrypt hash ($2a$, $2b$ or $2y$, as made by
    passlib or by get_password_hash; unused padding bits are ignored, as passlib
    did). Raise ValueError for a refused password or an unusable hash; both are
    handled like a wrong password by callers.
    """
    password = _password_bytes(plain)
    # Check the form first: bcrypt panics (not ValueError) on some malformed hashes.
    if not isinstance(hashed, str) or not BCRYPT_HASH.fullmatch(hashed):
        raise ValueError("unusable password hash")
    return bcrypt.checkpw(password, _canonical_padding(hashed).encode("ascii"))


def password_hash_usable(hashed: object) -> bool:
    """
    Whether verify_password can check passwords against this stored hash at all;
    a user whose hash is not usable cannot log in. Only the form is checked (no
    bcrypt run): verify_password ignores the padding bits, so bcrypt accepts every
    hash of this form.
    """
    return isinstance(hashed, str) and BCRYPT_HASH.fullmatch(hashed) is not None


_DUMMY_HASH: bytes | None = None


def dummy_verify() -> None:
    """Spend about as long as a real password check, without a real hash."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = bcrypt.hashpw(b"dummy password", bcrypt.gensalt(rounds=settings.password_hash_rounds))
    bcrypt.checkpw(b"not the dummy password", _DUMMY_HASH)


class InvalidCredentials(ValueError):
    """Expected rejection of a password or token."""


async def _password_work(function, *args):
    # Cancelling to_thread does not stop its thread. Keep the request and its
    # admission slot alive until that work exits, including repeated cancellation.
    work = asyncio.create_task(asyncio.to_thread(function, *args))
    cancelled = False
    while not work.done():
        try:
            await asyncio.shield(work)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            if not cancelled:
                raise
            break
    if cancelled:
        # Retrieve any exception without replacing the cancellation.
        if not work.cancelled():
            work.exception()
        raise asyncio.CancelledError
    return work.result()


async def authenticate_user(username: str, password: str, uow: AbstractUnitOfWork) -> User:
    """
    Authenticate a user against the database. Raise an exception if the
    user is not found or the password is incorrect. Both cases cost one
    password hash check, which runs in a worker thread.
    """
    try:
        user = await views.get_user_by_name(username, uow)
    except NoResultFound:
        # Spend the same time as a real password check, so the response time
        # does not tell whether the user exists. (Only the first dummy check
        # of a process takes longer: it creates the hash to check against.)
        await _password_work(dummy_verify)
        raise

    # The hash is deliberately slow: check it in a worker thread, otherwise
    # every login attempt blocks the event loop (and with it step reports of
    # running deployments) for the duration of the check.
    credential = (user.id, user.password)
    try:
        verified = await _password_work(verify_password, password, credential[1])
    except ValueError:
        # The hash library refuses some input right away, without doing the
        # work (bcrypt: a password with a NUL byte or longer than 4096
        # characters; an unusable stored hash). Spend the check anyway, so
        # such input cannot tell existing users from unknown ones either.
        await _password_work(dummy_verify)
        raise InvalidCredentials("invalid password") from None
    if not verified:
        raise InvalidCredentials("invalid password")
    current = await views.get_user_by_name(username, uow)
    if (current.id, current.password) != credential:
        raise InvalidCredentials("credentials changed")
    return current


def create_access_token(payload: dict, expires_delta: timedelta | None = None):
    """
    Create an access token from a payload.

    The default lifetime is 15 minutes. An explicit zero or negative lifetime
    creates an already expired token.
    """
    to_encode = payload.copy()
    if expires_delta is None:
        expires_delta = timedelta(minutes=15)
    now = datetime.now(timezone.utc)
    expire = now + expires_delta
    if expires_delta <= timedelta(0):
        # exp is truncated to whole seconds and the verifier accepts exp equal
        # to the current second, so end at least one second before it.
        expire = min(expire, now.replace(microsecond=0) - timedelta(seconds=1))
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, settings.secret_key, algorithm=settings.token_sign_algorithm)
    return encoded_jwt


def _numeric_date(value) -> int:
    # Retain integral strings/floats used by legacy callers, without truncating
    # fractions or treating booleans as timestamps. int normalizes nonfinite
    # numbers to ValueError/OverflowError for the credential boundary below.
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("unsupported numeric date")
    result = int(value)
    if isinstance(value, float) and value != result:
        raise ValueError("fractional numeric date")
    return result


def token_to_payload(token: str) -> dict:
    """
    Parse a JWT token and return a dict of its payload.

    PyJWT verifies signatures and claims. Preserve python-jose's whole-second
    expiry boundary and iat type check below, allowing future iat values.
    Raise ExpiredSignatureError for expired tokens. exp is optional here because
    service tokens are bounded by their records; user tokens require it in
    user_from_token_with_expiry.
    """
    payload, _ = _decode_token(token)
    return payload


def _decode_token(token: str) -> tuple[dict, int | None]:
    """Return the verified claims and their normalized expiry."""
    payload = jwt.decode(
        token,
        settings.secret_key,
        algorithms=[settings.token_sign_algorithm],
        # python-jose permits future iat and checks exp against whole seconds.
        options={"verify_iat": False, "verify_exp": False},
    )

    if "iat" in payload:
        try:
            _numeric_date(payload["iat"])
        except (ValueError, TypeError, OverflowError) as exc:
            raise jwt.InvalidIssuedAtError("Issued At claim (iat) must be an integer.") from exc
    expires_at = None
    if "exp" in payload:
        try:
            expires_at = _numeric_date(payload["exp"])
        except (ValueError, TypeError, OverflowError) as exc:
            raise jwt.DecodeError("Expiration Time claim (exp) must be an integer.") from exc
        if expires_at < int(datetime.now(timezone.utc).timestamp()):
            raise jwt.ExpiredSignatureError("Signature has expired.")
    return payload, expires_at


def _identity_string(value: object, *, maximum: int = 255, allow_empty: bool = False) -> str:
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or "\x00" in value
        or (not value.strip() and not (allow_empty and value == ""))
    ):
        raise InvalidCredentials("invalid identity claim")
    return value


async def user_from_token(token: str, uow: AbstractUnitOfWork) -> User:
    """
    Turn a JWT token into a User model.

    Interactive (user) tokens must carry an expiry on every path, REST and
    websocket alike; only the service token paths keep their own rules.
    """
    user, _ = await user_from_token_with_expiry(token, uow)
    return user


async def user_from_token_with_expiry(token: str, uow: AbstractUnitOfWork) -> tuple[User, int]:
    """Authenticate a user and require a numeric expiry for every interactive session."""
    payload, expires_at = _decode_token(token)
    if expires_at is None:
        raise InvalidCredentials("access token expiry is required")
    try:
        datetime.fromtimestamp(expires_at, timezone.utc)
    except (OverflowError, OSError, ValueError):
        # An expiry no session can be scheduled for is no time limit either.
        raise InvalidCredentials("access token expiry is out of range") from None
    user = await _user_from_payload(payload, uow)
    # The user lookup can outlast the token. Recheck time without decoding again.
    if expires_at < int(datetime.now(timezone.utc).timestamp()):
        raise jwt.ExpiredSignatureError("Signature has expired.")
    return user, expires_at


async def _user_from_payload(payload: dict, uow: AbstractUnitOfWork) -> User:
    if payload.get("type") != "user":
        raise InvalidCredentials("not an access token")

    username = payload.get("user")
    username = _identity_string(username)

    return await views.get_user_by_name(username, uow)


async def issue_service_token(
    *,
    service: str,
    origin: str,
    user: str,
    expires_delta: timedelta,
    uow: AbstractUnitOfWork,
    expected_service_id: int | None = None,
) -> tuple[str, ServiceToken]:
    """
    Record a new service token and return the signed JWT for it. The JWT
    carries the record's ``jti``, so the token can be revoked later.
    """
    async with uow:
        if expected_service_id is not None:
            # Same row lock as deletion: issuance either commits before deletion
            # and is revoked by it, or refuses a vanished/replaced service.
            await uow.services.lock_for_deployment(expected_service_id)
            try:
                current = await uow.services.get_by_name(service)
            except NoResultFound:
                raise ServiceTokenIssueRefused("service changed during issuance") from None
            if current.id != expected_service_id:
                raise ServiceTokenIssueRefused("service changed during issuance")
        issued_at = datetime.now(timezone.utc)
        record = ServiceToken(
            jti=uuid.uuid4().hex,
            service=service,
            origin=origin,
            user=user,
            issued_at=issued_at,
            expires_at=issued_at + expires_delta,
        )
        payload = {
            "type": "service",
            "service": service,
            "origin": origin,
            "user": user,
            "jti": record.jti,
        }
        token = jwt.encode(
            {**payload, "exp": record.expires_at}, settings.secret_key, algorithm=settings.token_sign_algorithm
        )
        await uow.service_tokens.add(record)
        # opportunistic cleanup: every issued token adds a row (the frontend
        # issues a 1-day token per deployment), so drop long dead records here
        await uow.service_tokens.delete_stale(issued_at - timedelta(days=settings.service_token_retention_days))
        await uow.commit()
    return token, record


class ServiceTokenIssueRefused(ValueError):
    """Raised when a service token cannot be issued for the given arguments."""


async def issue_service_token_for_existing(
    *, service: str, origin: str, user: str, days: int, uow: AbstractUnitOfWork
) -> tuple[str, ServiceToken]:
    """
    Issue a recorded (revocable) service token after checking that the
    lifetime is within ``service_token_max_expire_days`` and that the user
    and the service exist. Used by the HTTP API and ``commands.py issueservicetoken``.
    """
    max_days = settings.service_token_max_expire_days
    if not 1 <= days <= max_days:
        raise ServiceTokenIssueRefused(f"days must be between 1 and {max_days} (SERVICE_TOKEN_MAX_EXPIRE_DAYS)")
    if isinstance(origin, str) and not origin.strip():
        raise ServiceTokenIssueRefused("origin must not be empty")
    if not isinstance(origin, str) or len(origin) > 255 or "\x00" in origin:
        raise ServiceTokenIssueRefused("origin must be a nonblank string of at most 255 characters without NUL")
    async with uow:
        # both tables are small; listing avoids repository specific "not found" exceptions
        if not any(u.name == user for u in await uow.users.list()):
            raise ServiceTokenIssueRefused(f"unknown user {user!r}")
        target = next((s for s in await uow.services.list() if s.name == service), None)
        if target is None or target.id is None:
            raise ServiceTokenIssueRefused(f"unknown service {service!r}")
    return await issue_service_token(
        service=service,
        origin=origin,
        user=user,
        expires_delta=timedelta(days=days),
        uow=uow,
        expected_service_id=target.id,
    )


def legacy_service_tokens_accepted(now: datetime) -> bool:
    """Service tokens without a jti are only accepted until the configured point in time."""
    until = settings.legacy_service_tokens_accepted_until
    if until is None:
        return False
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    return now < until


async def service_from_token(token: str, uow: AbstractUnitOfWork) -> Service:
    """
    Turn a JWT token into a Service model.

    The token has to be a recorded, unrevoked service token (or a legacy
    token without ``jti`` while those are still accepted) and the user who
    obtained it has to exist.
    """
    payload = token_to_payload(token)
    if payload.get("type") != "service":
        raise InvalidCredentials("not a service token")

    async with uow:
        return await service_from_payload(payload, uow)


async def service_from_payload(payload: dict, uow: AbstractUnitOfWork, *, for_update: bool = False) -> Service:
    """Validate current authority in the caller's transaction; never open a nested UOW."""
    servicename = _identity_string(payload.get("service"))
    username = _identity_string(payload.get("user"))
    origin = _identity_string(payload.get("origin", ""), allow_empty=True)
    jti = payload.get("jti")
    if "jti" in payload:
        jti = _identity_string(jti, maximum=SERVICE_TOKEN_JTI_MAX_LENGTH)
    elif not legacy_service_tokens_accepted(datetime.now(timezone.utc)):
        raise InvalidCredentials("legacy service token without jti is no longer accepted")

    record = await uow.service_tokens.get_by_jti(jti, for_update=for_update) if jti is not None else None
    # A shared user row lock prevents deletion until admission commits. Read
    # the clock after all credential locks, which may have waited for a writer.
    await uow.users.get(username, for_update=for_update)
    now = datetime.now(timezone.utc)
    if jti is not None:
        if record is None:
            raise InvalidCredentials("unknown service token")
        if record.revoked:
            raise InvalidCredentials("service token has been revoked")
        if record.expires_at <= now:
            raise InvalidCredentials("service token has expired")
        if record.service != servicename or record.user != username:
            raise InvalidCredentials("service token does not match its record")
    elif not legacy_service_tokens_accepted(now):
        raise InvalidCredentials("legacy service token without jti is no longer accepted")
    service = await uow.services.get_by_name(servicename)
    service.origin = origin
    service.user = username
    return service


def deployment_id_from_token(token: str) -> int:
    """Validate the deployment credential without opening a unit of work."""
    payload = token_to_payload(token)
    if payload.get("type") != "deployment":
        raise InvalidCredentials("not a deployment token")

    deployment_id = payload.get("deployment")
    if type(deployment_id) is not int or not 1 <= deployment_id <= 2**31 - 1:
        raise InvalidCredentials("invalid deployment id")

    return deployment_id


async def deployment_from_token(token: str, uow: AbstractUnitOfWork) -> Deployment:
    """Turn a JWT token into a Deployment model."""
    deployment_id = deployment_id_from_token(token)
    async with uow as uow:
        deployment = await uow.deployments.get(deployment_id)
    return deployment
