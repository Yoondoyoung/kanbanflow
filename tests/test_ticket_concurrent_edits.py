"""Two people editing one ticket: nobody's change disappears without a word."""

import html
import json
import re
from datetime import date

import pytest
from sqlmodel import Session

from app.auth import make_csrf_token
from app.models import Sprint, SprintStatus, Ticket, TicketStatus
from app.services import create_ticket, set_status, update_ticket


@pytest.fixture
def ticket_page(client, engine, make_user, make_project, add_member, login_as):
    ada = make_user(email="ada@example.com", name="Ada")
    bob = make_user(email="bob@example.com", name="Bob")
    project = make_project(ada)
    add_member(project, bob)
    with Session(engine) as session:
        ticket_id = create_ticket(session, project, ada, title="Retry", description="one\r\ntwo").id
    login_as(ada.email)
    url = f"/projects/{project.slug}/tickets/1"

    class Page:
        def open(self):
            """The values and hidden baseline a browser would hold."""
            page = client.get(url).text
            raw = re.search(r'name="original" value="([^"]*)"', page).group(1)
            self.original = html.unescape(raw)
            self.values = json.loads(self.original)

        def save(self, **edits):
            return client.post(
                url,
                data={
                    "_csrf": make_csrf_token(ada.id),
                    "original": self.original,
                    **self.values,
                    **edits,
                },
                follow_redirects=False,
            )

        def bob_changes(self, status=None, **changes):
            with Session(engine) as session:
                ticket = session.get(Ticket, ticket_id)
                if changes:
                    update_ticket(session, ticket, project, actor=bob, **changes)
                if status:
                    set_status(session, ticket, status, actor=bob)

        def ticket(self):
            with Session(engine) as session:
                return session.get(Ticket, ticket_id)

    page = Page()
    page.bob, page.project = bob, project
    return page


def test_saving_one_field_keeps_what_others_changed_meanwhile(ticket_page):
    ticket_page.open()
    ticket_page.bob_changes(
        status=TicketStatus.DONE, assignee_id=ticket_page.bob.id, blocked_reason="Keys"
    )

    response = ticket_page.save(title="Retry (fixed typo)")

    ticket = ticket_page.ticket()
    assert response.status_code == 303
    assert ticket.title == "Retry (fixed typo)"
    assert ticket.status is TicketStatus.DONE
    assert ticket.completed_at is not None
    assert (ticket.assignee_id, ticket.blocked_reason) == (ticket_page.bob.id, "Keys")


def test_changing_the_same_field_asks_before_overwriting(ticket_page):
    ticket_page.open()
    ticket_page.bob_changes(title="Bob's title", status=TicketStatus.DONE)

    response = ticket_page.save(title="Ada's title")

    assert response.status_code == 422
    assert "Someone else changed Title while you were editing" in response.text
    assert ticket_page.ticket().title == "Bob's title"
    shown = re.search(r'id="detail-title" name="title" value="([^"]*)"', response.text).group(1)
    assert html.unescape(shown) == "Ada's title"

    # The page now knows about Bob's version, so saving again is a deliberate overwrite.
    raw = re.search(r'name="original" value="([^"]*)"', response.text).group(1)
    ticket_page.original = html.unescape(raw)
    ticket_page.values = json.loads(ticket_page.original)
    assert ticket_page.save(title="Ada's title").status_code == 303
    assert ticket_page.ticket().title == "Ada's title"
    assert ticket_page.ticket().status is TicketStatus.DONE


def test_making_the_same_change_is_not_a_conflict(ticket_page):
    ticket_page.open()
    ticket_page.bob_changes(status=TicketStatus.DONE)

    assert ticket_page.save(status="DONE").status_code == 303


def test_clearing_a_field_still_works(ticket_page):
    ticket_page.bob_changes(blocked_reason="Keys")
    ticket_page.open()

    assert ticket_page.save(blocked_reason="").status_code == 303
    assert ticket_page.ticket().blocked_reason is None


def test_finished_ticket_in_a_closed_sprint_can_still_be_corrected(ticket_page, engine):
    with Session(engine) as session:
        sprint = Sprint(
            project_id=ticket_page.project.id,
            name="Old",
            goal="g",
            status=SprintStatus.CLOSED,
            start_date=date(2026, 9, 1),
            end_date=date(2026, 9, 8),
        )
        session.add(sprint)
        session.flush()
        ticket = session.get(Ticket, ticket_page.ticket().id)
        ticket.sprint_id = sprint.id
        session.add(ticket)
        session.commit()
    ticket_page.open()

    assert ticket_page.save(title="Corrected").status_code == 303
    assert ticket_page.ticket().title == "Corrected"


@pytest.mark.parametrize("original", ["not json", "[]", '{"title": 5}'])
def test_a_damaged_baseline_is_refused_not_trusted(ticket_page, original):
    ticket_page.open()
    ticket_page.original = original

    assert ticket_page.save(title="New").status_code == 422
    assert ticket_page.ticket().title == "Retry"
