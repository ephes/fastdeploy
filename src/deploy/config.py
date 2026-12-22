import ipaddress
import re
import typing
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .runner_limits import DEPLOYMENT_FINALIZATION_SECONDS

ROOT_DIR = Path(__file__).resolve(strict=True).parent.parent.parent
# HS256 needs a key of at least the hash length (RFC 7518, section 3.2).
SECRET_KEY_MIN_BYTES = 32

RestorePrefix = typing.Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*/$")]


class RestorePolicy(BaseModel):
    """Operator-controlled storage boundary for one service's restore runner."""

    bucket: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]*[a-z0-9]$")
    # One runner service can serve several Echoport targets, each under its own prefix.
    prefixes: list[RestorePrefix] = Field(min_length=1)


# Lower-case ASCII domain characters only: no wildcard, no Unicode (browsers send punycode).
_ORIGIN_DOMAIN = re.compile(r"[a-z0-9._-]+")
_NUMERIC_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]*")
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _browser_ipv6(address: ipaddress.IPv6Address) -> str:
    """Serialize like a browser: lower-case hex pieces, first longest zero run (2+) as "::"."""
    pieces = [int.from_bytes(address.packed[i : i + 2]) for i in range(0, 16, 2)]
    start, length = -1, 1
    for index in range(8):
        run = next((n for n in range(8 - index) if pieces[index + n] != 0), 8 - index)
        if run > length:
            start, length = index, run
    if start < 0:
        return ":".join(f"{piece:x}" for piece in pieces)
    head = ":".join(f"{piece:x}" for piece in pieces[:start])
    tail = ":".join(f"{piece:x}" for piece in pieces[start + length :])
    return f"{head}::{tail}"


def _is_canonical_host(host: str) -> bool:
    """Whether host is as a browser serializes it (WHATWG URL host serialization)."""
    if host.startswith("["):
        try:
            return host == f"[{_browser_ipv6(ipaddress.IPv6Address(host[1:-1]))}]"
        except ValueError:
            return False
    if not _ORIGIN_DOMAIN.fullmatch(host):
        return False
    # A host whose last label is numeric is an IPv4 address to a browser, serialized as dotted quad.
    if _NUMERIC_LABEL.fullmatch(host.removesuffix(".").rsplit(".", 1)[-1]):
        try:
            return str(ipaddress.IPv4Address(host)) == host
        except ValueError:
            return False
    return True


def _is_canonical_origin(origin: str) -> bool:
    """Whether origin is exactly how a browser serializes an http(s) origin."""
    try:
        parts = urlsplit(origin)
        scheme, hostname, port = parts.scheme, parts.hostname, parts.port
    except ValueError:
        return False
    if scheme not in _DEFAULT_PORTS or not hostname or port in (0, _DEFAULT_PORTS[scheme]):
        return False
    host = f"[{hostname}]" if ":" in hostname else hostname
    netloc = host if port is None else f"{host}:{port}"
    return origin == f"{scheme}://{netloc}" and _is_canonical_host(host)


class Settings(BaseSettings):
    # Keep rejected values (which may carry credentials or tokens) out of startup errors.
    model_config = SettingsConfigDict(env_file=(ROOT_DIR / ".env"), extra="ignore", hide_input_in_errors=True)

    app_name: str = "Small Deployment Frontend"
    admin_email: str = "admin@example.invalid"
    # Passwords are hashed with bcrypt; no other scheme is supported.
    password_hash_algorithm: typing.Literal["bcrypt"] = "bcrypt"
    # bcrypt cost factor for new hashes; existing hashes keep the cost they were made with.
    password_hash_rounds: int = Field(12, ge=4, le=31)
    token_sign_algorithm: typing.Literal["HS256", "HS384", "HS512"] = "HS256"
    access_token_expire_minutes: int = Field(30, ge=1, le=525600)
    deployment_access_token_expire_minutes: int = Field(480, ge=1, le=525600)
    deployment_max_runtime_seconds: float = Field(1800.0, gt=0, le=86400, allow_inf_nan=False)
    deployment_orphan_reconcile_delay_seconds: int = Field(300, ge=0, le=31536000)
    # Upper limit for the lifetime of a service token in days.
    service_token_max_expire_days: int = Field(90, ge=1, le=3650)
    # No implicit admins: configure existing user names explicitly.
    service_token_admin_users: list[str] = []
    # Keyed by the authenticated service name, never by request context.
    restore_policies: dict[str, RestorePolicy] = {}
    # Service tokens issued before revocation support have no "jti" claim and
    # cannot be revoked. They are rejected unless this is set to a point in time
    # (ISO 8601 with timezone) until which they are still accepted.
    legacy_service_tokens_accepted_until: datetime | None = None
    # Expired service token records and revoked ones are deleted once their
    # expiry / revocation is older than this many days (on token issue and
    # via "commands.py purgeservicetokens").
    service_token_retention_days: int = Field(30, ge=1, le=3650)
    # Process-wide fail-fast admission; independent of failed-password buckets.
    login_max_concurrent: int = Field(4, ge=1, le=64)
    # Failed logins on POST /token allowed per (user name, client address) and
    # per client address inside one window (seconds). Further attempts get
    # 429 until enough failures left the window. A limit <= 0 turns the
    # throttle off.
    login_failure_limit: int = 10
    login_address_failure_limit: int = 50
    login_failure_window_seconds: int = Field(15 * 60, ge=1)
    # A websocket connection that has not authenticated this many seconds after
    # it was accepted is closed.
    websocket_auth_timeout_seconds: float = Field(10.0, gt=0, le=86400, allow_inf_nan=False)
    # Process-wide websocket admission: connections beyond these counts are
    # rejected before the handshake is accepted (HTTP 403 from the server).
    websocket_max_connections: int = Field(256, ge=1, le=65536)
    websocket_max_unauthenticated_connections: int = Field(32, ge=1, le=65536)
    # Unauthenticated connections per client address, so one peer cannot hold
    # every unauthenticated slot.
    websocket_max_unauthenticated_per_address: int = Field(4, ge=1, le=65536)
    # Upper limit for the JSON encoded context of POST /deployments/ in bytes.
    deployment_context_max_bytes: int = Field(64 * 1024, ge=2)
    database_url: str = "postgresql+asyncpg:///deploy"
    db_engine: typing.Any = None
    # Signs every token: at least SECRET_KEY_MIN_BYTES bytes (UTF-8).
    secret_key: str = Field(...)
    path_for_deploy: str
    # Browser origins other than FastDeploy's own that may call the API with
    # credentials (CORS). Same-origin use needs no entry; development servers
    # such as Vite's http://localhost:5173 have to be configured explicitly.
    origins: list[str] = []
    service_playbook_roots: list[Path] = []
    project_root: Path = ROOT_DIR
    services_dir_name: str = Field("services", alias="services_root")
    default_expire_minutes: int = Field(15, ge=1, le=525600)
    api_url: str = Field("http://localhost:8000", alias="api_url")
    services_sync_path: str = Field("/services/sync/", alias="services_sync_path")
    repository: str = Field("sqlite", alias="repository")
    # Production sets SUDO_USER explicitly; the default is only a neutral placeholder.
    sudo_user: str = Field("deploy", alias="sudo_user")

    @field_validator("secret_key")
    @classmethod
    def long_secret_key(cls, value: str) -> str:
        # Never quote the value: the message ends up in startup logs.
        if len(value.encode("utf-8")) < SECRET_KEY_MIN_BYTES:
            raise ValueError(f"SECRET_KEY must be at least {SECRET_KEY_MIN_BYTES} bytes long")
        return value

    @field_validator("api_url")
    @classmethod
    def normalize_api_url(cls, value: str) -> str:
        if any(char.isspace() or ord(char) < 32 or char in "\\?#\x7f" for char in value):
            raise ValueError(
                "API base must not contain whitespace, control characters, backslashes, queries or fragments"
            )
        # urlsplit and its accessors quote the rejected text in their own errors
        # (netloc normalization, port syntax), so report fixed messages instead.
        try:
            base = urlsplit(value)
            scheme, hostname, username, port = base.scheme, base.hostname, base.username, base.port
        except ValueError:
            raise ValueError("API base must be an absolute HTTP(S) URL with a valid host and port") from None
        if scheme not in {"http", "https"} or not hostname or username is not None:
            raise ValueError("API base must be an absolute HTTP(S) URL with a host and without credentials")
        if port == 0:
            raise ValueError("API base port must be an integer between 1 and 65535")
        return value.rstrip("/")

    @field_validator("origins")
    @classmethod
    def exact_origins(cls, value: list[str]) -> list[str]:
        # Browsers send Origin in canonical form (lower case, ASCII host, no default
        # port, no path) and CORS compares it literally: anything else never matches,
        # and a wildcard would let other sites make credentialed requests.
        for origin in value:
            if not _is_canonical_origin(origin):
                raise ValueError("CORS origins must be canonical http(s)://host[:port] values without path")
        return value

    @property
    def deployment_max_age(self) -> timedelta:
        """Longest time a deploy task needs from its start to its last report."""
        return timedelta(seconds=self.deployment_max_runtime_seconds + DEPLOYMENT_FINALIZATION_SECONDS)

    @model_validator(mode="after")
    def deployment_token_covers_runner(self) -> "Settings":
        if timedelta(minutes=self.deployment_access_token_expire_minutes) < self.deployment_max_age:
            raise ValueError("deployment token lifetime must cover runtime and bounded finalization")
        return self

    @property
    def fastapi_app(self):
        """Avoid circular import."""
        from .entrypoints.fastapi_app import app as fastapi_app

        return fastapi_app

    @property
    def steps_url(self) -> str:
        steps_path = self.fastapi_app.url_path_for("process_step_result")
        return f"{self.api_url}{steps_path}"

    @property
    def deployment_finish_url(self) -> str:
        deployment_finish_path = self.fastapi_app.url_path_for("finish_deployment")
        return f"{self.api_url}{deployment_finish_path}"

    @property
    def sync_services_url(self) -> str:
        sync_services_path = self.fastapi_app.url_path_for("sync_services")
        return f"{self.api_url}{sync_services_path}"

    @property
    def services_root(self) -> Path:
        return self.project_root / self.services_dir_name


settings = Settings()  # type: ignore
