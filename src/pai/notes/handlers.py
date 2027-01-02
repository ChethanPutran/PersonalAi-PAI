"""The capabilities of the built-in ``notes`` plugin: handlers and schemas (declared in ``pai.notes.plugin``)."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from pai.common.extent import COUNTED, counted
from pai.common.ref_match import AmbiguousRef, resolve_ref
from pai.orchestration.builtin_capabilities import BuiltinCapability

from .store import NoteError, NoteStore

_S: dict[str, Any] = {"type": "string"}
_STRINGS: dict[str, Any] = {"type": "array", "items": _S}
_NOTE: dict[str, Any] = {
    "type": "object",
    "properties": {
        "id": _S,
        "title": _S,
        "body": _S,
        "tags": _STRINGS,
        "links": _STRINGS,
        "created_at": _S,
        "updated_at": _S,
    },
    "additionalProperties": True,
}
_BRIEF: dict[str, Any] = {
    "type": "object",
    "properties": {"id": _S, "title": _S, "tags": _STRINGS, "updated_at": _S, "preview": _S},
    "additionalProperties": True,
}
#: what each handler returns (checked against the real handlers in tests/notes/test_notes.py)
OUTPUTS: dict[str, Any] = {
    "notes.create": _NOTE,
    "notes.get": _NOTE,
    "notes.update": _NOTE,
    "notes.list": {"type": "object", "properties": {**COUNTED, "notes": {"type": "array", "items": _BRIEF}}},
    "notes.delete": {"type": "object", "properties": {"deleted": _S}},
    "notes.search": {
        "type": "object",
        "properties": {
            **COUNTED,
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {**_BRIEF["properties"], "score": {"type": "number"}, "snippet": _S},
                    "additionalProperties": True,
                },
            }
        },
    },
    "notes.tag": {"type": "object", "properties": {"id": _S, "tags": _STRINGS}},
    "notes.link": {"type": "object", "properties": {"id": _S, "to": _S, "action": _S}},
    # list_tags returns `tags`; the other actions return `action` and `notes_changed`
    "notes.organize": {
        "type": "object",
        "properties": {
            "tags": {
                "type": "array",
                "items": {"type": "object", "properties": {"tag": _S, "notes": {"type": "integer"}}},
            },
            "action": _S,
            "notes_changed": {"type": "integer"},
        },
    },
    "notes.export": {
        "type": "object",
        "properties": {
            "format": _S,
            "filename": _S,
            "count": {"type": "integer"},
            "content": _S,
            "truncated": {"type": "boolean"},
        },
    },
}

MAX_LINKS = 50
#: The most one call of ``notes.list`` and ``notes.search`` returns.
MAX_SHOWN = 200
_ALL = 100_000
MAX_EXPORT_CHARS = 200_000


def _tagset(v: Any) -> list[str]:
    return [str(t).strip().lower()[:40] for t in (v or []) if str(t or "").strip()]


def _text(v: Any, name: str, limit: int, required: bool = False) -> str:
    s = str(v if v is not None else "").strip()
    if required and not s:
        raise NoteError(f"A note needs a {name}.")
    if len(s) > limit:
        raise NoteError(f"The {name} is too long (limit {limit} characters).")
    return s


def build_notes_capabilities(store: NoteStore, *, max_chars: int = 20_000) -> list[BuiltinCapability]:
    def brief(n: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": n["id"],
            "title": n["title"],
            "tags": n["tags"],
            "updated_at": n["updated_at"],
            "preview": n["body"][:200],
        }

    async def _ref(user_id: str, ref: Any) -> str:
        """A note's id from its id or its title (the planner cannot know the generated id)."""
        text = str(ref or "")
        try:
            await store.get(user_id, text)
            return text
        except NoteError:
            pass
        try:
            hit = resolve_ref(
                text,
                await store.list(user_id, limit=_ALL),
                id_of=lambda n: n["id"],
                name_of=lambda n: n["title"],
                noun="note",
            )
        except AmbiguousRef as exc:
            raise NoteError(str(exc)) from exc
        if hit is None:
            raise NoteError("Note not found.")
        return str(hit["id"])

    async def _create(p: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        return await store.create(
            user_id,
            _text(p.get("title"), "title", 200, True),
            _text(p.get("body"), "body", max_chars),
            p.get("tags") or [],
        )

    async def _list(p: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        limit = max(1, min(int(p.get("limit") or 20), MAX_SHOWN))
        found = await store.list(
            user_id, query=str(p.get("query") or "").strip(), tag=str(p.get("tag") or "").strip(), limit=_ALL
        )
        shown = [brief(n) for n in found[:limit]]
        return {**counted(len(shown), len(found)), "notes": shown}

    async def _get(p: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        return await store.get(user_id, await _ref(user_id, p.get("id")))

    async def _update(p: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        f: dict[str, Any] = {}
        if "title" in p:
            f["title"] = _text(p["title"], "title", 200, True)
        if "body" in p:
            f["body"] = _text(p["body"], "body", max_chars)
        if "tags" in p:
            f["tags"] = p["tags"] or []
        if not f:
            raise NoteError("Nothing to change: give a title, body or tags.")
        return await store.update(user_id, await _ref(user_id, p.get("id")), f)

    async def _delete(p: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        nid = await _ref(user_id, p.get("id"))
        links = (await store.get(user_id, nid)).get("links", [])
        await store.delete(user_id, nid)
        for other in links:  # drop the now dangling links on the other side
            try:
                o = await store.get(user_id, other)
                await store.update(user_id, other, {"links": [x for x in o.get("links", []) if x != nid]})
            except NoteError:
                pass
        return {"deleted": nid}

    async def _everything(user_id: str) -> list[dict[str, Any]]:
        return await store.list(user_id, limit=_ALL)

    def _snippet(body: str, tokens: list[str]) -> str:
        low = body.lower()
        pos = min((i for i in (low.find(t) for t in tokens) if i >= 0), default=0)
        start = max(0, pos - 60)
        return ("..." if start else "") + body[start : start + 200].replace("\n", " ")

    async def _search(p: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        q = str(p.get("query") or "").strip().lower()
        if not q:
            raise NoteError("A search needs a query.")
        tokens = [t for t in re.split(r"\s+", q) if t][:8]
        scored = []
        for n in await _everything(user_id):
            title, body, tags = n["title"].lower(), n["body"].lower(), " ".join(n["tags"])
            score = sum(3 * (t in title) + 2 * (t in tags) + min(body.count(t), 5) for t in tokens)
            if score:
                scored.append((score, n))
        scored.sort(key=lambda x: x[1]["updated_at"], reverse=True)  # newest first ...
        scored.sort(key=lambda x: -x[0])  # ... then best score first (stable)
        limit = max(1, min(int(p.get("limit") or 10), MAX_SHOWN))
        return {
            **counted(min(limit, len(scored)), len(scored)),
            "results": [{**brief(n), "score": sc, "snippet": _snippet(n["body"], tokens)} for sc, n in scored[:limit]]
        }

    async def _tag(p: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        nid = await _ref(user_id, p.get("id"))
        add, remove = _tagset(p.get("add")), _tagset(p.get("remove"))
        if not add and not remove:
            raise NoteError("Nothing to change: give tags to add or remove.")
        n = await store.get(user_id, nid)
        tags = [t for t in n["tags"] if t not in remove] + [t for t in add if t not in n["tags"]]
        return {"id": nid, "tags": (await store.update(user_id, nid, {"tags": tags}))["tags"]}

    async def _link(p: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        a, b = await _ref(user_id, p.get("id")), await _ref(user_id, p.get("to"))
        action = str(p.get("action") or "link")
        if action not in ("link", "unlink"):
            raise NoteError("action must be 'link' or 'unlink'.")
        if a == b:
            raise NoteError("A note cannot be linked to itself.")
        na, nb = await store.get(user_id, a), await store.get(user_id, b)  # both must exist and be the user's own
        for src, dst, note in ((a, b, na), (b, a, nb)):
            links = [x for x in note.get("links", []) if x != dst]
            if action == "link":
                if len(links) >= MAX_LINKS:
                    raise NoteError(f"A note can have at most {MAX_LINKS} links.")
                links.append(dst)
            await store.update(user_id, src, {"links": links})
        return {"id": a, "to": b, "action": action}

    async def _organize(p: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        action = str(p.get("action") or "list_tags")
        notes = await _everything(user_id)
        counts: dict[str, int] = {}
        for n in notes:
            for t in n["tags"]:
                counts[t] = counts.get(t, 0) + 1
        if action == "list_tags":
            return {"tags": [{"tag": t, "notes": c} for t, c in sorted(counts.items(), key=lambda x: (-x[1], x[0]))]}
        if action not in ("rename_tag", "merge_tags", "delete_tag"):
            raise NoteError("action must be list_tags, rename_tag, merge_tags or delete_tag.")
        src = _tagset(p.get("tags") or [p.get("tag")])
        dest = _tagset([p.get("to")])
        if not src or (action != "delete_tag" and len(dest) != 1):
            raise NoteError("Give the tag(s) to change and, except for delete_tag, the new tag in `to`.")
        changed = 0
        for n in notes:
            if not set(n["tags"]) & set(src):
                continue
            tags = [t for t in n["tags"] if t not in src]
            if action != "delete_tag" and dest[0] not in tags:
                tags.append(dest[0])
            await store.update(user_id, n["id"], {"tags": tags})
            changed += 1
        return {"action": action, "notes_changed": changed}

    async def _export(p: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        fmt = str(p.get("format") or "markdown")
        if fmt not in ("markdown", "json"):
            raise NoteError("format must be markdown or json.")
        ids, tag = p.get("ids"), str(p.get("tag") or "").strip()
        if ids:
            notes = [await store.get(user_id, str(i)) for i in list(ids)[:200]]
        else:
            notes = await store.list(user_id, tag=tag, limit=_ALL)
        if fmt == "json":
            content = json.dumps(notes, ensure_ascii=False, indent=1)
        else:
            content = "\n\n---\n\n".join(
                f"# {n['title']}\n\n" + (f"Tags: {', '.join(n['tags'])}\n\n" if n["tags"] else "") + n["body"]
                for n in notes
            )
        truncated = len(content) > MAX_EXPORT_CHARS
        return {
            "format": fmt,
            "filename": "notes." + ("json" if fmt == "json" else "md"),
            "count": len(notes),
            "content": content[:MAX_EXPORT_CHARS],
            "truncated": truncated,
        }

    def obj(props: dict[str, Any], req: Iterable[str] = ()) -> dict[str, Any]:
        return {"type": "object", "properties": props, "required": list(req)}

    nid = {"type": "string", "description": "Note id from notes.list, or the note's exact title."}
    title = {"type": "string", "description": "The note's title, at most 200 characters."}
    body = {"type": "string", "description": "The note's text (plain or Markdown), up to the server's per-note limit."}
    tags = {
        "type": "array",
        "items": {"type": "string"},
        "description": "Tags, stored lower case (each cut to 40 characters, at most 20 kept).",
    }
    caps = [
        BuiltinCapability(
            "notes.create",
            "Save text as a NOTE in the user's own notes (title, body, optional tags). Use it whenever the goal says to save, "
            'write, put or keep something "in a note" or "as a note called X": the title is the name given, the body '
            "is the text. A note is not a file: never use files.write or document.create for it.",
            obj({"title": title, "body": body, "tags": tags}, ["title"]),
            _create,
        ),
        BuiltinCapability(
            "notes.list",
            "List or search the user's notes (newest first). `query` matches title, text and tags.",
            obj(
                {
                    "query": {
                        "type": "string",
                        "description": "Only notes whose title, text or a tag contains this (case ignored).",
                    },
                    "tag": {"type": "string", "description": "Only notes carrying exactly this tag."},
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": MAX_SHOWN,
                        "description": f"Most notes to return (1 to {MAX_SHOWN}, default 20); `total` says how many there are.",
                    },
                }
            ),
            _list,
        ),
        BuiltinCapability(
            "notes.get",
            "Read one of the user's notes in full (by id or exact title): title, body, tags, linked note ids and "
            "the creation and last-change times.",
            obj({"id": nid}, ["id"]),
            _get,
        ),
        BuiltinCapability(
            "notes.update",
            "Change the title, text and/or tags of one note (by id or exact title). Only the fields given change; "
            "a given field REPLACES the old value. Returns the whole note.",
            obj({"id": nid, "title": title, "body": body, "tags": tags}, ["id"]),
            _update,
        ),
        BuiltinCapability(
            "notes.delete",
            "Delete one of the user's notes for good (by id or exact title) and drop the links other notes had to "
            "it. Cannot be undone; the user is asked first.",
            obj({"id": nid}, ["id"]),
            _delete,
            requires_confirmation=True,
            confirmation_reason="This permanently deletes your note.",
        ),
        BuiltinCapability(
            "notes.search",
            "Search the user's notes by words (ranked: title, tags, then text) and return snippets.",
            obj(
                {
                    "query": {
                        "type": "string",
                        "description": "Words to look for (the first 8 count; case ignored).",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": MAX_SHOWN,
                        "description": f"Most results to return, best score first (1 to {MAX_SHOWN}, default 10).",
                    },
                },
                ["query"],
            ),
            _search,
        ),
        BuiltinCapability(
            "notes.tag",
            "Add and/or remove tags on one note (by id or exact title), keeping its other tags; tags are lower case. "
            "Returns the note's id and its tags afterwards.",
            obj(
                {
                    "id": nid,
                    "add": {"type": "array", "items": {"type": "string"}, "description": "Tags to add."},
                    "remove": {"type": "array", "items": {"type": "string"}, "description": "Tags to take off."},
                },
                ["id"],
            ),
            _tag,
        ),
        BuiltinCapability(
            "notes.link",
            "Link two of the user's related notes both ways, or remove that link. A note cannot link to itself and "
            "has at most 50 links.",
            obj(
                {
                    "id": nid,
                    "to": {"type": "string", "description": "Id of the other note."},
                    "action": {
                        "type": "string",
                        "enum": ["link", "unlink"],
                        "default": "link",
                        "description": "'link' (default) adds the two-way link, 'unlink' removes it.",
                    },
                },
                ["id", "to"],
            ),
            _link,
        ),
        BuiltinCapability(
            "notes.organize",
            "Tidy tags across all notes: list_tags (with counts), rename_tag, merge_tags or delete_tag.",
            obj(
                {
                    "action": {
                        "type": "string",
                        "enum": ["list_tags", "rename_tag", "merge_tags", "delete_tag"],
                        "description": "What to do; list_tags (the default) changes nothing.",
                    },
                    "tag": {"type": "string", "description": "The one tag to rename or delete (or use 'tags')."},
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "The tags to merge into 'to' (or to rename/delete); wins over 'tag'.",
                    },
                    "to": {"type": "string", "description": "The new tag (rename_tag, merge_tags)."},
                }
            ),
            _organize,
            requires_confirmation=True,
            confirmation_reason="This changes the tags on many of your notes.",
        ),
        BuiltinCapability(
            "notes.export",
            "Export notes (chosen ids, one tag, or all) as Markdown or JSON text.",
            obj(
                {
                    "ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Note ids to export (at most 200); omit to export by tag or all notes.",
                    },
                    "tag": {"type": "string", "description": "Export only the notes with this tag (when no ids)."},
                    "format": {
                        "type": "string",
                        "enum": ["markdown", "json"],
                        "default": "markdown",
                        "description": "markdown (default) or json. The text is cut at 200,000 characters.",
                    },
                }
            ),
            _export,
        ),
    ]
    return [replace(c, output=OUTPUTS[c.id]) for c in caps]
