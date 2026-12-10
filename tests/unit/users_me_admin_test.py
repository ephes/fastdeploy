import pytest
from httpx import ASGITransport, AsyncClient

from deploy.config import settings

pytestmark = [pytest.mark.asyncio, pytest.mark.db("in_memory")]


async def get_me(app, token: str):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get("/users/me", headers={"Authorization": f"Bearer {token}"})


@pytest.mark.parametrize("admins, expected", [([], False), (["someone-else"], False), (["user"], True)])
async def test_users_me_tells_whether_the_user_is_an_administrator(
    app, valid_access_token_in_db, user_in_db, monkeypatch, admins, expected
):
    monkeypatch.setattr(settings, "service_token_admin_users", admins)
    response = await get_me(app, valid_access_token_in_db)
    assert response.status_code == 200
    assert response.json() == {"id": user_in_db.id, "name": "user", "is_admin": expected}


async def test_users_me_exposes_no_password_hash(app, valid_access_token_in_db):
    response = await get_me(app, valid_access_token_in_db)
    assert set(response.json()) == {"id", "name", "is_admin"}
