"""The connector files: the shipped ones follow the rules, and a broken one is refused with its name."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from pai.common.enums.integrations import AuthKind, SignInClient, ToolEffect
from pai.integrations.capabilities import service_manifest
from pai.integrations.catalog import ConnectorFileError, load_connectors
from pai.integrations.client import ServerTool
from pai.integrations.tools import offered_tools
from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.plugins.manifest_install import load_manifest_file

SHIPPED = Path(__file__).parents[2] / "connectors"
GOOD = {
    "id": "demo",
    "name": "Demo",
    "description": "A service that exists only in this test.",
    "auth": "none",
    "url": "https://demo.example/mcp",
    "tools": {
        "send": {
            "effect": "outward",
            "description": "Send a message to one person, who sees it at once and can answer it.",
            "parameters": {"to": "Address of the person."},
            "literal": ["to"],
        }
    },
}


def write(folder: Path, name: str = "demo.yaml", **change: object) -> Path:
    (folder / name).write_text(yaml.safe_dump({**GOOD, **change}), encoding="utf-8")
    return folder


#: What the real servers answered on 2026-12-23, their types only.
RECORDED = Path(__file__).parent / "recorded"
OUTLOOKS = ("outlook", "outlook_work")
ONEDRIVES = ("onedrive", "onedrive_work")
#: Every shipped tool that changes something. A new one is added here on purpose.
CHANGES = {
    "youtube.create_playlist",
    "youtube.add_to_playlist",
    "notion.create_pages",
    "notion.update_page",
    "canva.copy_design",
    "canva.create_design",
    "canva.create_folder",
    "canva.move_to_folder",
    "gmail.create_draft",
    "google_calendar.create_event",
    "google_drive.create_file",
    *(f"{outlook}.{tool}" for outlook in OUTLOOKS for tool in ("create_draft", "draft_reply", "create_event")),
    *(f"{onedrive}.create_file" for onedrive in ONEDRIVES),
}
#: Those that can reach other people: they ask every time.
OUTWARD = {
    "gmail.send_message",
    "gmail.reply",
    "gmail.forward",
    "google_drive.share_file",
    "notion.add_comment",
    "canva.add_comment",
    "canva.reply_to_comment",
    "google_calendar.create_event_with_guests",
    "google_calendar.update_event",
    "google_calendar.respond_to_event",
    *(f"{outlook}.{tool}" for outlook in OUTLOOKS for tool in ("send_mail", "reply", "forward")),
    *(f"{outlook}.{tool}" for outlook in OUTLOOKS for tool in ("create_event_with_guests", "update_event")),
    *(f"{outlook}.respond_to_event" for outlook in OUTLOOKS),
    *(f"{onedrive}.share_file" for onedrive in ONEDRIVES),
    *("teams.send_to_chat", "teams.post_to_channel"),
}

#: Those that take something away, always into a trash or with a notice; they ask every time.
DESTRUCTIVE = {
    *("gmail.trash_message", "google_calendar.delete_event", "google_drive.trash_file"),
    *(f"{outlook}.{tool}" for outlook in OUTLOOKS for tool in ("trash_mail", "delete_event")),
    *(f"{onedrive}.trash_file" for onedrive in ONEDRIVES),
}


def test_the_shipped_connectors_load_and_only_the_named_tools_change_anything() -> None:
    connectors = load_connectors(SHIPPED)
    assert set(connectors) == {
        *("canva", "github", "gmail", "google_calendar", "google_drive"),
        *("huggingface", "huggingface_account", "mslearn", "notion", "youtube"),
        *(*OUTLOOKS, *ONEDRIVES, "teams"),
    }
    assert connectors["github"].auth is AuthKind.TOKEN and connectors["github"].url.endswith("/readonly")
    assert connectors["github"].capability_id("list_issues") == "github.list_issues"
    effects = {
        spec.capability_id(name): rule.effect for spec in connectors.values() for name, rule in spec.tools.items()
    }
    assert {capability for capability, effect in effects.items() if effect is ToolEffect.WRITE} == CHANGES
    assert {capability for capability, effect in effects.items() if effect is ToolEffect.OUTWARD} == OUTWARD
    assert {capability for capability, effect in effects.items() if effect is ToolEffect.DESTRUCTIVE} == DESTRUCTIVE


@pytest.mark.parametrize(
    ("connector", "recording"),
    [
        ("notion", "notion"),
        ("canva", "canva"),
        ("huggingface", "huggingface"),
        ("huggingface_account", "huggingface"),
        ("gmail", "gmail"),
        ("google_calendar", "google_calendar"),
        ("google_drive", "google_drive"),
    ],
)
def test_a_connector_file_fits_the_real_server(connector: str, recording: str) -> None:
    spec = load_connectors(SHIPPED)[connector]
    recorded = json.loads((RECORDED / f"{recording}.json").read_text(encoding="utf-8"))
    offered = offered_tools(spec, {name: ServerTool(name, schema) for name, schema in recorded.items()})
    assert set(offered) == set(spec.tools)
    for name, rule in spec.tools.items():
        assert set(offered[name]["properties"]) == set(rule.parameters), name


def test_pai_cannot_wipe_a_notion_page() -> None:
    """The commands that replace or drop a whole page need parameters PAI never sends."""
    rule = load_connectors(SHIPPED)["notion"].tools["update_page"]
    assert not {"new_str", "allow_deleting_content", "template_id", "is_skill"} & set(rule.parameters)


def test_what_reaches_other_people_at_google_is_marked_as_such() -> None:
    connectors = load_connectors(SHIPPED)
    google = {spec.id: spec for spec in connectors.values() if spec.url.endswith(".googleapis.com/mcp/v1")}
    assert set(google) == {"gmail", "google_calendar", "google_drive"}
    assert {spec.id for spec in connectors.values() if spec.client is SignInClient.GOOGLE} == {*google, "youtube"}
    mail, drive = google["gmail"].tools, google["google_drive"].tools
    assert (mail["send_message"].literal, mail["forward"].literal) == (("to", "cc", "bcc"), ("to",))
    assert not {"draftId", "replyAll", "attachments", "htmlBody"} & {
        p for rule in mail.values() for p in rule.parameters
    }
    assert not {"permissionId", "chatSpaceId"} & set(drive["share_file"].parameters), "never a link for everybody"
    by_id = [mail["reply"], mail["forward"], mail["trash_message"], drive["share_file"], drive["trash_file"]]
    assert all(rule.subject for rule in by_id)
    assert google["gmail"].tools["create_draft"].literal == ("to", "cc", "bcc")
    event = set(google["google_calendar"].tools["create_event"].parameters)
    assert not {"attendees", "attendeeEmails", "calendarId", "visibility"} & event
    calendar = google["google_calendar"].tools
    assert calendar["create_event_with_guests"].literal == ("attendees",)
    assert calendar["update_event"].literal == ("addedAttendees", "removedAttendeeEmails")
    assert all(calendar[tool].subject for tool in ("update_event", "respond_to_event")), "an id alone says nothing"
    assert "parentId" not in google["google_drive"].tools["create_file"].parameters


@pytest.mark.parametrize(("personal", "business", "name_at_work"), [(*OUTLOOKS, "Outlook"), (*ONEDRIVES, "OneDrive")])
def test_the_service_for_work_is_the_same_under_its_own_name(personal: str, business: str, name_at_work: str) -> None:
    connectors = load_connectors(SHIPPED)
    private, work = connectors[personal], connectors[business]
    assert (private.client, work.client) == (SignInClient.MICROSOFT, SignInClient.MICROSOFT_WORK)
    assert private.url != work.url and private.scopes == work.scopes and set(private.tools) == set(work.tools)
    for name, rule in work.tools.items():
        assert rule.model_copy(update={"description": ""}) == private.tools[name].model_copy(update={"description": ""})
        assert (
            f"{name_at_work} (work)" in rule.description
            and "{name}" not in rule.description + private.tools[name].description
        )
    for name, rule in private.tools.items():
        if rule.effect in (ToolEffect.OUTWARD, ToolEffect.DESTRUCTIVE):
            people = {"to", "cc", "bcc", "guests", "person"} & set(rule.parameters)
            assert set(rule.literal) == people and (rule.subject or people), f"{name}: the approval says too little"


def test_a_file_can_share_the_tools_of_another(tmp_path: Path) -> None:
    write(tmp_path)
    (tmp_path / "second.yaml").write_text("{id: second, same_as: demo, name: Second}", encoding="utf-8")
    second = load_connectors(tmp_path)["second"]
    assert (second.name, second.url, set(second.tools)) == ("Second", GOOD["url"], {"send"})
    for other in ("nobody", "second"):
        (tmp_path / "third.yaml").write_text(f"{{id: third, same_as: {other}}}", encoding="utf-8")
        with pytest.raises(ConnectorFileError, match=r"third\.yaml.*same_as"):
            load_connectors(tmp_path)


SUBJECT = {"label": "Page", "tool": "send", "fields": ["title"]}  # not a tool that only reads


def test_a_file_that_follows_the_rules_is_read(tmp_path: Path) -> None:
    rule = load_connectors(write(tmp_path))["demo"].tools["send"]
    assert rule.effect is ToolEffect.OUTWARD and rule.literal == ("to",) and rule.timeout_seconds == 30


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"url": "http://demo.example/mcp"}, "https"),
        ({"url": "https://user:pw@demo.example/mcp"}, "https"),
        ({"id": "x_demo"}, "reserved"),
        ({"auth": "token"}, "token_help"),
        ({"client": "google"}, "client"),
        ({"client": "nobody"}, "client"),
        ({"account": {"tool": "whoami", "field": "login"}}, "whoami"),
        ({"surprise": 1}, "surprise"),
        ({"tools": {}}, "tools"),
        ({"tools": {"send-it": GOOD["tools"]["send"]}}, "send-it"),
        ({"tools": {"send": {"effect": "read", "description": "Too short."}}}, "description"),
        ({"tools": {"send": {**GOOD["tools"]["send"], "effect": "harmless"}}}, "effect"),
        ({"tools": {"send": {**GOOD["tools"]["send"], "literal": ["cc"]}}}, "cc"),
        ({"tools": {"send": {**GOOD["tools"]["send"], "subject": [SUBJECT]}}}, "subject of send"),
        ({"tools": {"send": {**GOOD["tools"]["send"], "parameters": {"to": " "}}}}, "without a description"),
    ],
)
def test_a_file_that_breaks_a_rule_is_refused_by_name(tmp_path: Path, change: dict[str, object], said: str) -> None:
    with pytest.raises(ConnectorFileError, match=r"demo\.yaml") as refused:
        load_connectors(write(tmp_path, **change))
    assert said in str(refused.value)


def test_a_file_must_carry_its_own_id_and_the_folder_must_exist(tmp_path: Path) -> None:
    with pytest.raises(ConnectorFileError, match=r"must be called demo\.yaml"):
        load_connectors(write(tmp_path, name="other.yaml"))
    with pytest.raises(ConnectorFileError, match="not a folder"):
        load_connectors(tmp_path / "missing")


def test_a_shipped_connector_never_shares_its_name_with_a_plugin_or_a_built_in() -> None:
    """Its id is a capability family and a plugin id at once, so a clash would mix two sets of permissions."""
    manifests = (SHIPPED.parent / "plugin_registry" / "plugins").glob("*/*/*/manifest.json")
    plugins = [load_manifest_file(path) for path in manifests]
    taken = {p.id for p in plugins} | {c.id.split(".")[0] for p in plugins for c in p.capabilities}
    for family in ALL_BUILTIN_PLUGINS:
        taken |= {family.id, *(prefix.split(".")[0] for prefix in family.prefixes)}
    assert plugins and not taken & set(load_connectors(SHIPPED))


def test_every_shipped_tool_can_be_described_to_authorization() -> None:
    for spec in load_connectors(SHIPPED).values():
        capabilities = service_manifest(spec).capabilities
        assert {c.id for c in capabilities} == {spec.capability_id(tool) for tool in spec.tools}
        assert {c.id for c in capabilities if c.requireConfirmation} == (CHANGES | OUTWARD | DESTRUCTIVE) & {
            c.id for c in capabilities
        }
        assert not any(c.permissions for c in capabilities)
        assert all(c.sensitiveResult is (spec.auth is not AuthKind.NONE) for c in capabilities)
