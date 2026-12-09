from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch

import pytest
import pytest_asyncio
from sqlalchemy.orm.exc import NoResultFound

from deploy import auth
from deploy.auth import (
    ServiceTokenIssueRefused,
    authenticate_user,
    create_access_token,
    deployment_from_token,
    issue_service_token,
    issue_service_token_for_existing,
    service_from_token,
    token_to_payload,
    user_from_token,
    verify_password,
)
from deploy.config import settings
from deploy.domain import commands, model

pytestmark = pytest.mark.asyncio


async def test_verify_password(user, password):
    assert verify_password(password, user.password)
    assert not verify_password("", user.password)


async def test_authenticate_user_not_in_db(uow):
    with pytest.raises((NoResultFound, StopIteration)):
        await authenticate_user("foobar", "bar", uow)


async def test_authenticate_user_wrong_password(user_in_db, uow):
    user = user_in_db
    with pytest.raises(ValueError):
        await authenticate_user(user.name, f"{user.password}foo", uow)


async def test_authenticate_happy(user_in_db, password, uow):
    user = user_in_db
    user_from_db = await authenticate_user(user.name, password, uow)
    assert user_in_db == user_from_db


async def test_create_access_token_without_expire():
    access_token = create_access_token(payload={"type": "user", "user": "user"})
    payload = token_to_payload(access_token)
    expires_at = datetime.fromtimestamp(payload["exp"], tz=timezone.utc)
    expected_expire = datetime.now(timezone.utc) + timedelta(minutes=settings.default_expire_minutes)
    diff_seconds = (expected_expire - expires_at).total_seconds()
    assert diff_seconds < 1


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "asdf", "user": "user", "exp": 123},
        {"type": "user", "exp": 123},
    ],
)
async def test_user_from_token_value_error(payload, uow):
    token = create_access_token(payload=payload)
    with pytest.raises(ValueError):
        await user_from_token(token, uow)


async def test_user_from_token_not_in_db(uow):
    payload = {"type": "user", "user": "user", "exp": 123}
    token = create_access_token(payload=payload)
    with pytest.raises((NoResultFound, StopIteration, RuntimeError)):
        await user_from_token(token, uow)


async def test_user_from_token_happy(user_in_db, uow):
    token = create_access_token(payload={"type": "user", "user": user_in_db.name, "exp": 123})
    verified_user = await user_from_token(token, uow)
    assert verified_user == user_in_db


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "asdf", "service": "fastdeploy", "exp": 123},
        {"type": "service", "exp": 123},
    ],
)
async def test_service_from_token_value_error(payload, uow):
    token = create_access_token(payload=payload)
    with pytest.raises(ValueError):
        await service_from_token(token, uow)


async def issue(uow, service="fastdeploy", user="user", minutes=5):
    return await issue_service_token(
        service=service, origin="GitHub", user=user, expires_delta=timedelta(minutes=minutes), uow=uow
    )


async def test_service_from_token_not_in_db(user_in_db, uow):
    token, _ = await issue(uow, service="fastdeploy", user=user_in_db.name)
    with pytest.raises((NoResultFound, StopIteration, RuntimeError)):
        await service_from_token(token, uow)


async def test_service_from_token_happy(service_in_db, user_in_db, uow):
    token, record = await issue(uow, service=service_in_db.name, user=user_in_db.name)
    assert token_to_payload(token)["jti"] == record.jti
    verified_service = await service_from_token(token, uow)
    assert verified_service == service_in_db
    assert verified_service.origin == "GitHub"
    assert verified_service.user == user_in_db.name


async def test_service_token_lifetime_starts_after_locked_revalidation(in_memory_uow, monkeypatch):
    started = datetime(2026, 1, 1, tzinfo=timezone.utc)
    now = started
    lifetime = timedelta(minutes=5)
    service = model.Service(name="sample")
    await in_memory_uow.services.add(service)
    get_by_name = in_memory_uow.services.get_by_name

    class Clock:
        @staticmethod
        def now(tz):
            return now.astimezone(tz)

    async def delayed_lock(service_id):
        nonlocal now
        assert service_id == service.id
        now += timedelta(minutes=10)

    async def revalidate(name):
        nonlocal now
        now += timedelta(seconds=1)
        return await get_by_name(name)

    cleanup = AsyncMock(wraps=in_memory_uow.service_tokens.delete_stale)
    monkeypatch.setattr(auth, "datetime", Clock)
    monkeypatch.setattr(in_memory_uow.services, "lock_for_deployment", delayed_lock)
    monkeypatch.setattr(in_memory_uow.services, "get_by_name", revalidate)
    monkeypatch.setattr(in_memory_uow.service_tokens, "delete_stale", cleanup)
    token, record = await issue_service_token(
        service=service.name,
        origin="fixture",
        user="sample",
        expires_delta=lifetime,
        uow=in_memory_uow,
        expected_service_id=service.id,
    )

    assert record.issued_at == started + timedelta(minutes=10, seconds=1)
    assert record.expires_at == record.issued_at + lifetime
    assert token_to_payload(token)["exp"] == int(record.expires_at.timestamp())
    cleanup.assert_awaited_once_with(record.issued_at - timedelta(days=settings.service_token_retention_days))


async def test_issue_service_token_records_token(user_in_db, uow):
    token, record = await issue(uow, service="fastdeploy", user=user_in_db.name, minutes=60)
    async with uow:
        stored = await uow.service_tokens.get_by_jti(record.jti)
    assert stored is not None
    assert (stored.service, stored.user, stored.origin, stored.revoked_at) == (
        "fastdeploy",
        user_in_db.name,
        "GitHub",
        None,
    )
    expires_at = datetime.fromtimestamp(token_to_payload(token)["exp"], tz=timezone.utc)
    assert abs((stored.expires_at - expires_at).total_seconds()) < 1


async def test_service_from_token_unknown_jti(service_in_db, user_in_db, uow):
    payload = {"type": "service", "service": service_in_db.name, "user": user_in_db.name, "jti": "unknown"}
    token = create_access_token(payload=payload, expires_delta=timedelta(minutes=5))
    with pytest.raises(ValueError, match="unknown service token"):
        await service_from_token(token, uow)


async def test_service_from_token_revoked(bus, service_in_db, user_in_db, uow):
    token, record = await issue(uow, service=service_in_db.name, user=user_in_db.name)
    await bus.handle(commands.RevokeServiceToken(jti=record.jti))
    with pytest.raises(ValueError, match="revoked"):
        await service_from_token(token, uow)


async def test_revoke_unknown_service_token(bus):
    with pytest.raises(model.ServiceTokenNotFound):
        await bus.handle(commands.RevokeServiceToken(jti="unknown"))


async def test_service_from_token_record_mismatch(service_in_db, user_in_db, uow):
    _, record = await issue(uow, service="other-service", user=user_in_db.name)
    payload = {"type": "service", "service": service_in_db.name, "user": user_in_db.name, "jti": record.jti}
    token = create_access_token(payload=payload, expires_delta=timedelta(minutes=5))
    with pytest.raises(ValueError, match="does not match"):
        await service_from_token(token, uow)


async def test_service_from_token_deleted_user(service_in_db, uow):
    # the record exists, but the user who obtained the token does not (anymore)
    token, _ = await issue(uow, service=service_in_db.name, user="deleted-user")
    with pytest.raises((NoResultFound, StopIteration, RuntimeError)):
        await service_from_token(token, uow)


def legacy_token(service_name, user_name="user"):
    payload = {"type": "service", "service": service_name, "origin": "GitHub", "user": user_name}
    return create_access_token(payload=payload, expires_delta=timedelta(minutes=5))


async def test_service_from_token_legacy_rejected_by_default(service_in_db, user_in_db, uow, monkeypatch):
    monkeypatch.setattr(settings, "legacy_service_tokens_accepted_until", None)
    with pytest.raises(ValueError, match="legacy"):
        await service_from_token(legacy_token(service_in_db.name, user_in_db.name), uow)


async def test_service_from_token_legacy_accepted_until(service_in_db, user_in_db, uow, monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(settings, "legacy_service_tokens_accepted_until", now + timedelta(days=1))
    verified_service = await service_from_token(legacy_token(service_in_db.name, user_in_db.name), uow)
    assert verified_service == service_in_db

    monkeypatch.setattr(settings, "legacy_service_tokens_accepted_until", now - timedelta(seconds=1))
    with pytest.raises(ValueError, match="legacy"):
        await service_from_token(legacy_token(service_in_db.name, user_in_db.name), uow)


async def test_service_from_token_legacy_naive_datetime_is_utc(service_in_db, user_in_db, uow, monkeypatch):
    until = (datetime.now(timezone.utc) + timedelta(hours=1)).replace(tzinfo=None)
    monkeypatch.setattr(settings, "legacy_service_tokens_accepted_until", until)
    assert await service_from_token(legacy_token(service_in_db.name, user_in_db.name), uow) == service_in_db


async def test_service_from_token_legacy_deleted_user(service_in_db, uow, monkeypatch):
    monkeypatch.setattr(
        settings, "legacy_service_tokens_accepted_until", datetime.now(timezone.utc) + timedelta(days=1)
    )
    with pytest.raises((NoResultFound, StopIteration, RuntimeError)):
        await service_from_token(legacy_token(service_in_db.name, "deleted-user"), uow)


async def test_service_from_token_without_user_is_rejected(service_in_db, uow, monkeypatch):
    monkeypatch.setattr(
        settings, "legacy_service_tokens_accepted_until", datetime.now(timezone.utc) + timedelta(days=1)
    )
    token = create_access_token({"type": "service", "service": service_in_db.name}, timedelta(minutes=5))
    # The identity claim shape check refuses the missing user before any lookup.
    with pytest.raises(ValueError, match="invalid identity claim"):
        await service_from_token(token, uow)


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "asdf", "deployment": 23, "exp": 123},
        {"type": "deployment", "exp": 123},
    ],
)
async def test_deployment_from_token_value_error(payload, uow):
    token = create_access_token(payload=payload)
    with pytest.raises(ValueError):
        await deployment_from_token(token, uow)


async def test_deployment_from_token_not_in_db(uow):
    payload = {"type": "deployment", "deployment": 23, "exp": 123}
    token = create_access_token(payload=payload)
    with pytest.raises((NoResultFound, StopIteration, RuntimeError)):
        await deployment_from_token(token, uow)


async def test_deployment_from_token_happy(deployment_in_db, uow):
    payload = {"type": "deployment", "deployment": deployment_in_db.id, "exp": 123}
    token = create_access_token(payload=payload)
    verified_deployment = await deployment_from_token(token, uow)
    assert verified_deployment == deployment_in_db


def token_record(jti, *, expired_days_ago=None, revoked_days_ago=None, now=None):
    now = now or datetime.now(timezone.utc)
    expires_at = now - timedelta(days=expired_days_ago) if expired_days_ago is not None else now + timedelta(days=1)
    revoked_at = now - timedelta(days=revoked_days_ago) if revoked_days_ago is not None else None
    return model.ServiceToken(
        jti=jti,
        service="fastdeploy",
        user="user",
        issued_at=now - timedelta(days=100),
        expires_at=expires_at,
        revoked_at=revoked_at,
    )


async def assert_purge_deletes_only_stale_records(bus, uow):
    records = [
        token_record("active"),
        token_record("expired-recently", expired_days_ago=5),
        token_record("expired-long-ago", expired_days_ago=31),
        token_record("revoked-recently", revoked_days_ago=5),
        token_record("revoked-long-ago", revoked_days_ago=31),
    ]
    async with uow:
        for record in records:
            await uow.service_tokens.add(record)
        await uow.commit()

    deleted = await bus.handle(commands.PurgeServiceTokens(retention_days=30))

    assert deleted == 2
    async with uow:
        remaining = {token.jti for token in await uow.service_tokens.list()}
    assert remaining == {"active", "expired-recently", "revoked-recently"}


async def test_purge_service_tokens_deletes_only_stale_records(bus, uow):
    await assert_purge_deletes_only_stale_records(bus, uow)


@pytest.mark.db("in_memory")
async def test_purge_service_tokens_deletes_only_stale_records_in_memory(bus, uow):
    await assert_purge_deletes_only_stale_records(bus, uow)


async def test_service_token_is_stale():
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=30)
    assert not token_record("active", now=now).is_stale(cutoff)
    assert not token_record("expired", expired_days_ago=29, now=now).is_stale(cutoff)
    assert token_record("expired", expired_days_ago=31, now=now).is_stale(cutoff)
    assert not token_record("revoked", revoked_days_ago=29, now=now).is_stale(cutoff)
    assert token_record("revoked", revoked_days_ago=31, now=now).is_stale(cutoff)


async def test_issue_service_token_purges_stale_records(user_in_db, uow, monkeypatch):
    monkeypatch.setattr(settings, "service_token_retention_days", 30)
    async with uow:
        await uow.service_tokens.add(token_record("expired-long-ago", expired_days_ago=31))
        await uow.service_tokens.add(token_record("revoked-recently", revoked_days_ago=5))
        await uow.commit()

    _, record = await issue(uow, service="fastdeploy", user=user_in_db.name)

    async with uow:
        remaining = {token.jti for token in await uow.service_tokens.list()}
    assert remaining == {"revoked-recently", record.jti}


async def test_signing_failure_leaves_service_token_inventory_unchanged(in_memory_uow, monkeypatch):
    monkeypatch.setattr(settings, "service_token_retention_days", 30)
    stale = token_record("expired-long-ago", expired_days_ago=31)
    await in_memory_uow.service_tokens.add(stale)
    monkeypatch.setattr(auth.jwt, "encode", Mock(side_effect=RuntimeError("synthetic signing failure")))

    with pytest.raises(RuntimeError, match="synthetic signing failure"):
        await issue(in_memory_uow)

    assert await in_memory_uow.service_tokens.list() == [stale]
    assert not in_memory_uow.committed


async def test_failed_service_token_commit_propagates_after_signing(in_memory_uow, monkeypatch):
    sign = Mock(wraps=auth.jwt.encode)
    monkeypatch.setattr(auth.jwt, "encode", sign)

    async def fail_commit():
        raise RuntimeError("synthetic commit failure")

    monkeypatch.setattr(in_memory_uow, "_commit", fail_commit)
    with pytest.raises(RuntimeError, match="synthetic commit failure"):
        await issue(in_memory_uow)

    sign.assert_called_once()


async def test_purged_service_token_is_rejected(bus, service_in_db, user_in_db, uow):
    token, record = await issue(uow, service=service_in_db.name, user=user_in_db.name)
    await bus.handle(commands.RevokeServiceToken(jti=record.jti))
    async with uow:
        stored = await uow.service_tokens.get_by_jti(record.jti)
        stored.revoked_at = datetime.now(timezone.utc) - timedelta(days=31)
        await uow.service_tokens.add(stored)
        await uow.commit()
    assert await bus.handle(commands.PurgeServiceTokens(retention_days=30)) == 1
    with pytest.raises(ValueError, match="unknown service token"):
        await service_from_token(token, uow)


async def issue_for_existing(uow, service, user, days=30, origin="ops"):
    return await issue_service_token_for_existing(service=service, origin=origin, user=user, days=days, uow=uow)


async def test_issue_service_token_for_existing_is_accepted_and_listed(service_in_db, user_in_db, uow, monkeypatch):
    # the token must work without any legacy grace period
    monkeypatch.setattr(settings, "legacy_service_tokens_accepted_until", None)
    token, record = await issue_for_existing(uow, service_in_db.name, user_in_db.name, days=30)
    payload = token_to_payload(token)
    assert payload["jti"] == record.jti
    expires_at = datetime.fromtimestamp(payload["exp"], tz=timezone.utc)
    expected = datetime.now(timezone.utc) + timedelta(days=30)
    assert abs((expected - expires_at).total_seconds()) < 5
    verified_service = await service_from_token(token, uow)
    assert verified_service == service_in_db
    assert verified_service.origin == "ops"
    async with uow:
        listed = {t.jti: t for t in await uow.service_tokens.list()}
    assert record.jti in listed
    assert listed[record.jti].revoked_at is None


async def test_issue_service_token_for_existing_can_be_revoked(bus, service_in_db, user_in_db, uow):
    token, record = await issue_for_existing(uow, service_in_db.name, user_in_db.name)
    await bus.handle(commands.RevokeServiceToken(jti=record.jti))
    with pytest.raises(ValueError, match="revoked"):
        await service_from_token(token, uow)


@pytest.mark.parametrize("days", [0, -1, 91])
async def test_issue_service_token_for_existing_refuses_days_out_of_range(
    days, service_in_db, user_in_db, uow, monkeypatch
):
    monkeypatch.setattr(settings, "service_token_max_expire_days", 90)
    with pytest.raises(ServiceTokenIssueRefused, match="between 1 and 90"):
        await issue_for_existing(uow, service_in_db.name, user_in_db.name, days=days)
    async with uow:
        assert await uow.service_tokens.list() == []


async def test_issue_service_token_for_existing_accepts_configured_max(service_in_db, user_in_db, uow, monkeypatch):
    monkeypatch.setattr(settings, "service_token_max_expire_days", 7)
    await issue_for_existing(uow, service_in_db.name, user_in_db.name, days=7)
    with pytest.raises(ServiceTokenIssueRefused, match="between 1 and 7"):
        await issue_for_existing(uow, service_in_db.name, user_in_db.name, days=8)


async def test_issue_service_token_for_existing_refuses_unknown_user(service_in_db, uow):
    with pytest.raises(ServiceTokenIssueRefused, match="unknown user 'nobody'"):
        await issue_for_existing(uow, service_in_db.name, "nobody")
    async with uow:
        assert await uow.service_tokens.list() == []


async def test_issue_service_token_for_existing_refuses_unknown_service(user_in_db, uow):
    with pytest.raises(ServiceTokenIssueRefused, match="unknown service 'nothing'"):
        await issue_for_existing(uow, "nothing", user_in_db.name)
    async with uow:
        assert await uow.service_tokens.list() == []


async def test_issue_service_token_for_existing_refuses_empty_origin(service_in_db, user_in_db, uow):
    with pytest.raises(ServiceTokenIssueRefused, match="origin"):
        await issue_for_existing(uow, service_in_db.name, user_in_db.name, origin=" ")


@pytest.mark.db("in_memory")
async def test_issue_service_token_for_existing_in_memory(service_in_db, user_in_db, uow):
    token, _ = await issue_for_existing(uow, service_in_db.name, user_in_db.name)
    assert (await service_from_token(token, uow)) == service_in_db
    with pytest.raises(ServiceTokenIssueRefused, match="unknown user"):
        await issue_for_existing(uow, service_in_db.name, "nobody")
    with pytest.raises(ServiceTokenIssueRefused, match="unknown service"):
        await issue_for_existing(uow, "nothing", user_in_db.name)


# --- password check: off the event loop, same work for unknown users ---


async def test_authenticate_user_checks_the_password_in_a_worker_thread(uow, user_in_db, password):
    import threading

    from deploy import auth

    threads = []
    real_verify = auth.verify_password

    def recording_verify(plain, hashed):
        threads.append(threading.current_thread())
        return real_verify(plain, hashed)

    with patch("deploy.auth.verify_password", recording_verify):
        user = await auth.authenticate_user(user_in_db.name, password, uow)
    assert user.name == user_in_db.name
    assert threads and all(thread is not threading.main_thread() for thread in threads)


async def test_authenticate_user_spends_a_hash_check_for_an_unknown_user(uow):
    import threading

    from deploy import auth

    calls = []

    def recording_dummy_verify(*args, **kwargs):
        calls.append(threading.current_thread())

    with (
        patch.object(auth, "dummy_verify", recording_dummy_verify),
        pytest.raises((NoResultFound, StopIteration)),
    ):
        await auth.authenticate_user("no-such-user", "password", uow)
    assert len(calls) == 1 and calls[0] is not threading.main_thread()


# Made with passlib 1.7.4 (bcrypt 4.2.0 backend, cost 4) before passlib was removed.
PASSLIB_HASHES = {
    "2b": "$2b$04$FvkAwlpLV.nDdopmZiEebO7Xm1zOOO8UfXvLoVTQy48eXJ8OzLfAO",
    "2a": "$2a$04$4zqCB/7LtIDrHqYqUYmdiOtfV2dGDu00AEP2VgSN4vQ31WvzLOmHq",
    "2y": "$2y$04$/mozO0xmZhfEdQFYl6jAnukb.O0a.vMlMVcJUYczsmCMCGSQcEjlS",
}
PASSLIB_PASSWORD = "synthetic-password"
# passlib hashed only the first 72 bytes of this 84-byte password.
PASSLIB_LONG_HASH = "$2b$04$dw5EerAhINpba/ZCiLLylOfpaqfHkmCocTd8zZTJV/Qb6D5eUAMJ2"
PASSLIB_LONG_PASSWORD = "\u00e4" * 40 + "tail"


@pytest.mark.parametrize("ident", sorted(PASSLIB_HASHES))
async def test_passlib_hashes_still_verify(ident):
    assert verify_password(PASSLIB_PASSWORD, PASSLIB_HASHES[ident])
    assert not verify_password(PASSLIB_PASSWORD + "x", PASSLIB_HASHES[ident])


async def test_long_passwords_are_cut_to_72_bytes_like_passlib():
    assert verify_password(PASSLIB_LONG_PASSWORD, PASSLIB_LONG_HASH)
    assert verify_password("\u00e4" * 36, PASSLIB_LONG_HASH)
    assert not verify_password("\u00e4" * 35, PASSLIB_LONG_HASH)


async def test_new_hashes_are_bcrypt_2b_with_the_configured_cost(monkeypatch):
    from deploy import auth

    monkeypatch.setattr(settings, "password_hash_rounds", 5)
    hashed = auth.get_password_hash(PASSLIB_PASSWORD)
    assert hashed.startswith("$2b$05$")
    assert verify_password(PASSLIB_PASSWORD, hashed)


@pytest.mark.parametrize(
    "unusable",
    [
        "not-a-hash",
        "",
        "$2b$04$short",
        "\u00e4" * 60,
        "$2b$03$" + "a" * 53,
        "$2x$04$" + "a" * 53,
        "$2b$04$" + "a" * 52 + "!",
        PASSLIB_HASHES["2b"] + "\n",
        None,
    ],
)
async def test_unusable_stored_hash_raises_value_error(unusable):
    with pytest.raises(ValueError):
        verify_password(PASSLIB_PASSWORD, unusable)


@pytest_asyncio.fixture(loop_scope="function")
async def bcrypt_user_in_db(uow):
    """A user whose password hash passlib made, as stored by earlier releases."""
    user = model.User(name="bcrypt-user", password=PASSLIB_HASHES["2b"])
    async with uow:
        await uow.users.add(user)
        await uow.commit()
    return user


async def test_authenticate_user_with_bcrypt(uow, bcrypt_user_in_db):
    from deploy import auth

    assert (await auth.authenticate_user(bcrypt_user_in_db.name, PASSLIB_PASSWORD, uow)).name == "bcrypt-user"
    with pytest.raises(ValueError, match="invalid password"):
        await auth.authenticate_user(bcrypt_user_in_db.name, "wrong", uow)


@pytest.mark.parametrize("refused_password", ["with\x00nul", "x" * 5000])
async def test_authenticate_user_spends_a_hash_check_when_bcrypt_refuses_the_password(
    uow, bcrypt_user_in_db, refused_password
):
    """bcrypt refuses these passwords at once; an existing user must not answer faster than an unknown one."""
    from deploy import auth

    # the point of the test: the library raises instead of checking
    with pytest.raises(ValueError):
        auth.verify_password(refused_password, bcrypt_user_in_db.password)

    calls = []
    with (
        patch.object(auth, "dummy_verify", lambda *args, **kwargs: calls.append(1)),
        pytest.raises(ValueError, match=r"^invalid password$"),
    ):
        await auth.authenticate_user(bcrypt_user_in_db.name, refused_password, uow)
    assert calls == [1]


async def test_authenticate_user_spends_a_hash_check_for_an_unusable_stored_hash(uow, user_in_db):
    from deploy import auth

    user_in_db.password = "not-a-hash"
    async with uow:
        await uow.users.add(user_in_db)
        await uow.commit()
    calls = []
    with (
        patch.object(auth, "dummy_verify", lambda *args, **kwargs: calls.append(1)),
        pytest.raises(ValueError, match="invalid password"),
    ):
        await auth.authenticate_user(user_in_db.name, "password", uow)
    assert calls == [1]
