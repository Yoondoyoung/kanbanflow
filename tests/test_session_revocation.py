"""Changing a password locks out whoever else holds the account."""

import pytest
from sqlmodel import Session, select

from app.auth import SESSION_COOKIE, issue_api_token, make_csrf_token
from app.models import ApiToken, User


@pytest.fixture
def changed(client, engine, make_user, login_as):
    """A signed-in user who changes their password while another cookie and a token exist."""
    user = make_user(email="ada@example.com", password="old-password")
    with Session(engine) as session:
        _, token = issue_api_token(session, session.get(User, user.id), "laptop", "write")
    login_as(user.email, "old-password")
    stolen = client.cookies[SESSION_COOKIE]
    response = client.post(
        "/settings/password",
        data={
            "_csrf": make_csrf_token(user.id),
            "current_password": "old-password",
            "new_password": "new-password",
            "confirm_password": "new-password",
        },
    )
    return response, stolen, token


def test_other_sessions_end_but_this_one_continues(client, changed):
    response, stolen, _ = changed

    assert response.url.path == "/settings"
    assert client.get("/settings").status_code == 200

    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, stolen)
    assert client.get("/settings").status_code == 401


def test_api_tokens_are_revoked_and_the_page_says_so(client, engine, changed):
    response, _, token = changed

    client.cookies.clear()
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/v1/projects", headers=headers).status_code == 401
    with Session(engine) as session:
        assert session.exec(select(ApiToken)).one().revoked_at is not None
    assert "API tokens were revoked" in response.text


def test_cookies_issued_before_this_check_existed_are_refused(client, make_user):
    from app.auth import _serializer

    user = make_user(email="ada@example.com")
    client.cookies.set(SESSION_COOKIE, _serializer.dumps(user.id))

    assert client.get("/settings").status_code == 401
