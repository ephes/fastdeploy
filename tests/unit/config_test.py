import json

import pytest
from pydantic import ValidationError

from deploy.config import Settings


@pytest.mark.parametrize(
    "api_url, base",
    [
        ("http://localhost:8000", "http://localhost:8000"),
        ("http://localhost:8000/", "http://localhost:8000"),
        ("https://deploy.example.test/team/deploy", "https://deploy.example.test/team/deploy"),
        ("https://deploy.example.test/team/deploy///", "https://deploy.example.test/team/deploy"),
    ],
)
def test_callbacks_use_normalized_api_base(monkeypatch, api_url, base):
    monkeypatch.setenv("API_URL", api_url)
    settings = Settings(secret_key="test-secret-with-at-least-32-bytes", path_for_deploy="/tmp/deploy")

    assert settings.steps_url == f"{base}/steps/"
    assert settings.deployment_finish_url == f"{base}/deployments/finish/"
    assert settings.sync_services_url == f"{base}/services/sync"


@pytest.mark.parametrize(
    "api_url",
    [
        "/deploy",
        "https:///deploy",
        "ftp://deploy.example.test",
        "https://user@deploy.example.test",
        "https://deploy.example.test/prefix?key=value",
        "https://deploy.example.test/prefix#tag",
        "https://deploy.example.test:65536",
        "https://deploy .example.test",
    ],
)
def test_invalid_api_base_is_rejected_at_admission(monkeypatch, api_url):
    monkeypatch.setenv("API_URL", api_url)
    with pytest.raises(ValidationError, match="api_url"):
        Settings(secret_key="test-secret-with-at-least-32-bytes", path_for_deploy="/tmp/deploy")


@pytest.mark.parametrize(
    "api_url",
    [
        "https://user:hunter2@deploy.example.test",
        "https://deploy.example.test/?token=hunter2",
        # A "/" in the password ends the netloc early, so "hunter2" is parsed as the port.
        "https://admin:hunter2/x@deploy.example.test",
        "https://deploy.example.test:hunter2",
        "https://deploy.example.test:99999",
        # Fullwidth delimiters pass the ASCII pre-check and fail urlsplit's NFKC netloc check.
        "https://admin:hunter2\uff03@deploy.example.test",
        "https://admin:hunter2\uff1f@deploy.example.test",
    ],
)
def test_rejected_api_base_is_not_echoed(monkeypatch, api_url):
    monkeypatch.setenv("API_URL", api_url)
    with pytest.raises(ValidationError) as error:
        Settings(secret_key="test-secret-with-at-least-32-bytes", path_for_deploy="/tmp/deploy")
    assert "hunter2" not in str(error.value)


def test_cors_origins_default_to_none():
    assert Settings.model_fields["origins"].default == []


def test_explicit_cors_origins_are_accepted(monkeypatch):
    origins = [
        "http://localhost:5173",
        "https://deploy.example.test",
        "https://deploy.example.test.",
        "https://my_host.example.test",
        "https://deploy..example.test",
        "https://edge-.example.test",
        "http://127.0.0.1:8080",
        "http://[::1]:5173",
        "http://[::ffff:102:304]",
        "http://[1:0:0:1::1]",
    ]
    monkeypatch.setenv("ORIGINS", json.dumps(origins))
    settings = Settings(secret_key="test-secret-with-at-least-32-bytes", path_for_deploy="/tmp/deploy")
    assert settings.origins == origins


@pytest.mark.parametrize(
    "origin",
    [
        "*",
        "null",
        "localhost:5173",
        "ftp://deploy.example.test",
        "http://localhost:5173/",
        "https://deploy.example.test/app",
        "https://deploy.example.test?x=1",
        "https://user:hunter2@deploy.example.test",
        "https://Deploy.example.test",
        "HTTPS://deploy.example.test",
        " https://deploy.example.test",
        "https://deploy.example.test:hunter2",
        "https://deploy.example.test:0",
        "https://deploy.example.test:443",
        "http://localhost:80",
        "http://localhost:05173",
        "https://*.example.test",
        "https://bücher.example.test",
        "http://127.1:8080",
        "http://0x7f.0.0.1",
        "http://example.123",
        "http://[0:0:0:0:0:0:0:1]:5173",
        "http://[::FFFF:1.2.3.4]",
        "http://[::ffff:1.2.3.4]",
        "http://[1:0:0:0:1::1]",
        "http://[0:0:0:0:0:0:0:1]",
    ],
)
def test_inexact_cors_origins_are_rejected_without_echo(monkeypatch, origin):
    monkeypatch.setenv("ORIGINS", json.dumps([origin]))
    with pytest.raises(ValidationError, match="origins") as error:
        Settings(secret_key="test-secret-with-at-least-32-bytes", path_for_deploy="/tmp/deploy")
    assert "hunter2" not in str(error.value)


@pytest.mark.parametrize("key", ["k" * 31, "ä" * 15 + "k"])
def test_secret_key_shorter_than_32_bytes_stops_startup(key):
    with pytest.raises(ValidationError) as refused:
        Settings(_env_file=None, secret_key=key, path_for_deploy="/tmp/deploy")
    assert "at least 32 bytes" in str(refused.value)
    assert key not in str(refused.value)


@pytest.mark.parametrize("key", ["k" * 32, "ä" * 16])
def test_secret_key_of_32_bytes_starts(key):
    assert Settings(_env_file=None, secret_key=key, path_for_deploy="/tmp/deploy").secret_key == key


def test_secret_key_length_is_checked_when_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "synthetic-short-key")
    with pytest.raises(ValidationError) as refused:
        Settings(_env_file=None, path_for_deploy="/tmp/deploy")
    assert "synthetic-short-key" not in str(refused.value)


def test_defaults_name_no_person(monkeypatch):
    for name in ("SUDO_USER", "ADMIN_EMAIL", "PASSWORD_HASH_ROUNDS"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(_env_file=None, secret_key="k" * 32, path_for_deploy="/tmp/deploy")
    assert settings.sudo_user == "deploy"
    assert settings.admin_email == "admin@example.invalid"
    assert settings.password_hash_rounds == 12


@pytest.mark.parametrize("algorithm", ["ldap_md5", "argon2"])
def test_only_bcrypt_is_accepted_as_password_hash_algorithm(algorithm):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, secret_key="k" * 32, path_for_deploy="/tmp/deploy", password_hash_algorithm=algorithm)
