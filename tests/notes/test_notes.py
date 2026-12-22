import pytest

from pai.config.models.web_search import NotesConfig
from pai.notes.handlers import build_notes_capabilities as _raw_build_notes_capabilities
from pai.notes.plugin import NOTES_CAPABILITIES, notes_plugin_info
from pai.notes.plugin import PLUGIN as _P_notes
from pai.notes.store import DatabaseNoteStore, FileNoteStore, NoteError, build_note_store


def build_notes_capabilities(*a, **k):
    """The family's capabilities as the app registers them (user-switched families are stamped on install)."""
    return _P_notes.stamped(_raw_build_notes_capabilities(*a, **k))


@pytest.fixture(params=["database", "files"])
def store(request, session_factory, tmp_path):
    if request.param == "database":
        return DatabaseNoteStore(session_factory, max_notes=3, max_chars=1000)
    return FileNoteStore(str(tmp_path), max_notes=3, max_chars=1000)


@pytest.mark.asyncio
async def test_crud_search_and_isolation(store):
    n = await store.create("u1", "Groceries", "milk and eggs", ["Home"])
    assert n["tags"] == ["home"]
    assert (await store.get("u1", n["id"]))["body"] == "milk and eggs"
    assert [x["id"] for x in await store.list("u1", query="EGGS")] == [n["id"]]
    assert await store.list("u1", tag="work") == []
    up = await store.update("u1", n["id"], {"body": "bread"})
    assert up["body"] == "bread" and up["title"] == "Groceries"
    with pytest.raises(NoteError):  # another user's note reads as not found
        await store.get("u2", n["id"])
    with pytest.raises(NoteError):
        await store.delete("u2", n["id"])
    await store.delete("u1", n["id"])
    with pytest.raises(NoteError):
        await store.get("u1", n["id"])


@pytest.mark.asyncio
async def test_quota(store):
    for i in range(3):
        await store.create("u1", f"n{i}", "", [])
    with pytest.raises(NoteError, match="limit"):
        await store.create("u1", "extra", "", [])
    await store.create("u2", "mine", "", [])  # the quota is per user


@pytest.mark.asyncio
async def test_file_store_rejects_path_tricks(tmp_path):
    s = FileNoteStore(str(tmp_path), max_notes=5, max_chars=100)
    for bad in ("../x", "..", "a/b", ""):
        with pytest.raises(NoteError):
            await s.get("u1", bad)
    await s.create("../../evil", "t", "b", [])
    assert not list(tmp_path.parent.glob("evil*")) and any(tmp_path.iterdir())


def test_storage_is_chosen_by_config(session_factory, tmp_path):
    assert isinstance(build_note_store(NotesConfig(), session_factory), DatabaseNoteStore)
    assert isinstance(
        build_note_store(NotesConfig(storage="files", files_dir=str(tmp_path)), session_factory), FileNoteStore
    )


@pytest.mark.asyncio
async def test_capabilities_are_gated_and_validated(session_factory):
    caps = {
        c.id: c
        for c in build_notes_capabilities(DatabaseNoteStore(session_factory, max_notes=5, max_chars=50), max_chars=50)
    }
    assert tuple(caps) == NOTES_CAPABILITIES and all(
        c.requires_user_enable and c.plugin_id == "notes" for c in caps.values()
    )
    info = notes_plugin_info()
    assert info.builtin and tuple(info.capabilities) == NOTES_CAPABILITIES
    assert caps["notes.delete"].requires_confirmation and not caps["notes.create"].requires_confirmation
    made = await caps["notes.create"].handler({"title": "t", "body": "b"}, user_id="u1")
    listed = await caps["notes.list"].handler({}, user_id="u1")
    assert listed["notes"][0]["id"] == made["id"] and "body" not in listed["notes"][0]
    with pytest.raises(NoteError):
        await caps["notes.create"].handler({"title": "", "body": "x"}, user_id="u1")
    with pytest.raises(NoteError, match="too long"):
        await caps["notes.create"].handler({"title": "t", "body": "x" * 51}, user_id="u1")


async def _caps(store):
    from pai.notes.handlers import build_notes_capabilities

    return {c.id: c.handler for c in build_notes_capabilities(store, max_chars=1000)}


@pytest.mark.asyncio
async def test_search_ranks_title_over_body_and_gives_snippets(store):
    h = await _caps(store)
    a = await h["notes.create"]({"title": "Trip", "body": "pack passport and a charger"}, user_id="u1")
    await h["notes.create"]({"title": "Misc", "body": "passport passport photo"}, user_id="u1")
    got = (await h["notes.search"]({"query": "trip passport"}, user_id="u1"))["results"]
    assert got[0]["id"] == a["id"] and "passport" in got[0]["snippet"]
    assert (await h["notes.search"]({"query": "zzz"}, user_id="u1"))["results"] == []
    assert (await h["notes.search"]({"query": "passport"}, user_id="u2"))["results"] == []


@pytest.mark.asyncio
async def test_tag_link_and_unlink_are_two_way_and_clean_up_on_delete(store):
    h = await _caps(store)
    a = await h["notes.create"]({"title": "A"}, user_id="u1")
    b = await h["notes.create"]({"title": "B"}, user_id="u1")
    assert (await h["notes.tag"]({"id": a["id"], "add": ["Work", "x"]}, user_id="u1"))["tags"] == ["work", "x"]
    assert (await h["notes.tag"]({"id": a["id"], "remove": ["x"]}, user_id="u1"))["tags"] == ["work"]
    await h["notes.link"]({"id": a["id"], "to": b["id"]}, user_id="u1")
    assert (await store.get("u1", b["id"]))["links"] == [a["id"]] and (await store.get("u1", a["id"]))["links"] == [
        b["id"]
    ]
    with pytest.raises(NoteError):
        await h["notes.link"]({"id": a["id"], "to": a["id"]}, user_id="u1")
    with pytest.raises(NoteError):  # another user's note reads as not found
        await h["notes.link"]({"id": a["id"], "to": b["id"]}, user_id="u2")
    await h["notes.link"]({"id": a["id"], "to": b["id"], "action": "unlink"}, user_id="u1")
    assert (await store.get("u1", b["id"]))["links"] == []
    await h["notes.link"]({"id": a["id"], "to": b["id"]}, user_id="u1")
    await h["notes.delete"]({"id": b["id"]}, user_id="u1")
    assert (await store.get("u1", a["id"]))["links"] == []


@pytest.mark.asyncio
async def test_organize_tags(store):
    h = await _caps(store)
    for t in (["a"], ["a", "b"], ["c"]):
        await h["notes.create"]({"title": "n", "tags": t}, user_id="u1")
    assert {x["tag"]: x["notes"] for x in (await h["notes.organize"]({}, user_id="u1"))["tags"]} == {
        "a": 2,
        "b": 1,
        "c": 1,
    }
    assert (await h["notes.organize"]({"action": "merge_tags", "tags": ["a", "b"], "to": "ab"}, user_id="u1"))[
        "notes_changed"
    ] == 2
    tags = {x["tag"]: x["notes"] for x in (await h["notes.organize"]({}, user_id="u1"))["tags"]}
    assert tags == {"ab": 2, "c": 1}
    await h["notes.organize"]({"action": "delete_tag", "tag": "c"}, user_id="u1")
    with pytest.raises(NoteError):
        await h["notes.organize"]({"action": "rename_tag", "tag": "ab"}, user_id="u1")


@pytest.mark.asyncio
async def test_export_formats_and_scope(store):
    import json

    h = await _caps(store)
    a = await h["notes.create"]({"title": "One", "body": "first", "tags": ["x"]}, user_id="u1")
    await h["notes.create"]({"title": "Two", "body": "second"}, user_id="u1")
    await h["notes.create"]({"title": "Other", "body": "private"}, user_id="u2")
    md = await h["notes.export"]({}, user_id="u1")
    assert (
        md["count"] == 2
        and "# One" in md["content"]
        and "private" not in md["content"]
        and md["filename"] == "notes.md"
    )
    only = await h["notes.export"]({"tag": "x", "format": "json"}, user_id="u1")
    assert [n["id"] for n in json.loads(only["content"])] == [a["id"]]
    with pytest.raises(NoteError):
        await h["notes.export"]({"format": "pdf"}, user_id="u1")
    with pytest.raises(NoteError):
        await h["notes.export"]({"ids": [a["id"]]}, user_id="u2")


def test_new_capabilities_that_change_many_notes_ask_first():
    from pai.notes.handlers import build_notes_capabilities

    caps = {c.id: c for c in build_notes_capabilities(object())}
    assert caps["notes.organize"].requires_confirmation and caps["notes.delete"].requires_confirmation
    assert not caps["notes.search"].requires_confirmation and not caps["notes.export"].requires_confirmation


@pytest.mark.asyncio
async def test_every_notes_capability_returns_what_its_declared_output_says(store):
    """Output shapes are promises the planner relies on: run each handler for real and validate its result."""
    import jsonschema

    caps = {c.id: c for c in build_notes_capabilities(store, max_chars=1000)}

    async def run(cap_id, params):
        out = await caps[cap_id].handler(params, user_id="u1")
        jsonschema.validate(out, caps[cap_id].output)
        return out

    a = await run("notes.create", {"title": "Trip", "body": "pack passport", "tags": ["travel"]})
    b = await run("notes.create", {"title": "Misc", "body": "passport photo"})
    await run("notes.get", {"id": a["id"]})
    await run("notes.update", {"id": a["id"], "body": "pack passport and charger"})
    await run("notes.list", {})
    await run("notes.search", {"query": "passport"})
    await run("notes.tag", {"id": a["id"], "add": ["x"]})
    await run("notes.link", {"id": a["id"], "to": b["id"]})
    await run("notes.organize", {"action": "list_tags"})
    await run("notes.organize", {"action": "rename_tag", "tag": "x", "to": "y"})
    await run("notes.export", {})
    await run("notes.delete", {"id": b["id"]})


@pytest.mark.asyncio
async def test_a_note_is_found_by_title_when_the_planner_has_no_id(store):
    h = await _caps(store)
    a = await h["notes.create"]({"title": "Shopping list", "body": "milk"}, user_id="u1")
    await h["notes.create"]({"title": "Ideas"}, user_id="u1")
    assert (await h["notes.get"]({"id": "shopping_list"}, user_id="u1"))["id"] == a["id"]
    assert (await h["notes.update"]({"id": "Shopping List", "body": "bread"}, user_id="u1"))["body"] == "bread"
    assert (await h["notes.tag"]({"id": "shopping list", "add": ["home"]}, user_id="u1"))["tags"] == ["home"]
    assert await h["notes.delete"]({"id": "shopping_list"}, user_id="u1") == {"deleted": a["id"]}
    with pytest.raises(NoteError, match="not found"):
        await h["notes.get"]({"id": "shopping_list"}, user_id="u1")


@pytest.mark.asyncio
async def test_two_notes_with_one_title_delete_nothing_and_another_users_note_never_matches(store):
    h = await _caps(store)
    a = await h["notes.create"]({"title": "Todo"}, user_id="u1")
    await h["notes.create"]({"title": "todo"}, user_id="u1")
    with pytest.raises(NoteError, match="More than one"):
        await h["notes.delete"]({"id": "todo"}, user_id="u1")
    assert (await store.get("u1", a["id"]))["title"] == "Todo"
    with pytest.raises(NoteError, match="not found"):
        await h["notes.delete"]({"id": "todo"}, user_id="u2")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["db", "files"])
async def test_the_store_itself_enforces_the_note_size(kind, session_factory, tmp_path):
    """ISS-0075: an oversized body or title is refused by the store, not only by the capability."""
    if kind == "db":
        store = DatabaseNoteStore(session_factory, max_notes=3, max_chars=1000)
    else:
        store = FileNoteStore(str(tmp_path), max_notes=3, max_chars=1000)
    with pytest.raises(NoteError, match="too long"):
        await store.create("u1", "t", "x" * 1001, [])
    note = await store.create("u1", "t", "x" * 1000, [])
    with pytest.raises(NoteError, match="too long"):
        await store.update("u1", note["id"], {"body": "y" * 1001})
    assert (await store.get("u1", note["id"]))["body"] == "x" * 1000
