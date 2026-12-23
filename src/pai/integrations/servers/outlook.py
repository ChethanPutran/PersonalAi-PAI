"""An MCP server for Outlook mail and calendar over Microsoft Graph: Microsoft's own needs a Copilot licence.

Facts of the API used here (its reference, read 2026-12-23): a search cannot be combined with a filter or an order; a
reply takes a text or a comment, not both; deleting a meeting one organised sends its guests a cancellation.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx2
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from starlette.applications import Starlette

from pai.integrations.servers.graph import GraphApi, MicrosoftSignIn, count, part, path_id
from pai.integrations.servers.signed_in import as_app, signed_in_server

HOSTS = {MicrosoftSignIn.PERSONAL: "outlook.pai.invalid", MicrosoftSignIn.WORK: "outlook-work.pai.invalid"}
MAX_MAILS = 50
MAX_EVENTS = 100
_AS_TEXT = 'outlook.body-content-type="text"'
_MAIL_FIELDS = "id,subject,from,toRecipients,receivedDateTime,isRead,hasAttachments,bodyPreview"
_EVENT_FIELDS = "id,subject,start,end,isAllDay,location,organizer,showAs,responseStatus"
_ADDRESS = re.compile(r"[^@\s,;<>\"]+@[^@\s,;<>\"]+")
_ANSWERS = {"accepted": "accept", "declined": "decline", "tentative": "tentativelyAccept"}


def _people(addresses: list[str] | None) -> list[dict[str, Any]]:
    for address in addresses or []:
        if not _ADDRESS.fullmatch(address):
            raise ToolError(f"{address[:80]} is not a mail address.")
    return [{"emailAddress": {"address": address}} for address in addresses or []]


def _person(entry: dict[str, Any]) -> str:
    who = part(entry, "emailAddress")
    name, address = who.get("name"), who.get("address")
    return f"{name} <{address}>" if name and address and name != address else str(address or name or "")


def _persons(item: dict[str, Any], field: str) -> list[str]:
    found = item.get(field)
    return [_person(entry) for entry in found if isinstance(entry, dict)] if isinstance(found, list) else []


def _text(body: str) -> dict[str, str]:
    return {"contentType": "text", "content": body}


def _mail(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "message_id": item.get("id"),
        "subject": item.get("subject"),
        "sender": _person(part(item, "from")),
        "to": _persons(item, "toRecipients"),
        "received": item.get("receivedDateTime"),
        "unread": item.get("isRead") is False,
        "has_attachments": bool(item.get("hasAttachments")),
        "preview": item.get("bodyPreview"),
    }


def _new_mail(to: list[str], subject: str, body: str, cc: list[str] | None, bcc: list[str] | None) -> dict[str, Any]:
    if not to:
        raise ToolError("A mail needs somebody it goes to.")
    return {
        "subject": subject,
        "body": _text(body),
        "toRecipients": _people(to),
        "ccRecipients": _people(cc),
        "bccRecipients": _people(bcc),
    }


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as err:
        raise ToolError(f"{name[:60]} is not a time zone. Use a name such as Europe/Zurich.") from err


def _moment(value: str, zone: ZoneInfo) -> datetime:
    """A time in the user's zone, whether or not it was written with an offset."""
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as err:
        raise ToolError(f"{value[:40]} is not a time. Write it like 2026-04-30T10:00:00.") from err
    return moment.astimezone(zone) if moment.tzinfo else moment.replace(tzinfo=zone)


def _when(start: str, end: str, time_zone: str, *, all_day: bool = False) -> dict[str, Any]:
    zone = _zone(time_zone)
    first, last = _moment(start, zone), _moment(end, zone)
    if all_day:
        first, last = (moment.replace(hour=0, minute=0, second=0, microsecond=0) for moment in (first, last))
    if last <= first:
        raise ToolError("The end has to be after the start.")
    times = ({"dateTime": moment.replace(tzinfo=None).isoformat(), "timeZone": time_zone} for moment in (first, last))
    return dict(zip(("start", "end"), times, strict=True))


def _event(item: dict[str, Any]) -> dict[str, Any]:
    start, end = part(item, "start"), part(item, "end")
    return {
        "event_id": item.get("id"),
        "title": item.get("subject"),
        "start": start.get("dateTime"),
        "end": end.get("dateTime"),
        "time_zone": start.get("timeZone"),
        "all_day": bool(item.get("isAllDay")),
        "location": part(item, "location").get("displayName"),
        "organizer": _person(part(item, "organizer")),
        "shown_as": item.get("showAs"),
        "my_answer": part(item, "responseStatus").get("response"),
    }


def _add_mail_tools(server: MCPServer, api: GraphApi) -> None:
    @server.tool()
    async def search_mail(query: str = "", unread_only: bool = False, limit: int = 20) -> dict[str, Any]:
        wanted = count(limit, MAX_MAILS)
        if not query.strip():
            # What is ordered by has to be filtered by as well, or Microsoft refuses the request.
            unread = " and isRead eq false" if unread_only else ""
            items = await api.items(
                "/mailFolders/inbox/messages",
                select=_MAIL_FIELDS,
                top=wanted,
                filter=f"receivedDateTime ge 1970-01-01T00:00:00Z{unread}",
                orderby="receivedDateTime desc",
            )
            return {"mails": [_mail(item) for item in items]}
        words = query.replace("\\", " ").replace('"', " ").strip()
        most = MAX_MAILS if unread_only else wanted
        items = await api.items("/messages", select=_MAIL_FIELDS, top=most, search=f'"{words}"')
        mails = [_mail(item) for item in items]
        return {"mails": [mail for mail in mails if mail["unread"] or not unread_only][:wanted]}

    @server.tool()
    async def get_mail(message_id: str) -> dict[str, Any]:
        fields = f"{_MAIL_FIELDS},ccRecipients,body"
        item = await api.get(f"/messages/{path_id(message_id)}", prefer=_AS_TEXT, select=fields)
        mail = {**_mail(item), "cc": _persons(item, "ccRecipients"), "text": part(item, "body").get("content")}
        del mail["preview"]
        if mail["has_attachments"]:
            files = await api.items(f"/messages/{path_id(message_id)}/attachments", select="name,size")
            mail["attachments"] = [{"name": file.get("name"), "size": file.get("size")} for file in files]
        return mail

    @server.tool()
    async def create_draft(
        to: list[str], subject: str, body: str, cc: list[str] | None = None, bcc: list[str] | None = None
    ) -> dict[str, Any]:
        made = await api.post("/messages", _new_mail(to, subject, body, cc, bcc))
        return {"draft_id": made.get("id"), "subject": subject, "sent": False}

    @server.tool()
    async def draft_reply(message_id: str, body: str) -> dict[str, Any]:
        path = f"/messages/{path_id(message_id)}/createReply"
        made = await api.post(path, {"message": {"body": _text(body)}})
        return {"draft_id": made.get("id"), "subject": made.get("subject"), "sent": False}

    @server.tool()
    async def send_mail(
        to: list[str], subject: str, body: str, cc: list[str] | None = None, bcc: list[str] | None = None
    ) -> dict[str, Any]:
        await api.post("/sendMail", {"message": _new_mail(to, subject, body, cc, bcc), "saveToSentItems": True})
        return {"sent": True, "to": to, "subject": subject}

    @server.tool()
    async def reply(message_id: str, body: str) -> dict[str, Any]:
        await api.post(f"/messages/{path_id(message_id)}/reply", {"message": {"body": _text(body)}})
        return {"sent": True}

    @server.tool()
    async def forward(message_id: str, to: list[str], comment: str = "") -> dict[str, Any]:
        if not to:
            raise ToolError("A mail needs somebody it goes to.")
        # Only a comment keeps the forwarded text. One line, because Microsoft does not say how it treats several.
        content = {"comment": " ".join(comment.split()), "toRecipients": _people(to)}
        await api.post(f"/messages/{path_id(message_id)}/forward", content)
        return {"sent": True, "to": to}

    @server.tool()
    async def trash_mail(message_id: str) -> dict[str, Any]:
        moved = await api.post(f"/messages/{path_id(message_id)}/move", {"destinationId": "deleteditems"})
        return {"moved_to_deleted_items": True, "subject": moved.get("subject")}


def _add_calendar_tools(server: MCPServer, api: GraphApi) -> None:
    @server.tool()
    async def list_events(
        time_zone: str, start: str = "", end: str = "", words: str = "", limit: int = 50
    ) -> dict[str, Any]:
        zone = _zone(time_zone)
        first = _moment(start, zone) if start else datetime.now(zone)
        last = _moment(end, zone) if end else first + timedelta(days=7)
        items = await api.items(
            "/calendarView",
            prefer=f'outlook.timezone="{time_zone}"',
            startDateTime=first.isoformat(timespec="seconds"),
            endDateTime=last.isoformat(timespec="seconds"),
            select=_EVENT_FIELDS,
            orderby="start/dateTime",
            top=MAX_EVENTS if words else count(limit, MAX_EVENTS),
        )
        events = [_event(item) for item in items if words.lower() in str(item.get("subject") or "").lower()]
        return {"events": events[: count(limit, MAX_EVENTS)]}

    @server.tool()
    async def get_event(event_id: str, time_zone: str = "UTC") -> dict[str, Any]:
        prefer = f'{_AS_TEXT}, outlook.timezone="{_zone(time_zone).key}"'
        fields = f"{_EVENT_FIELDS},attendees,body,webLink"
        item = await api.get(f"/events/{path_id(event_id)}", prefer=prefer, select=fields)
        text = part(item, "body").get("content")
        return {**_event(item), "guests": _persons(item, "attendees"), "text": text, "url": item.get("webLink")}

    async def add(
        title: str, when: dict[str, Any], location: str, text: str, *, all_day: bool, guests: list[str]
    ) -> dict[str, Any]:
        event = {"subject": title, "body": _text(text), "location": {"displayName": location}, "isAllDay": all_day}
        attendees = [{**person, "type": "required"} for person in _people(guests)]
        return _event(await api.post("/events", {**event, **when, "attendees": attendees}))

    @server.tool()
    async def create_event(
        title: str,
        start: str,
        end: str,
        time_zone: str,
        all_day: bool = False,
        location: str = "",
        text: str = "",
    ) -> dict[str, Any]:
        when = _when(start, end, time_zone, all_day=all_day)
        return await add(title, when, location, text, all_day=all_day, guests=[])

    @server.tool()
    async def create_event_with_guests(
        title: str, start: str, end: str, time_zone: str, guests: list[str], location: str = "", text: str = ""
    ) -> dict[str, Any]:
        if not guests:
            raise ToolError("Say whom to invite, or use create_event.")
        return await add(title, _when(start, end, time_zone), location, text, all_day=False, guests=guests)

    @server.tool()
    async def update_event(
        event_id: str, title: str = "", start: str = "", end: str = "", time_zone: str = "", location: str = ""
    ) -> dict[str, Any]:
        change: dict[str, Any] = {}
        if title:
            change["subject"] = title
        if location:
            change["location"] = {"displayName": location}
        if start or end:
            if not (start and end and time_zone):
                raise ToolError("To move an event, give its new start, its new end and the time zone.")
            change.update(_when(start, end, time_zone))
        if not change:
            raise ToolError("Say what to change.")
        return _event(await api.patch(f"/events/{path_id(event_id)}", change))

    @server.tool()
    async def respond_to_event(
        event_id: str, answer: Literal["accepted", "declined", "tentative"], comment: str = ""
    ) -> dict[str, Any]:
        path = f"/events/{path_id(event_id)}/{_ANSWERS[answer]}"
        await api.post(path, {"comment": comment, "sendResponse": True})
        return {"answered": answer}

    @server.tool()
    async def delete_event(event_id: str) -> dict[str, Any]:
        await api.delete(f"/events/{path_id(event_id)}")
        return {"deleted": True}


def build_app(sign_in: MicrosoftSignIn, transport: httpx2.AsyncBaseTransport | None = None) -> Starlette:
    """The server for one kind of account. PAI's words for its tools are in ``connectors/outlook.yaml``."""
    api = GraphApi(transport)
    server = signed_in_server("outlook", HOSTS[sign_in], sign_in)

    @server.tool()
    async def get_account() -> dict[str, Any]:
        me = await api.get("", select="displayName,mail,userPrincipalName")
        return {"name": me.get("displayName"), "address": me.get("mail") or me.get("userPrincipalName")}

    _add_mail_tools(server, api)
    _add_calendar_tools(server, api)
    return as_app(server, HOSTS[sign_in])
