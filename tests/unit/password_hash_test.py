"""Stored password hashes: passlib-compatible padding, the usability check and the CLI around it."""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import bcrypt
import pytest
from sqlalchemy.sql.dml import Update
from sqlalchemy.sql.selectable import Select
from typer.testing import CliRunner

from deploy.auth import BCRYPT_ALPHABET, password_hash_usable, verify_password

COMMANDS_PATH = Path(__file__).resolve().parents[2] / "commands.py"
PASSWORD = "synthetic-password"


@pytest.fixture(scope="module")
def stored_hash() -> str:
    return bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()


def with_padding_bits(hashed: str, position: int, bits: int) -> str:
    char = BCRYPT_ALPHABET[BCRYPT_ALPHABET.index(hashed[position]) | bits]
    return hashed[:position] + char + hashed[position + 1 :]


@pytest.mark.parametrize("position, bits", [(28, 0b0101), (59, 0b01), (59, 0b10)])
def test_padding_bits_set_by_other_implementations_still_verify(stored_hash, position, bits):
    noncanonical = with_padding_bits(stored_hash, position, bits)
    assert noncanonical != stored_hash
    assert verify_password(PASSWORD, noncanonical) is True
    assert verify_password("wrong-password", noncanonical) is False
    assert password_hash_usable(noncanonical) is True


@pytest.mark.parametrize(
    "hashed",
    [None, "", "plain", "$2$12$" + "a" * 53, "$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA", "$2b$03$" + "a" * 53],
)
def test_unusable_hashes(hashed):
    assert password_hash_usable(hashed) is False


def test_bcrypt_hash_is_usable(stored_hash):
    assert password_hash_usable(stored_hash) is True


@pytest.fixture(scope="module")
def commands_module():
    spec = importlib.util.spec_from_file_location("fastdeploy_commands_password", COMMANDS_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def stored(commands_module, monkeypatch, stored_hash):
    """The user table as (id, password) rows, behind the two database helpers of the CLI."""
    rows = {1: stored_hash, 2: "$2$12$" + "a" * 53, 3: None}

    async def password_rows():
        return sorted(rows.items())

    async def store_password_hash(user_id, password_hash):
        if user_id not in rows:
            return False
        rows[user_id] = password_hash
        return True

    monkeypatch.setattr(commands_module, "_password_rows", password_rows)
    monkeypatch.setattr(commands_module, "_store_password_hash", store_password_hash)
    return rows


def test_checkpasswordhashes_lists_only_ids(commands_module, stored):
    result = CliRunner().invoke(commands_module.cli, ["checkpasswordhashes"])
    assert result.exit_code == 1
    assert result.stdout == "user ids without a usable password hash: 2 3\n"
    assert "$2" not in result.output


def test_checkpasswordhashes_clean(commands_module, stored, stored_hash):
    for user_id in stored:
        stored[user_id] = stored_hash
    result = CliRunner().invoke(commands_module.cli, ["checkpasswordhashes"])
    assert result.exit_code == 0
    assert result.stdout == "all stored password hashes are usable\n"


def failing_database(*args):
    raise RuntimeError("synthetic-secret-connection-detail")


def test_checkpasswordhashes_database_failure_is_reported_without_details(commands_module, monkeypatch):
    monkeypatch.setattr(commands_module, "_password_rows", failing_database)
    result = CliRunner().invoke(commands_module.cli, ["checkpasswordhashes"])
    assert result.exit_code == 2
    assert "could not read the users" in result.output
    assert "synthetic-secret" not in result.output


def answers(monkeypatch, commands_module, *values):
    prompt = MagicMock(side_effect=list(values))
    monkeypatch.setattr(commands_module.getpass, "getpass", prompt)
    return prompt


def test_setpassword_reaches_zero_and_negative_ids(commands_module, stored, monkeypatch):
    stored[0] = stored[-5] = None
    for user_id in ("0", "-5"):
        answers(monkeypatch, commands_module, "synthetic-pass", "synthetic-pass")
        result = CliRunner().invoke(commands_module.cli, ["setpassword", "--user-id", user_id])
        assert result.exit_code == 0, result.output
    assert verify_password("synthetic-pass", stored[0]) and verify_password("synthetic-pass", stored[-5])


def test_setpassword_stores_the_exact_password_as_bcrypt_hash(commands_module, stored, monkeypatch):
    prompt = answers(monkeypatch, commands_module, " synthetic new password ", " synthetic new password ")
    result = CliRunner().invoke(commands_module.cli, ["setpassword", "--user-id", "2"])
    assert result.exit_code == 0, result.output
    assert result.stdout == "password of user 2 set\n"
    assert prompt.call_count == 2
    assert verify_password(" synthetic new password ", stored[2])
    assert not verify_password("synthetic new password", stored[2])
    assert stored[2] not in result.output
    assert "synthetic new password" not in result.output


@pytest.mark.parametrize(
    "entries, user_id, message",
    [
        (["synthetic-one", "synthetic-one "], "2", "passwords differ, nothing changed"),
        (["x" * 4097] * 2, "2", "password refused"),
        (["synthetic-new-password"] * 2, "9", "no user with id 9"),
        (["", ""], "2", "empty password refused"),
        ([], "2147483648", "no user with id 2147483648"),
        ([], "-2147483649", "no user with id -2147483649"),
    ],
)
def test_setpassword_refusals_change_nothing(commands_module, stored, monkeypatch, entries, user_id, message):
    before = dict(stored)
    answers(monkeypatch, commands_module, *entries)
    result = CliRunner().invoke(commands_module.cli, ["setpassword", "--user-id", user_id])
    assert result.exit_code == 1
    assert message in result.output
    assert stored == before


def test_setpassword_database_failure_shows_neither_password_nor_hash(commands_module, monkeypatch):
    monkeypatch.setattr(commands_module, "_store_password_hash", failing_database)
    answers(monkeypatch, commands_module, "synthetic-typed-password", "synthetic-typed-password")
    result = CliRunner().invoke(commands_module.cli, ["setpassword", "--user-id", "2"])
    assert result.exit_code == 2
    assert "could not confirm that the new password was stored" in result.output
    assert "synthetic-typed-password" not in result.output
    assert "$2b$" not in result.output
    assert "synthetic-secret" not in result.output


def test_cli_tracebacks_hide_local_variables(commands_module):
    assert commands_module.cli.pretty_exceptions_show_locals is False


class RecordingEngine:
    """Stands in for the async engine; records the statements the helpers execute."""

    def __init__(self, rows=(), rowcount=1):
        self.statements, self.rows, self.rowcount, self.disposed = [], list(rows), rowcount, False
        engine = self

        class Connection:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def execute(self, statement):
                engine.statements.append(statement)
                return MagicMock(rowcount=engine.rowcount, __iter__=lambda _: iter(engine.rows))

        self.connect = self.begin = Connection

    async def dispose(self):
        self.disposed = True


@pytest.mark.asyncio
async def test_database_helpers_run_sql_statements_and_hide_parameters(commands_module, monkeypatch):
    engines, options = [], []

    def create(url, **kwargs):
        options.append(kwargs)
        engines.append(RecordingEngine(rows=[MagicMock(id=4, password=None)]))
        return engines[-1]

    monkeypatch.setattr(commands_module, "create_async_engine", create)
    assert await commands_module._password_rows() == [(4, None)]
    assert await commands_module._store_password_hash(4, "synthetic-hash") is True
    # The module's own `update` command must not shadow SQLAlchemy's update().
    assert isinstance(engines[0].statements[0], Select)
    assert isinstance(engines[1].statements[0], Update)
    assert all(engine.disposed for engine in engines)
    assert options == [{"hide_parameters": True}] * 2


def test_setpassword_refuses_to_read_a_password_with_echo(commands_module, stored, monkeypatch):
    before = dict(stored)

    def echoing_getpass(prompt=""):
        import warnings

        warnings.warn("Can not control echo on the terminal.", commands_module.getpass.GetPassWarning, stacklevel=2)
        return "synthetic-echoed-password"

    monkeypatch.setattr(commands_module.getpass, "getpass", echoing_getpass)
    result = CliRunner().invoke(commands_module.cli, ["setpassword", "--user-id", "2"])
    assert result.exit_code == 1
    assert "no terminal" in result.output
    assert stored == before
