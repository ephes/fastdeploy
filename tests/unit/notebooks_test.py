"""Published notebooks carry code only: no outputs, no tokens."""

import base64
import binascii
import json
import re
from pathlib import Path

import pytest

NOTEBOOKS = sorted((Path(__file__).resolve().parents[2] / "notebooks").rglob("*.ipynb"))
# Base64url of a JSON object starting with '{"': the usual start of a JWT header or payload.
JWT_PREFIX = re.compile(r"eyJ[A-Za-z0-9_-]{6,}")
# Runs of base64url characters and dots; a compact JWS is header.payload.signature inside one.
DOTTED_RUN = re.compile(r"[A-Za-z0-9_.-]+")


def _json_object(segment: str) -> dict | None:
    try:
        value = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
    except (binascii.Error, ValueError):
        return None
    return value if isinstance(value, dict) else None


def jwt_like(text: str) -> bool:
    """Whether text holds a JWT, also one whose JSON does not start with '{"'."""
    if JWT_PREFIX.search(text):
        return True
    # Any dot-separated segment that decodes to a JSON object with "alg" is a JWS header.
    return any(
        "alg" in (_json_object(segment) or {})
        for run in DOTTED_RUN.findall(text)
        for segment in run.split(".")
        if len(segment) >= 8
    )


@pytest.mark.parametrize(
    "token",
    [
        "eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyIjoieCJ9.c2lnbmF0dXJl",
        # '{ "alg": ...}' with a space after the brace: does not start with eyJ
        base64.urlsafe_b64encode(b'{ "alg": "HS256", "typ": "JWT" }').decode().rstrip("=")
        + "."
        + base64.urlsafe_b64encode(b'{ "user": "x" }').decode().rstrip("=")
        + ".c2lnbmF0dXJl",
        # empty claims object: a three-character payload
        base64.urlsafe_b64encode(b'{ "alg": "HS256" }').decode().rstrip("=")
        + "."
        + base64.urlsafe_b64encode(b"{ }").decode().rstrip("=")
        + ".c2lnbmF0dXJl",
        # behind a dotted prefix
        "artifact.v1." + base64.urlsafe_b64encode(b'{ "alg": "HS256" }').decode().rstrip("=") + ".e30.c2lnbmF0dXJl",
    ],
)
def test_jwt_detection(token):
    assert jwt_like(f'"ACCESS_TOKEN": "{token}"')


def test_jwt_detection_ignores_dotted_names():
    assert not jwt_like("deploy.entrypoints.fastapi_app and example.com.localdomain")


def test_notebooks_are_found():
    assert NOTEBOOKS


@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda path: path.name)
def test_notebook_has_no_outputs_and_no_jwt(path):
    text = path.read_text(encoding="utf-8")
    notebook = json.loads(text)
    code_cells = [cell for cell in notebook["cells"] if cell["cell_type"] == "code"]
    assert all(cell.get("outputs") == [] for cell in code_cells), "clear the notebook outputs before committing"
    assert all(cell.get("execution_count") is None for cell in code_cells)
    assert not jwt_like(text), "a JWT-like string is in the notebook"
