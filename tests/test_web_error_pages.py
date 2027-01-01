"""People in a browser get a page that says what happened; programs still get JSON."""

import pytest

from app.auth import CSRF_MAX_AGE, SESSION_MAX_AGE

HTML = {"Accept": "text/html,application/xhtml+xml"}


def test_missing_project_page_explains_and_offers_a_way_out(client, make_user, login_as):
    user = make_user(email="ada@example.com", name="Ada")
    login_as(user.email)

    response = client.get("/projects/nope", headers=HTML)

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "We can’t find that project" in response.text
    assert 'href="/dashboard"' in response.text
    assert 'data-testid="app-sidebar"' in response.text  # still inside the app


def test_someone_elses_project_looks_the_same_as_a_missing_one(
    client, make_user, make_project, login_as
):
    project = make_project(make_user(email="bob@example.com"))
    make_user(email="ada@example.com", name="Ada")
    login_as("ada@example.com")

    theirs = client.get(f"/projects/{project.slug}", headers=HTML)
    missing = client.get("/projects/nope", headers=HTML)

    assert (theirs.status_code, theirs.text) == (missing.status_code, missing.text)


def test_unknown_address_while_signed_out_points_to_sign_in(client):
    response = client.get("/no-such-page", headers=HTML)

    assert response.status_code == 404
    assert "We can’t find that page" in response.text
    assert 'href="/login"' in response.text


def test_rejected_form_explains_how_to_recover(client, make_user, make_project, login_as):
    owner = make_user(email="ada@example.com")
    project = make_project(owner)
    login_as(owner.email)

    response = client.post(
        f"/projects/{project.slug}/tickets", data={"title": "T", "_csrf": "stale"}, headers=HTML
    )

    assert response.status_code == 403
    assert "That form is out of date" in response.text


@pytest.mark.parametrize(
    ("path", "headers"),
    [
        ("/api/v1/projects/nope", HTML),
        ("/projects/nope", {"Accept": "application/json"}),
        ("/projects/nope", {**HTML, "HX-Request": "true"}),
    ],
)
def test_programs_and_partial_requests_keep_json(client, make_user, login_as, path, headers):
    login_as(make_user(email="ada@example.com").email)

    response = client.get(path, headers=headers)

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/json"


def test_forms_keep_working_for_as_long_as_the_session(client):
    assert CSRF_MAX_AGE == SESSION_MAX_AGE


def test_new_project_shows_the_owner_where_to_start(client, make_user, make_project, login_as):
    owner = make_user(email="ada@example.com")
    project = make_project(owner)
    login_as(owner.email)

    page = client.get(f"/projects/{project.slug}").text

    for step in ("File the first ticket", "Add a sprint", "Add your team"):
        assert step in page
    main = page.split('<div class="project-board')[1].split("<dialog")[0]
    assert main.count("app-primary-button") == 1
    for ref in ("ticketModalOpener", "sprintFormOpener"):
        assert page.count(f'x-ref="{ref}"') == 1  # dialogs return focus here


def test_new_project_guide_offers_members_only_what_they_can_do(
    client, make_user, make_project, add_member, login_as
):
    project = make_project(make_user(email="ada@example.com"))
    bob = make_user(email="bob@example.com")
    add_member(project, bob)
    login_as(bob.email)

    page = client.get(f"/projects/{project.slug}").text

    assert "File the first ticket" in page
    assert "Add a sprint" not in page
    assert "Add your team" not in page


def test_guide_goes_away_once_there_is_a_ticket(client, session, make_user, make_project, login_as):
    from app.services import create_ticket

    owner = make_user(email="ada@example.com")
    project = make_project(owner)
    create_ticket(session, project, owner, title="First")
    login_as(owner.email)

    page = client.get(f"/projects/{project.slug}/backlog").text

    assert "File the first ticket" not in page
    assert "First" in page
