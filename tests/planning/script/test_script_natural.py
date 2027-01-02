"""Lists of PAI's own tools, written the way Python is usually written (ISS-0549)."""

from __future__ import annotations

from textwrap import dedent

import pytest
import pytest_asyncio

from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.catalogue import ScriptCatalogue
from pai.planning.script.check import parse_script
from pai.planning.script.kinds import NUMBER, TEXT, Kind, KindType
from pai.planning.script.models import ScriptLimits
from pai.planning.script.natural import the_list_in, with_lists_taken_out, with_own_names
from pai.planning.script.program import Program
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import check, fleet_inputs, texts
from tests.planning.script.test_script_compile import compiled


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def inputs(tmp_path_factory: pytest.TempPathFactory) -> PlanningInputs:
    return await fleet_inputs(tmp_path_factory.mktemp("fleet"))


def _meant(script: str, inputs: PlanningInputs) -> str:
    """The script as every later part sees it."""
    catalogue = ScriptCatalogue(inputs, fleet.LAPTOP)

    def parse(text: str) -> object:
        return parse_script(text, catalogue, ScriptLimits())

    text = with_own_names(dedent(script).strip(), catalogue)
    program = parse(text)
    return with_lists_taken_out(text, program, catalogue, parse) if isinstance(program, Program) else text


@pytest.mark.parametrize(
    ("script", "meant"),
    [
        ("for note in notes.list():\n    print(note.title)", "for note in notes.list().notes:\n    print(note.title)"),
        (
            "notes = notes.list()\nfor note in notes:\n    print(note.title)",
            "my_notes = notes.list()\nfor note in my_notes.notes:\n    print(note.title)",
        ),
        (
            "notes = laptop.notes.list()\nprint(len(notes))",
            "my_notes = notes.list()\nprint(len(my_notes.notes))",
        ),
        (
            "notes = notes.list().notes\nprint(notes[0].title)",
            "my_notes = notes.list().notes\nprint(my_notes[0].title)",
        ),
        (
            'found = notes.search("é")\nprint(f"é {len(found)}: {[n.title for n in found]}")',
            'found = notes.search("é")\nprint(f"é {len(found.results)}: {[n.title for n in found.results]}")',
        ),
        (
            'found = web.search("tea")\nif not found:\n    print("none")\nprint(found[0].url, found[:2])',
            'found = web.search("tea")\nif not found.results:\n    print("none")\nprint(found.results[0].url, found.results[:2])',
        ),
        (
            "newest = sorted(notes.list(), key=lambda n: n.updated_at)[-1]\nprint(newest.title)",
            "newest = sorted(notes.list().notes, key=lambda n: n.updated_at)[-1]\nprint(newest.title)",
        ),
        (
            "found = notes.list(\n    limit=5,\n)\nprint([n.title for n in (found or [])])",
            "found = notes.list(\n    limit=5,\n)\nprint([n.title for n in (found.notes or [])])",
        ),
        (
            "both = notes.list() + notes.search('a')\nprint(both)",
            "both = notes.list().notes + notes.search('a').results\nprint(both)",
        ),
        ("mine = notes.list()\nmine.sort(key=len)", "mine = notes.list()\nmine.notes.sort(key=len)"),
    ],
)
def test_a_result_that_is_only_a_list_can_be_used_as_one(inputs: PlanningInputs, script: str, meant: str) -> None:
    changed = _meant(script, inputs)
    assert changed == meant
    assert not check(changed, inputs)


@pytest.mark.parametrize(
    "script",
    [
        "my_notes = notes.list().notes\nfor note in my_notes:\n    print(note.title)",
        'my_notes = notes.list()\nprint(my_notes["notes"], my_notes.notes)',
        "for file in server.ls('/data'):\n    print(file.name)",
        "def shown(notes):\n    return notes\nprint(shown(notes.list()))",  # the name is also a parameter
        "print(len([1, 2]) + len('text'))",
        "print('notes = notes.list()')",
        "print(",  # no script at all
    ],
)
def test_what_is_already_plain_stays_as_it_is(inputs: PlanningInputs, script: str) -> None:
    assert _meant(script, inputs) == script


def test_a_variable_with_the_name_of_a_tool_never_changes_what_is_called(inputs: PlanningInputs) -> None:
    script = """
        notes = notes.list().notes
        for note in notes:
            notes.delete(note.id)
        print(notes)
    """
    assert _meant(script, inputs).splitlines() == [
        "my_notes = notes.list().notes",
        "for note in my_notes:",
        "    notes.delete(note.id)",
        "print(my_notes)",
    ]
    own = "summarize = lambda text: text[:10]\nprint(summarize('a long text'))"
    assert _meant(own, inputs) == own  # its own function: the tool is not meant


def test_the_new_name_is_free(inputs: PlanningInputs) -> None:
    script = "my_notes = 3\nnotes = notes.list(limit=my_notes)\nprint(notes)"
    assert _meant(script, inputs).splitlines()[1:] == ["my_notes_2 = notes.list(limit=my_notes)", "print(my_notes_2)"]


def test_a_device_stays_where_it_means_something(inputs: PlanningInputs) -> None:
    """Contacts are on the phone: `laptop.contacts.search` is a mistake and not a way to say it."""
    for script in (
        "print(laptop.contacts.search('Ana'))",
        "print(server.docker.ps())",
        "print(laptop.downloads)",
        "server.watch.create(name='training', pid=7)",  # what to watch is on that device
    ):
        assert _meant(script, inputs) == script
    assert "does not have it" in texts(check("print(laptop.contacts.search('Ana'))", inputs))


def test_a_result_with_more_than_its_list_is_not_the_list() -> None:
    items = Kind(KindType.LIST, item=Kind(KindType.RECORD, fields={"title": TEXT}))
    assert the_list_in(Kind(KindType.RECORD, fields={"notes": items, "total": NUMBER})) == "notes"
    assert not the_list_in(Kind(KindType.RECORD, fields={"answer": TEXT, "sources": items}))
    assert not the_list_in(Kind(KindType.RECORD, fields={"results": items, "others": items}))
    assert not the_list_in(Kind(KindType.RECORD))
    assert not the_list_in(items)
    assert not the_list_in(None)


@pytest.mark.parametrize(
    ("call", "limit"),
    [
        ("notes.list()", 200),
        ("notes.search('tea')", 200),
        ("notes.list(limit=5)", 5),
        ("document.list()", 200),
        ("web.search('tea')", None),  # not the user's own things: as many as the service thinks right
        ("account.activity()", None),
    ],
)
def test_a_list_without_a_limit_is_all_of_it(inputs: PlanningInputs, call: str, limit: int | None) -> None:
    """In Python `notes.list()` is every note and not the first twenty."""
    plan = compiled(f"print({call})", inputs)
    assert plan.tasks[0].parameters.get("limit") == limit


def test_the_tool_list_does_not_speak_of_cut_results(inputs: PlanningInputs) -> None:
    """PAI looks for `truncated` itself. On every line it was noise enough to overlook the right tool (ISS-0552)."""
    catalogue = ScriptCatalogue(inputs, fleet.LAPTOP)
    lines = [catalogue.line(tool) for tool in catalogue.tools.values()]
    assert not [line for line in lines if "truncated" in line.partition("returns")[2]]
    assert "total: int" in catalogue.line(catalogue.tools["notes.list"])
    assert not check("print(notes.list().truncated)", inputs)  # it is there all the same


_LIST = 'path = "/home/amy/Documents/list.txt"\nlaptop.open(path, "w").write("one")\n'


@pytest.mark.parametrize(
    ("script", "meant"),
    [
        (
            'for f in server.ls("/data", name="*.log"):\n    print(f.name)',
            'for f in server.ls("/data", pattern="*.log"):\n    print(f.name)',
        ),
        ('print(server.ls("/a", name="b", pattern="c"))', 'print(server.ls("/a", name="b", pattern="c"))'),
        (
            'laptop.files.write("/a.txt", laptop.shell("date").stdout)',
            'laptop.open("/a.txt", "w").write(laptop.shell.exec("date").stdout)',
        ),
        ('print(laptop.shell("date").stdout)', 'print(laptop.shell.exec("date").stdout)'),
        ('print(laptop.shell.run("date"))', 'print(laptop.shell.run("date"))'),
        ('print(server.docker("ps"))', 'print(server.docker("ps"))'),
        ('laptop.files.write("/home/amy/a.txt", "one")', 'laptop.open("/home/amy/a.txt", "w").write("one")'),
        ('laptop.files.write(path="/a.txt", content="é")', 'laptop.open("/a.txt", "w").write("é")'),
        ('laptop.files.write("/a.txt", "one", "append")', 'laptop.files.write("/a.txt", "one", "append")'),
        ('laptop.files.write("/a.txt", name="b")', 'laptop.files.write("/a.txt", name="b")'),
        (_LIST + "laptop.app.open(path)", _LIST + "laptop.app.open(url=path)"),
        ('laptop.app.open("https://flutter.dev")', 'laptop.app.open(url="https://flutter.dev")'),
        ('laptop.app.open("calculator")', 'laptop.app.open("calculator")'),
        ('laptop.app.open(app="gedit", url="/a.txt")', 'laptop.app.open(app="gedit", url="/a.txt")'),
    ],
)
def test_what_an_app_opens(script: str, meant: str, inputs: PlanningInputs) -> None:
    assert _meant(script, inputs) == meant


def test_opening_in_an_app_is_not_opening_to_read(inputs: PlanningInputs) -> None:
    """ISS-0558: the script was refused three times with "use laptop.app.open(path).read()"."""
    made = compiled(_LIST + "laptop.app.open(url=path)", inputs)
    assert [task.capability for task in made.tasks] == ["files.write", "app.open"]
    assert made.tasks[1].parameters == {"url": "/home/amy/Documents/list.txt"}


@pytest.mark.parametrize(
    ("script", "hint"),
    [
        ('laptop.files.write("/a.txt", "one", "append")', 'laptop.open(path, "w").write(text) writes a file'),
        ('print(laptop.files.read("/a.txt"))', "it is laptop.cat(path, head, tail)"),
        ('print(server.files.list("/a"))', "it is server.ls(path, "),
    ],
)
def test_the_name_pai_uses_itself_leads_to_the_name_of_scripts(script: str, hint: str, inputs: PlanningInputs) -> None:
    assert hint in texts(check(script, inputs))


@pytest.mark.parametrize(
    ("script", "meant"),
    [
        (_LIST + "laptop.open(path)", _LIST + "laptop.app.open(url=path)"),
        (_LIST + "laptop.open(path=path)", _LIST + "laptop.app.open(url=path)"),
        ('laptop.open("/tmp/a.txt")', 'laptop.app.open(url="/tmp/a.txt")'),
        # something is read or written, or it is not a path: it stays, and the checks speak
        (_LIST + "text = laptop.open(path)", _LIST + "text = laptop.open(path)"),
        (_LIST + "laptop.open(path).read()", _LIST + "laptop.open(path).read()"),
        (_LIST + 'laptop.open(path, "w")', _LIST + 'laptop.open(path, "w")'),
        ('laptop.open("calculator")', 'laptop.open("calculator")'),
    ],
)
def test_a_file_that_is_only_opened_is_shown_in_an_app(script: str, meant: str, inputs: PlanningInputs) -> None:
    assert _meant(script, inputs) == meant


def test_a_file_written_and_then_only_opened_is_planned(inputs: PlanningInputs) -> None:
    """ISS-0563: refused three times with "a file is used where it is opened", and the request failed."""
    script = dedent("""\
        path = laptop.documents + "/checklist.txt"
        with laptop.open(path, "w") as f:
            f.write("1. Back up the SDK.\\n")
        laptop.open(path)
        """)
    made = compiled(with_own_names(script, ScriptCatalogue(inputs, fleet.LAPTOP)), inputs)
    assert [task.capability for task in made.tasks] == ["files.write", "app.open"]
    assert made.tasks[1].after == [made.tasks[0].id]  # it waits for the write


def test_a_kept_file_is_not_shown_in_an_app_by_the_hint(inputs: PlanningInputs) -> None:
    found = check(_LIST + "text = laptop.open(path)", inputs)
    assert "laptop.app.open(path)" in texts(found)
