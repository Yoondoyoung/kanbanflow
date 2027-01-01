"""Error pages for people; API clients and partial page requests keep JSON."""

import logging
from contextlib import contextmanager

from fastapi import HTTPException, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from app.auth import optional_user
from app.db import get_session
from app.routers.web_common import render

logger = logging.getLogger(__name__)

_PAGES = {
    "Project not found": (
        "We can’t find that project",
        "It may have been deleted, or you may not be a member. Ask the project’s owner to add "
        "you, or check the address.",
    ),
    "Ticket not found": (
        "We can’t find that ticket",
        "It may have been deleted, or the address may be wrong.",
    ),
    "Invalid CSRF token": (
        "That form is out of date",
        "Nothing was saved. Go back, copy anything you typed, then reload the page and try again.",
    ),
}
_BY_STATUS = {
    403: (
        "You can’t do that here",
        "Your role in this project doesn’t allow it. Ask the project’s owner if you need it.",
    ),
    404: ("We can’t find that page", "The address may be wrong, or the page may have moved."),
    500: (
        "Something went wrong on our side",
        "Your last change may not have been saved. Go back and check, then try again.",
    ),
}
_OTHER = ("That didn’t work", "Nothing was changed. Go back and try again.")


def wants_page(request: Request) -> bool:
    return (
        "text/html" in request.headers.get("accept", "")
        and "HX-Request" not in request.headers
        and "authorization" not in request.headers
        and not request.url.path.startswith(("/api/", "/mcp"))
    )


def error_page(request: Request, status_code: int, detail: object = None) -> Response:
    heading, explanation = _PAGES.get(str(detail)) or _BY_STATUS.get(status_code, _OTHER)
    context = {"user": None, "heading": heading, "explanation": explanation}
    # The request's own session is already closed here. Tests swap get_session, so ask the app.
    open_session = contextmanager(request.app.dependency_overrides.get(get_session, get_session))
    try:
        with open_session() as session:
            context["user"] = optional_user(request, session)
            return render(request, "error.html", context, status_code, session=session)
    except (SQLAlchemyError, HTTPException):
        logger.exception("could not load the signed-in user for an error page")
        return render(request, "error.html", {**context, "user": None}, status_code)
