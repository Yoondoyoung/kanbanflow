"""Ticket pages: detail, edit, status, comments and attachments."""

import json
from datetime import date

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import RedirectResponse
from pydantic import ValidationError
from sqlmodel import Session, select

from app import attachments, comments
from app.activity import timeline
from app.auth import (
    current_user,
    project_owner,
    project_reader,
    project_writer,
    verify_csrf,
)
from app.db import begin_write, get_session
from app.errors import Invalid
from app.github_sync import branch_command, ticket_development, ticket_reference
from app.models import (
    Priority,
    Project,
    ProjectMember,
    Sprint,
    SprintStatus,
    Ticket,
    TicketAttachment,
    TicketComment,
    TicketStatus,
    TicketType,
    User,
)
from app.routers.web_cards import card_context
from app.routers.web_common import COLUMNS, render
from app.schemas import StatusUpdate, TicketUpdate
from app.services import (
    create_ticket,
    delete_ticket_record,
    set_status,
    update_ticket,
)

router = APIRouter(tags=["web"])


# Hoisted so `Form(...)` isn't called in an argument default (ruff B008).
_DEFAULT_TICKET_TYPE = Form(TicketType.TASK)
_DEFAULT_PRIORITY = Form(Priority.MEDIUM)
_STATUS_FORM_FIELD = Form(..., alias="status")
_MENTION_IDS_FORM = Form(None)
_FILES_FORM = File(...)
_DUE_DATE_FORM = Form(None)


# What the edit form calls each field.
_FIELD_LABELS = {
    "title": "Title",
    "description": "Details",
    "type": "Category",
    "priority": "Priority",
    "story_points": "Effort",
    "due_date": "Due date",
    "assignee_id": "Owner",
    "status": "Progress",
    "resolution_notes": "Outcome notes",
    "blocked_reason": "Blocked reason",
    "sprint_id": "Schedule",
}


def _project_ticket(session: Session, project: Project, ticket_number: int) -> Ticket:
    ticket = session.exec(
        select(Ticket).where(Ticket.project_id == project.id, Ticket.ticket_number == ticket_number)
    ).first()
    if ticket is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ticket not found")
    return ticket


def _ticket_comments(
    session: Session, project: Project, ticket: Ticket, viewer: User
) -> tuple[list[dict], list[User]]:
    members = session.exec(
        select(User)
        .join(ProjectMember, ProjectMember.user_id == User.id)
        .where(ProjectMember.project_id == project.id)
        .order_by(User.name)
    ).all()
    viewer_membership = session.exec(
        select(ProjectMember).where(
            ProjectMember.project_id == project.id,
            ProjectMember.user_id == viewer.id,
        )
    ).one()
    names = {member.id: member.name or member.email for member in members}
    rows = session.exec(
        select(TicketComment, User)
        .join(User, User.id == TicketComment.author_id)
        .where(TicketComment.ticket_id == ticket.id)
        .order_by(TicketComment.created_at)
    ).all()
    return (
        [
            {
                "comment": comment,
                "author_name": author.name or author.email,
                "mention_names": [
                    names[user_id]
                    for user_id in comment.mentioned_user_ids
                    if user_id in names and f"@{names[user_id]}" not in comment.body
                ],
                "can_edit": comments.can_edit(comment, viewer),
                "can_delete": comments.can_delete(comment, viewer, viewer_membership.role),
            }
            for comment, author in rows
        ],
        members,
    )


def _render_ticket_comments(
    request: Request,
    session: Session,
    user: User,
    project: Project,
    ticket: Ticket,
    *,
    error: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> Response:
    comments, members = _ticket_comments(session, project, ticket, user)
    return render(
        request,
        "partials/ticket_comments.html",
        {
            "user": user,
            "project": project,
            "ticket": ticket,
            "comments": comments,
            "members": members,
            "comment_error": error,
        },
        status_code=status_code,
    )


def _attachment_context(
    session: Session, project: Project, ticket: Ticket, viewer: User, error: str | None = None
) -> dict:
    role = session.exec(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project.id, ProjectMember.user_id == viewer.id
        )
    ).one()
    rows = session.exec(
        select(TicketAttachment)
        .where(TicketAttachment.ticket_id == ticket.id)
        .order_by(TicketAttachment.created_at)
    ).all()
    items = [
        {
            "attachment": row,
            "url": f"/projects/{project.slug}/attachments/{row.id}",
            "delete_url": (
                f"/projects/{project.slug}/tickets/{ticket.ticket_number}"
                f"/attachments/{row.id}/delete"
            ),
            "can_delete": attachments.can_delete(row, viewer, role),
        }
        for row in rows
    ]
    return {
        "attachment_images": [item for item in items if item["attachment"].is_image],
        "attachment_files": [item for item in items if not item["attachment"].is_image],
        "attachment_error": error,
        "attachment_max_bytes": attachments.ATTACHMENT_MAX_BYTES,
    }


def _render_ticket_attachments(
    request: Request,
    session: Session,
    user: User,
    project: Project,
    ticket: Ticket,
    *,
    error: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> Response:
    return render(
        request,
        "partials/ticket_attachments.html",
        {
            "user": user,
            "project": project,
            "ticket": ticket,
            **_attachment_context(session, project, ticket, user, error),
        },
        status_code=status_code,
    )


def _form_values(ticket: Ticket) -> dict[str, str]:
    """The edit form's fields as the browser submits them."""
    values = {
        "title": ticket.title,
        "description": ticket.description,
        "type": ticket.type.value,
        "priority": ticket.priority.value,
        "story_points": str(ticket.story_points or ""),
        "due_date": ticket.due_date.isoformat() if ticket.due_date else "",
        "assignee_id": ticket.assignee_id or "",
        "status": ticket.status.value,
        "resolution_notes": ticket.resolution_notes or "",
        "blocked_reason": ticket.blocked_reason or "",
        "sprint_id": ticket.sprint_id or "",
    }
    # Textareas submit CRLF; compare and edit with plain newlines.
    return {name: value.replace("\r\n", "\n") for name, value in values.items()}


def _merge_edit(
    original: str, submitted: dict[str, str], current: dict[str, str]
) -> tuple[dict[str, str], list[str]]:
    """Apply only what this person changed, and name fields someone else changed meanwhile.

    `original` is the form as it was first shown. Without it every field would be written
    back, silently undoing whatever others saved in between.
    """
    try:
        before = json.loads(original)
        valid = isinstance(before, dict) and all(
            isinstance(before.get(name), str) for name in submitted
        )
    except ValueError:
        valid = False
    if not valid:
        raise Invalid("This page is out of date. Reload it and try again.")
    edited = {name: value for name, value in submitted.items() if value != before[name]}
    conflicts = [
        name for name, value in edited.items() if current[name] not in (before[name], value)
    ]
    return {**current, **edited}, conflicts


def _ticket_detail(
    request: Request,
    session: Session,
    user: User,
    project: Project,
    ticket: Ticket,
    *,
    error: str | None = None,
    comment_error: str | None = None,
    status_code: int = status.HTTP_200_OK,
    page: bool = False,
    submitted_values: dict[str, str] | None = None,
    saved: bool = False,
) -> Response:
    comments, members = _ticket_comments(session, project, ticket, user)
    reference = ticket_reference(project, ticket)
    command = branch_command(project, ticket)
    development = ticket_development(session, ticket)
    sprints = session.exec(
        select(Sprint)
        .where(
            Sprint.project_id == project.id,
            Sprint.status.in_((SprintStatus.ACTIVE, SprintStatus.PLANNING)),
        )
        .order_by(Sprint.start_date)
    ).all()
    form_values = _form_values(ticket)
    original = json.dumps(form_values)
    if submitted_values is not None:
        form_values.update(submitted_values)
    return render(
        request,
        "ticket_detail.html" if page else "partials/ticket_detail.html",
        {
            "user": user,
            "project": project,
            "ticket": ticket,
            "ticket_reference": reference,
            "branch_command": command,
            "development_rows": development,
            "activity": timeline(session, ticket),
            "members": members,
            "comments": comments,
            "comment_error": comment_error,
            **_attachment_context(session, project, ticket, user),
            "sprints": sprints,
            "ticket_types": TicketType,
            "priorities": Priority,
            "columns": COLUMNS,
            "error": error,
            "description_editing": error is not None,
            "saved": saved,
            "form_values": form_values,
            "original": original,
            "active_tab": "board",
            "selected_sprint_id": ticket.sprint_id,
            "detail_drawer": not page,
        },
        status_code=status_code,
        session=session if page else None,
    )


@router.get("/projects/{slug}/tickets/{ticket_number}")
def ticket_detail(
    slug: str,
    ticket_number: int,
    request: Request,
    card: bool = False,
    saved: bool = False,
    project_and_member: tuple[Project, ProjectMember] = Depends(project_reader),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    project, _ = project_and_member
    ticket = _project_ticket(session, project, ticket_number)
    if card:
        return render(
            request,
            "partials/ticket_card.html",
            {
                "user": user,
                "project": project,
                "ticket": ticket,
                **card_context(session, [ticket]),
            },
        )
    return _ticket_detail(
        request,
        session,
        user,
        project,
        ticket,
        page=not request.headers.get("HX-Request"),
        saved=saved,
    )


@router.post(
    "/projects/{slug}/tickets/{ticket_number}/comments",
    dependencies=[Depends(verify_csrf)],
)
def create_ticket_comment_form(
    slug: str,
    ticket_number: int,
    request: Request,
    tasks: BackgroundTasks,
    body: str = Form(""),
    mention_ids: list[str] | None = _MENTION_IDS_FORM,
    project_and_member: tuple[Project, ProjectMember] = Depends(project_writer),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    project, _ = project_and_member
    ticket = _project_ticket(session, project, ticket_number)
    try:
        comments.add_comment(session, project, ticket, user, body, mention_ids or [], tasks)
    except HTTPException as exc:
        if request.headers.get("HX-Request") != "true":
            return _ticket_detail(
                request,
                session,
                user,
                project,
                ticket,
                page=True,
                comment_error=exc.detail,
                status_code=exc.status_code,
            )
        return _render_ticket_comments(
            request,
            session,
            user,
            project,
            ticket,
            error=exc.detail,
            status_code=exc.status_code,
        )
    if request.headers.get("HX-Request") == "true":
        return _render_ticket_comments(request, session, user, project, ticket)
    return RedirectResponse(
        f"/projects/{project.slug}/tickets/{ticket.ticket_number}#ticket-comments",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post(
    "/projects/{slug}/tickets/{ticket_number}/comments/{comment_id}/edit",
    dependencies=[Depends(verify_csrf)],
)
def edit_ticket_comment_form(
    slug: str,
    ticket_number: int,
    comment_id: str,
    request: Request,
    tasks: BackgroundTasks,
    body: str = Form(""),
    mention_ids: list[str] | None = _MENTION_IDS_FORM,
    project_and_member: tuple[Project, ProjectMember] = Depends(project_writer),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    project, _ = project_and_member
    ticket = _project_ticket(session, project, ticket_number)
    comment = comments.get_comment(session, ticket, comment_id)
    try:
        comments.edit_comment(
            session, project, ticket, comment, user, body, mention_ids or [], tasks
        )
    except HTTPException as exc:
        if exc.status_code == status.HTTP_403_FORBIDDEN:
            raise
        if request.headers.get("HX-Request") != "true":
            return _ticket_detail(
                request,
                session,
                user,
                project,
                ticket,
                page=True,
                comment_error=exc.detail,
                status_code=exc.status_code,
            )
        return _render_ticket_comments(
            request,
            session,
            user,
            project,
            ticket,
            error=exc.detail,
            status_code=exc.status_code,
        )
    if request.headers.get("HX-Request") == "true":
        return _render_ticket_comments(request, session, user, project, ticket)
    return RedirectResponse(
        f"/projects/{project.slug}/tickets/{ticket.ticket_number}#ticket-comments",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post(
    "/projects/{slug}/tickets/{ticket_number}/comments/{comment_id}/delete",
    dependencies=[Depends(verify_csrf)],
)
def delete_ticket_comment_form(
    slug: str,
    ticket_number: int,
    comment_id: str,
    request: Request,
    project_and_member: tuple[Project, ProjectMember] = Depends(project_writer),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    project, membership = project_and_member
    ticket = _project_ticket(session, project, ticket_number)
    comment = comments.get_comment(session, ticket, comment_id)
    comments.delete_comment(session, comment, user, membership.role)
    if request.headers.get("HX-Request") == "true":
        return _render_ticket_comments(request, session, user, project, ticket)
    return RedirectResponse(
        f"/projects/{project.slug}/tickets/{ticket.ticket_number}#ticket-comments",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post(
    "/projects/{slug}/tickets/{ticket_number}/attachments",
    dependencies=[Depends(verify_csrf)],
)
def upload_ticket_attachments(
    slug: str,
    ticket_number: int,
    request: Request,
    files: list[UploadFile] = _FILES_FORM,
    project_and_member: tuple[Project, ProjectMember] = Depends(project_writer),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    project, _ = project_and_member
    ticket = _project_ticket(session, project, ticket_number)
    uploads = (
        (
            upload.filename,
            upload.content_type,
            upload.file.read(attachments.ATTACHMENT_MAX_BYTES + 1),
        )
        for upload in files
    )
    try:
        attachments.attach_uploads(session, ticket, user.id, uploads)
    except HTTPException as exc:
        return _render_ticket_attachments(
            request, session, user, project, ticket, error=exc.detail, status_code=exc.status_code
        )
    return _render_ticket_attachments(request, session, user, project, ticket)


@router.get("/projects/{slug}/attachments/{attachment_id}")
def ticket_attachment_file(
    slug: str,
    attachment_id: str,
    project_and_member: tuple[Project, ProjectMember] = Depends(project_reader),
    session: Session = Depends(get_session),
) -> Response:
    project, _ = project_and_member
    row = session.get(TicketAttachment, attachment_id)
    if row is None or row.project_id != project.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Attachment not found")
    return attachments.file_response(row)


@router.post(
    "/projects/{slug}/tickets/{ticket_number}/attachments/{attachment_id}/delete",
    dependencies=[Depends(verify_csrf)],
)
def delete_ticket_attachment(
    slug: str,
    ticket_number: int,
    attachment_id: str,
    request: Request,
    project_and_member: tuple[Project, ProjectMember] = Depends(project_writer),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    project, membership = project_and_member
    ticket = _project_ticket(session, project, ticket_number)
    attachments.delete_attachment(session, ticket, attachment_id, user, membership.role)
    return _render_ticket_attachments(request, session, user, project, ticket)


@router.post("/projects/{slug}/tickets/{ticket_number}", dependencies=[Depends(verify_csrf)])
def update_ticket_form(
    slug: str,
    ticket_number: int,
    request: Request,
    tasks: BackgroundTasks,
    title: str = Form(""),
    description: str = Form(""),
    type: str = Form(""),
    priority: str = Form(""),
    story_points: str = Form(""),
    due_date: date | None = _DUE_DATE_FORM,
    assignee_id: str = Form(""),
    status_value: str = Form("", alias="status"),
    resolution_notes: str = Form(""),
    blocked_reason: str = Form(""),
    sprint_id: str = Form(""),
    original: str = Form(""),
    project_and_member: tuple[Project, ProjectMember] = Depends(project_writer),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    project, _ = project_and_member
    ticket = _project_ticket(session, project, ticket_number)
    is_hx = bool(request.headers.get("HX-Request"))
    submitted_values = {
        "title": title,
        "description": description,
        "type": type,
        "priority": priority,
        "story_points": story_points,
        "due_date": due_date.isoformat() if due_date else "",
        "assignee_id": assignee_id,
        "status": status_value,
        "resolution_notes": resolution_notes,
        "blocked_reason": blocked_reason,
        "sprint_id": sprint_id,
    }
    submitted_values = {
        name: value.replace("\r\n", "\n") for name, value in submitted_values.items()
    }
    # Nobody may save between comparing with the current ticket and writing over it.
    begin_write(session)
    session.refresh(ticket)
    current = _form_values(ticket)
    try:
        if original:
            submitted_values, conflicts = _merge_edit(original, submitted_values, current)
            if conflicts:
                names = ", ".join(_FIELD_LABELS[name] for name in conflicts)
                raise Invalid(
                    f"Someone else changed {names} while you were editing. Your version is "
                    "shown below and is not saved yet. Save again to replace theirs."
                )
        edits = {
            name: value or None
            for name, value in submitted_values.items()
            if value != current[name] and name != "status"
        }
        # Empty text is a value for these; for the rest it means "none".
        for name in {"title", "description", "type", "priority"} & edits.keys():
            edits[name] = submitted_values[name]
        if edits.get("story_points"):
            edits["story_points"] = int(edits["story_points"])
        changes = TicketUpdate(**edits).model_dump(exclude_unset=True)
        new_status = StatusUpdate(status=submitted_values["status"]).status
        update_ticket(session, ticket, project, actor=user, commit=False, **changes)
        ticket = set_status(session, ticket, new_status, project=project, tasks=tasks, actor=user)
    except (ValidationError, ValueError) as exc:
        error = (
            exc.errors()[0]["msg"]
            if isinstance(exc, ValidationError)
            else "points must be a number"
        )
        return _ticket_detail(
            request,
            session,
            user,
            project,
            ticket,
            error=error,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            page=not is_hx,
            submitted_values=submitted_values,
        )
    except HTTPException as exc:
        return _ticket_detail(
            request,
            session,
            user,
            project,
            ticket,
            error=exc.detail,
            status_code=exc.status_code,
            page=not is_hx,
            submitted_values=submitted_values,
        )
    if not is_hx:
        return RedirectResponse(
            f"/projects/{project.slug}/tickets/{ticket.ticket_number}?saved=true",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    response = _ticket_detail(request, session, user, project, ticket, saved=True)
    response.headers["HX-Refresh"] = "true"
    return response


@router.post(
    "/projects/{slug}/tickets/{ticket_number}/delete",
    dependencies=[Depends(verify_csrf)],
)
def delete_ticket_form(
    request: Request,
    ticket_number: int,
    access: tuple[Project, ProjectMember] = Depends(project_owner),
    session: Session = Depends(get_session),
) -> Response:
    project, _ = access
    ticket = _project_ticket(session, project, ticket_number)
    try:
        delete_ticket_record(session, ticket)
    except HTTPException as exc:
        return Response(str(exc.detail), status_code=exc.status_code, media_type="text/plain")
    if request.headers.get("HX-Request"):
        response = Response(status_code=status.HTTP_204_NO_CONTENT)
        response.headers["HX-Refresh"] = "true"
        return response
    return RedirectResponse(
        f"/projects/{project.slug}/backlog", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/projects/{slug}/tickets", dependencies=[Depends(verify_csrf)])
def create_ticket_form(
    request: Request,
    tasks: BackgroundTasks,
    title: str = Form(...),
    type: TicketType = _DEFAULT_TICKET_TYPE,
    description: str = Form(""),
    priority: Priority = _DEFAULT_PRIORITY,
    sprint_id: str | None = Form(None),
    due_date: date | None = _DUE_DATE_FORM,
    project_and_member: tuple[Project, ProjectMember] = Depends(project_writer),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    project, _ = project_and_member
    # create_ticket (app/services.py) is the same function the JSON route calls -- atomic
    # ticket-number allocation, title/description/story_points/meta limits (Ruling R24, since
    # this form bypasses any Pydantic schema), and the TICKET_CREATED notification all live
    # there exactly once.
    try:
        ticket = create_ticket(
            session,
            project,
            user,
            title=title,
            description=description,
            type=type,
            priority=priority,
            due_date=due_date,
            sprint_id=sprint_id,
            tasks=tasks,
        )
    except HTTPException as exc:
        # Not a page and not JSON: the modal's error slot renders whatever text comes back
        # (see partials/ticket_modal.html's htmx:after-request handler), so plain text is enough.
        return Response(str(exc.detail), status_code=exc.status_code, media_type="text/plain")
    # The board shows only sprint tickets, so land where the new ticket is visible.
    target = f"/projects/{project.slug}" + ("" if ticket.sprint_id else "/backlog")
    if request.headers.get("HX-Request"):
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/projects/{slug}/tickets/{ticket_number}/status", dependencies=[Depends(verify_csrf)])
def change_status_form(
    request: Request,
    ticket_number: int,
    tasks: BackgroundTasks,
    status_value: TicketStatus = _STATUS_FORM_FIELD,
    project_and_member: tuple[Project, ProjectMember] = Depends(project_writer),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    project, _ = project_and_member
    # Board renders human-readable ticket_number, not id -- the one place in the
    # product a ticket is addressed this way. Numbers are project-scoped, so the
    # lookup filters on project_id *and* ticket_number together: number alone
    # would resolve across projects.
    ticket = _project_ticket(session, project, ticket_number)
    # set_status (app/services.py) owns the transition rules -- completed_at,
    # resolution_notes preservation, idempotency, and the TICKET_DONE
    # notification -- shared with the JSON route (app/routers/api_tickets.py).
    ticket = set_status(session, ticket, status_value, project=project, tasks=tasks, actor=user)
    # Ruling R41: the card needs csrf_token to render its status control with a
    # working token, or the *next* status change on this page 403s.
    return render(
        request,
        "partials/ticket_card.html",
        {
            "user": user,
            "project": project,
            "ticket": ticket,
            "columns": COLUMNS,
            **card_context(session, [ticket]),
        },
    )
