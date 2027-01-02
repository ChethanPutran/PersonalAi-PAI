"""The rules of PAI-ORCH-044 section 4.5. Most scripts here were written by a model in the trial."""

from __future__ import annotations

import pytest
import pytest_asyncio

from pai.planning.planning_inputs import PlanningInputs
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import check, fleet_inputs, texts

LS = "from datetime import datetime, timedelta\nfs = server.ls('/data/pai')\n"
COUNTS = "n = {}\nfor f in server.ls('/data/pai'):\n    n[f.path] = server.grep_count('E', f.path)\n"
MORE_WORK = "\nprint(server.df())\nprint(server.free())"
LOG = "ERROR lines in /a/x.log"
REPORT = "a daily report on my server in /a/report"
THREE_FILES = "Copy a.pdf and b.pdf from my laptop's Documents folder to my phone's Documents folder"


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def inputs(tmp_path_factory: pytest.TempPathFactory) -> PlanningInputs:
    return await fleet_inputs(tmp_path_factory.mktemp("fleet"))


GOOD = [
    ("for one in server.ls('/data'):\n    print(server.cat(f'/data/{one.name}'))", "show every file in /data"),
    ("server.docker.stop('web')\nserver.docker.start('db')", "stop web and start db"),
    ("server.docker.stop('db')\nserver.cp('/a', '/b.bak')\nserver.docker.start('db')", "stop db, copy /a to /b.bak, start db"),
    ("print(server.docker.ps()[0].name)", ""),
    ("fs = server.ls('/data/pai')\nprint(sum(f.size for f in fs) / len(fs), fs[0].size / 2)", ""),
    ("location = phone.location.get()\nprint(location.latitude)", ""),
    ("print(server.open('/a.txt').read())", "read /a.txt"),
    ("with laptop.open('/a.txt', 'w') as f:\n    f.write('x')", "write x to /a.txt on my laptop"),
    ("fs = server.ls('/data/pai')\nbig = max(fs, key=lambda f: f.size)\nprint(server.cat(big.path, tail=20))", ""),
    ("server.send('/a.txt', to=laptop)", "send /a.txt to my laptop"),
    ("import maps\nnotes.create(title='a', body='b')", ""),
    ("print(phone.contacts.search(query='x').contacts[0].name)", ""),
    ("print(contacts.search(query='x').contacts[0].name)", ""),
    ("m = maps.search_nearby('a', 'b')\nprint(m.results[0].name)", ""),
    ("ask('which?')", ""),
    ("import maps\nfrom server import ls\nserver.ls('/data/pai')", ""),
    ("@every('weekday 08:00')\ndef pills():\n    phone.notify('Pills', 'Take them')", ""),
    ("@at('15:00', tz='Asia/Tokyo')\ndef call():\n    phone.notify('Call', 'office')", ""),
    ("laptop.send(laptop.documents + '/a.pdf', to=phone)", "send a.pdf from my laptop to my phone"),
    ("laptop.send('/home/amy/Documents/a.pdf', to=phone)", "send a.pdf"),
    ("print([c.name for c in server.docker.ps(all=True) if c.state == 'exited'])", ""),
    ("print([c.name for c in server.docker.ps(all=True) if c.state in ('exited', 'dead')])", ""),
    ("photo = phone.camera.capture()\nphone.send(photo, to=laptop)", "send a photo to my laptop"),
    ("t = laptop.clipboard.read()\nprint(summarize(t))", ""),
    ("print(extract(web.search(query='x').results[0].snippet, 'the version'))", ""),
    ("server.watch('train', process='train.py', log='/data/train.log')", ""),
    (
        "with temp.open('a.txt', 'w') as f:\n    f.write('x')\ntemp.send('a.txt', to=phone)",
        "send a.txt with x to my phone",
    ),
    (
        "from maps import geocode as g, calculate_distance\n"
        "print(calculate_distance(g('a').results[0], 'b', by_route=True).route_distance)",
        "",
    ),
    (
        "from datetime import datetime\nt = datetime(2026, 12, 15, 15).strftime('%H:%M')\n"
        "@at(t)\ndef f():\n    notify('a', 'b')",
        "",
    ),
    ("server.cp('/data/a.yaml', '/data/old/a.yaml')", "copy /data/a.yaml to /data/old/"),
    (
        "server.mkdir('/tmp/pai')\nserver.open('/tmp/pai/x.md', 'w').write('a')",
        "write /tmp/pai/x.md",
    ),
    ("try:\n    print(server.cat('/a/b.txt'))\nexcept ToolError as e:\n    print(e)", "read /a/b.txt"),
    (
        "@every('day 07:00')\ndef f():\n    d = server.df()\n    server.open('/tmp/pai/r.md', 'w').write(str(d))\n"
        "    phone.notify('a', 'b')",
        "a daily report on my server",
    ),
    ("print(server.grep_count('ERROR', '/a/x.log') + 1)", LOG),
    ("print(server.cat('/a/x.log').strip())", LOG),
    ("print(server.cat('/a/x.log', tail=50).count('ERROR'))", LOG),
    (LS + "print([f.name for f in fs if f.modified >= datetime.now() - timedelta(days=2)])", ""),
    (COUNTS + "w = max(n, key=n.get, default=None)" + MORE_WORK, ""),
    (COUNTS + "if n:\n    print(max(n, key=n.get))" + MORE_WORK, ""),
    ("print(max(server.ls('/data/pai'), key=lambda f: f.size).name)", ""),
    ("print(max([1, 2]))" + MORE_WORK, ""),
    ("desktop.cat('/a.txt')", "show /a.txt"),
    ("print(device.list())", "is my laptop online?"),
    ("phone.notify('Number', '123')", "save my laptop number"),
    ("p = laptop.ls(laptop.downloads, sort='modified')[0].path\nlaptop.rm(p)", "delete the newest download"),
    ("fs = laptop.ls(laptop.documents)\nlaptop.send(fs[0].path, to=phone)", "send a document to my phone"),
    ("server.rm('/data/reports')", "delete /data/reports"),
    ("server.rm('/data/reports')", "delete the folder /data/reports on my server"),
    ("server.rm('/data/reports')", "look in /data/reports, then delete /data/reports"),
    ("server.rm('/data/reports')", "delete everything in /data/reports"),
    ("server.rm('/data/reports')", "remove the whole folder in '/data/reports'"),
    ("server.rm('/data/reports/a.txt')", "delete /data/reports/a.txt, the oldest in /data/reports"),
    ("server.rm('/data/reports')", "delete the folder reports in /data/reports/old or in /data"),
    ("laptop.send('/home/amy/Documents/a.pdf', to=phone, dest=phone.documents)", "send a.pdf to my phone"),
    ("laptop.cp(laptop.documents + '/a.pdf', laptop.downloads + '/a.pdf')", "copy a.pdf from my Documents to my Downloads"),
    ("server.cp('/data/a.yaml', '/data/latest')", "copy /data/a.yaml to a file called /data/latest"),
    ("server.cp('/data/logs', '/data/backup')", "copy the folder /data/logs to /data/backup"),
    ("for f in server.ls('/data', type='file'):\n    server.cp(f.path, f'/data/old/{f.name}')", "copy the files in /data to /data/old"),
    ("print(document.read(name='report.docx'))", "what does report.docx say"),
    ("for f in phone.ls(phone.downloads, pattern='a.txt'):\n    phone.send(f.path, to=laptop)", "send a.txt to my laptop"),
    ("for f in phone.ls(phone.downloads, pattern='*.pdf'):\n    phone.send(f.path, to=laptop)", "send the PDFs"),
    ("print(server.ls('/data/web', pattern='README.md'))", "what is in /data/web"),
    ("print(laptop.ls(phone.documents))", "what is in /storage/emulated/0/Documents on my laptop"),
    (
        "to = laptop.documents\nif laptop.ls(to):\n    to = phone.documents\nlaptop.cp(laptop.home + '/a.pdf', f'{to}/a.pdf')",
        "copy a.pdf into Documents",
    ),
]

BAD = [
    ("big = server.ls('/data', sort='size')[0]\nserver.cp(big.name, f'/data/b/{big.name}')", "copy the biggest file in /data to /data/b", "use `big.path`"),
    ("for one in server.ls('/data'):\n    print(server.cat(one.name))", "show every file in /data", "use `one.path`"),
    ("for one in server.ls('/data', pattern='*.tmp'):\n    server.rm(one.name)", "delete the .tmp files in /data", "use `one.path`"),
    ("for one in server.ls('/data'):\n    print(server.grep_count('x', one.name))", "count x in every file in /data", "use `one.path`"),
    ("server.docker.stop('web')\nserver.docker.start('web')", "restart web", "server.docker.restart(...) does both"),
    (
        "for one in server.docker.ps():\n    server.docker.stop(one.name)\n    print(one.name)\n    server.docker.start(one.name)",
        "restart everything",
        "server.docker.restart(...) does both",
    ),
    ("server = Device('catanzaro')\nprint(server.cat('/a.txt'))", "show /a.txt", "can be used right away, so leave this line out"),
    ("phone = 'x'\nlaptop.notify('A', phone)", "", "for anything else use `my_phone`"),
    ("print(server.docker.ps()[0].nme)", "", "no field `nme`"),
    ("notes.create(body='x')", "", "missing title"),
    ("print([f.sise for f in server.ls('/data/pai')])", "", "no field `sise`"),
    ("print(server.docker.logs('web').text)", "", "no field `text`"),
    ("server.send('/a.txt', to='bob')", "send /a.txt", "is a device: server, laptop, phone"),
    ("server.send('/a.txt', to=server)", "send /a.txt", "another device"),
    ("notes.create(title='a', body=server.docker.ps())", "", "needs text"),
    ("m = maps.search_nearby('a', 'b')\nprint(m[0].name)", "", "not a list"),
    ("maps.calculate_eta('a', 'b', mode='flying')", "", "is not one of"),
    ("@every('22:10')\ndef f():\n    phone.notify('a', 'b')", "", 'once is @at("22:10"), again and again is'),
    ("print(server.cat(server.root / 'a.txt'))", "", "`/` does not join paths"),
    ("name = 'a.txt'\nprint(server.cat('/a' / name))", "", "`/` does not join paths"),
    ("@every('0 9 * * 1')\ndef f():\n    phone.notify('a', 'b')", "", "fixed time"),
    ("def f():\n    phone.notify('a', 'b')\nprint(1)", "", "never called"),
    ("@every('day 09:00')\ndef f():\n    server.docker.restart('web')", "", "asks the user every time"),
    ("phone.send('/storage/emulated/0/Download/name.txt', to=laptop)", "copy the file to my laptop", "doesn't name"),
    ("laptop.cp('/x/a.pdf', 'phone:/storage/a.pdf')", "copy a.pdf", "inside one device"),
    ("server.rm(server.home)", "delete everything", "whole folder"),
    ("server.rm('/home')", "delete everything in /home", "whole folder"),
    ("server.rm('/data/reports')", "delete the report in /data/reports that I don't need", "as the place"),
    ("server.rm('/data/reports/')", "remove the old report from the folder '/data/reports'.", "as the place"),
    ("server.rm('/data/reports')", "delete one of the files under /data/reports, not /data/reports/a.txt", "as the place"),
    ("server.mv('/a/x.md', '/b/x.md')", "copy /a/x.md to /b", "doesn't ask to move"),
    ("server.rm('/a/x.md')", "show /a/x.md", "doesn't ask to delete"),
    ("print([c.name for c in server.docker.ps(all=True) if c.status == 'exited'])", "", "use the field `state`"),
    ("print([c.name for c in server.docker.ps(all=True) if c.state == 'stopped'])", "", "one of created, running"),
    ("print([c.name for c in server.docker.ps() if c.state in ('up', 'running')])", "", "never 'up'"),
    ("print(max(server.docker.ps(), key=lambda c: c.memory_percent).name)", "", "comes from docker.stats"),
    ("print(maps.calculate_distance('a', 'b', by_route='walking').distance)", "", "True or False"),
    ("phone.notify('a', 'b')", "save it and notify my laptop", "names the laptop"),
    ("t = server.cat('/a/when.txt')\n@at(t)\ndef f():\n    notify('a', 'b')", "read /a/when.txt", "fixed time"),
    (
        "t = server.cat('/a/when.txt')\nu = t.strip()\n@at(u)\ndef f():\n    notify('a', 'b')",
        "read /a/when.txt",
        "fixed time",
    ),
    ("fs = laptop.ls(laptop.documents)\nphone.send(fs[0].path, to=laptop)", "", "on the laptop (laptop.send"),
    (
        "server.cat('/pai/app.yaml')",
        "show /data/pai/app.yaml",
        "the goal says /data/pai/app.yaml",
    ),
    ("server.cp('/data/a.yaml', '/tmp/pai/old/b.yaml')", "copy /data/a.yaml to /data/old/a.yaml", "doesn't name"),
    ("server.cp(server.du('/data'), '/data/x')", "put it in /data/x", "needs text"),
    ("server.cp('/data/a', '/data/a')", "copy /data/a", "where it already is"),
    ("print(web.search(query='x').results[0].title.split()[2])", "", "use extract"),
    ("a, b = maps.get_directions('a', 'b')\nprint(a)", "", "one variable"),
    ("laptop.cat(laptop.home + '/data/pai/report')", "read /data/pai/report", "the goal says /data/pai/report"),
    ("laptop.cat('/home/amy/Documents/secret.txt')", "what is the weather", "not in the goal"),
    ("laptop.ls('/x', pattern='^[abc]$')", "", "not a regular"),
    (
        "print(maps.calculate_distance(maps.geocode('a').results, 'b').distance)",
        "",
        "one value and not a list",
    ),
    (
        "@every('day 07:00')\ndef f():\n    t = server.cat('/a/report')\n"
        "    with laptop.open(laptop.documents + '/r.md', 'w') as h:\n        h.write(t)",
        REPORT,
        "copy to another device",
    ),
    (
        "@every('day 07:00')\ndef f():\n    laptop.clipboard.write(server.cat('/a/report'))",
        REPORT,
        "copy to another device",
    ),
    ("@every('day 07:00')\ndef f():\n    server.send('/a/report', to=laptop)", REPORT, "another way"),
    ("@every('day 07:00')\ndef f():\n    x = 1", "", "does nothing"),
    ("t = server.cat('/a/x.log')\nprint(t.count('ERROR'))", LOG, "grep_count"),
    ("t = server.cat('/a/x.log')\nprint(len([l for l in t.splitlines() if 'ERROR' in l]))", LOG, "grep"),
    (
        LS + "c = (datetime.now() - timedelta(days=2)).isoformat()\nprint([f for f in fs if f.modified >= c])",
        "",
        "not text",
    ),
    (LS + "print([f for f in fs if datetime.fromisoformat(f.modified) > datetime.now()])", "", "datetime already"),
    (COUNTS + "w = max(n, key=n.get)" + MORE_WORK, "", "can be empty"),
    ("server.df()\nprint('done')", "", "never used"),
    ("d = server.df()\nprint('done')", "", "never used"),
    ("print(phone.docker.ps())", "", "server.docker.ps"),
    ("print(ls('/a'))", "", "on which device?"),
    ("for d in [server]:\n    print(d.df())", "", "on which device? server.df(...)"),
    ("camera.capture()", "", "on which device?"),
    ("watch('a', process='b')", "", "on which device? server.watch(...)"),
    ("server.watch.create('a')", "", "server.watch(...)"),
    ("print(phone.info())", "", "phone has device.info"),
    ("print(clipboard)", "", "laptop.clipboard.read(...)"),
    ("print(phone.maps.geocode('a'))", "", "write maps.calculate_distance(...)"),
    ("print(server.docker.inspect('a').name)", "", "it has image, status"),
    ("here = phone.location.get()\nprint(here.lng)", "", "use `longitude`"),
    ("@at('now')\ndef f():\n    phone.notify('a', 'b')", "", "remove the @at line and the `def` line"),
    ("ask('What is the capital of France?')", "What is the capital of France?", "answer it yourself"),
    ("print(summarize('the capital of France?'))", "The capital of France", "answer it yourself"),
    ("phone.send(phone.root + '/file_to_copy', to=laptop)", "Copy the file to my laptop.", "doesn't name"),
    ("print(laptop.music)", "", "its folders are"),
    ("laptop.cp(laptop.documents + '/a.pdf', phone.documents)", THREE_FILES, "laptop.send(path, to=phone"),
    ("to = phone.documents\nlaptop.cp(f'{laptop.documents}/a.pdf', f'{to}/a.pdf')", THREE_FILES, "laptop.send(path"),
    (
        "for name in ['a.pdf', 'b.pdf']:\n    to = f'{phone.documents}/{name}'\n"
        "    laptop.cp(f'{laptop.documents}/{name}', to)",
        THREE_FILES,
        "laptop.send(path",
    ),
    ("for name in ['a', 'b']:\n    print(laptop.cat(phone.documents + '/' + name))", "show a and b", "call it on the phone"),
    ("print(laptop.ls(server.root + '/logs'))", "list the logs in /data/pai/logs on my server", "call it on the server"),
    ("print(laptop.ls(phone.downloads))", "what is on my phone", "call it on the phone"),
    (
        "for f in phone.ls(phone.downloads, pattern='file.txt'):\n    phone.send(f.path, to=laptop)",
        "Copy the file to my laptop.",
        "doesn't name file.txt",
    ),
    (
        "f = phone.ls(phone.downloads, pattern='file.txt', type='file')[0]\nphone.send(f.path, to=laptop)",
        "Copy the file to my laptop.",
        "doesn't name file.txt",
    ),
    (
        "path = '/home/amy/a.png'\nlaptop.screen.capture(outputPath=path)\nprint(image.describe(path).text)",
        "describe my screen",
        "takes the file a call returned, not a path",
    ),
    ("laptop.cp(laptop.documents + '/a.pdf', laptop.downloads)", "copy a.pdf to my Downloads", "names a folder"),
    (
        "laptop.cp(laptop.documents + '/a.pdf', laptop.downloads)",
        "copy a.pdf from my Documents, save it as /home/amy/Downloads",
        "names a folder",
    ),
    ("server.cp('/data/a.yaml', '/data/backup/')", "copy /data/a.yaml into the folder /data/backup", "would be called backup"),
    (
        "f = server.ls('/data', sort='size', limit=1)[0]\nserver.cp(f.path, '/data/backup')",
        "copy the biggest file in /data into the folder /data/backup",
        'f"/data/backup/{file.name}"',
    ),
    ("print(document.read(name='/data/sales.csv'))", "add up /data/sales.csv on my server", "a file on a device"),
    ("fs = server.ls('/data', pattern='old.log')\nserver.rm(fs[0].path)", "delete the log in /data", "doesn't name old.log"),
]


@pytest.mark.parametrize(("script", "goal"), GOOD)
def test_accepted(script: str, goal: str, inputs: PlanningInputs) -> None:
    assert texts(check(script, inputs, goal)) == ""


@pytest.mark.parametrize(("script", "goal", "expected"), BAD)
def test_refused(script: str, goal: str, expected: str, inputs: PlanningInputs) -> None:
    assert expected in texts(check(script, inputs, goal))


@pytest.mark.parametrize("is_known", [True, False])
def test_a_folder_that_both_devices_have_is_on_either(is_known: bool, inputs: PlanningInputs) -> None:
    """Two computers of one person often have the same paths: as a folder with a name, or as one that may be used."""
    script, goal = "print(server.ls(phone.documents))", "what is in Documents on my server"
    assert "call it on the phone" in texts(check(script, inputs, goal))
    phone = inputs.folders[fleet.PHONE]
    same = {"known": phone.known if is_known else None, "allowed_roots": [] if is_known else ["/data/pai", "/storage"]}
    folders = {**inputs.folders, fleet.SERVER: inputs.folders[fleet.SERVER].model_copy(update=same)}
    assert not check(script, inputs.model_copy(update={"folders": folders}), goal)


def test_notify_without_a_device_goes_to_the_one_in_hand(inputs: PlanningInputs) -> None:
    """A server cannot show a notification, so from there it needs the device."""
    script = "notify('a', 'b')"
    assert not check(script, inputs, requester=fleet.PHONE)
    assert "on which device?" in texts(check(script, inputs, requester=fleet.SERVER))


def test_what_a_branch_changed_is_not_known(inputs: PlanningInputs) -> None:
    script = "x = server.docker.ps()\nif len(x) > 3:\n    x = server.df()\nprint(x[0].mount)"
    assert not check(script, inputs)


_ERRORS = "find the 3 largest log files on my server and summarize the errors in each"


@pytest.mark.parametrize(
    "text",
    ["summarize(content, instruction='List all errors')", "summarize(server.cat(log.path))", "summarize(server.open(log.path).read(), instruction='List all errors')"],
)
def test_the_errors_of_a_log_are_searched_and_not_read(text: str, inputs: PlanningInputs) -> None:
    script = f"for log in server.ls('/data/pai', pattern='*.log', limit=3):\n    content = server.cat(log.path)\n    print({text})"
    found = texts(check(script, inputs, _ERRORS))
    assert "its errors are anywhere in it" in found and "server.grep_groups(" in found


def test_an_older_files_plugin_searches_without_grouping(inputs: PlanningInputs) -> None:
    older = {name: entry for name, entry in inputs.capabilities.items() if name != "files.grep_groups"}
    shown = {name: entry for name, entry in inputs.shown.items() if name != "files.grep_groups"}
    script = "print(summarize(server.cat('/data/pai/logs/app.log')))"
    found = texts(check(script, inputs.model_copy(update={"capabilities": older, "shown": shown}), _ERRORS))
    assert "server.grep(" in found and "grep_groups" not in found


_LOGS = "for log in server.ls('/data/pai', pattern='*.log', limit=3):\n    "
_TO_FILE = "write how big each log is to report.txt"


@pytest.mark.parametrize(
    "script",
    [
        _LOGS + "document.open('report.txt', 'w').write(log.name)",
        _LOGS + "with server.open('/data/pai/report.txt', 'w') as f:\n        f.write(log.name)",
        "path = '/data/pai/report.txt'\n" + _LOGS + "if log.size > 5:\n        server.open(path, 'w').write(log.name)",
    ],
)
def test_a_file_is_not_started_anew_in_every_round(script: str, inputs: PlanningInputs) -> None:
    """Only what the last round wrote would be in it, and the answer would say that everything is."""
    found = texts(check(script, inputs, _TO_FILE))
    assert "only the last one would be in it" in found and "parts.append(" in found


@pytest.mark.parametrize(
    "script",
    [
        _LOGS + "document.open(f'{log.name}.txt', 'w').write(log.name)",
        _LOGS + "server.open('/data/pai/report.txt', 'a').write(log.name)",
        "with server.open('/data/pai/report.txt', 'w') as f:\n    " + _LOGS.replace("\n    ", "\n        ") + "f.write(log.name)",
        "parts = []\n" + _LOGS + "parts.append(log.name)\ndocument.open('report.txt', 'w').write('\\n'.join(parts))",
        _LOGS + "if log.size > 5:\n        document.open('report.txt', 'w').write(log.name)\n        break",
    ],
)
def test_other_ways_to_write_in_a_loop(script: str, inputs: PlanningInputs) -> None:
    assert "only the last one" not in texts(check(script, inputs, _TO_FILE))


@pytest.mark.parametrize(
    ("text", "goal"),
    [
        ("server.grep('error', log.path, ignore_case=True)", _ERRORS),
        ("server.cat(log.path, tail=200)", "summarize the errors in the last 200 lines of each log"),
        ("server.cat(log.path)", "summarize each log on my server"),
    ],
)
def test_other_texts_are_summarized(text: str, goal: str, inputs: PlanningInputs) -> None:
    script = f"for log in server.ls('/data/pai', pattern='*.log'):\n    print(summarize({text}))"
    assert check(script, inputs, goal) == []


_KINDS = "count the errors by kind in the PAI logs on my server"
_EACH = "for log in server.ls('/data/pai/logs', pattern='*.log'):\n    "


@pytest.mark.parametrize(
    "script",
    [
        _EACH + "print(log.name, server.grep_count('ERROR', log.path))",
        "texts = []\n" + _EACH + "texts.append(server.cat(log.path))\nprint(texts)",
        "print(server.grep('ERROR', '/data/pai/logs/app.log'))",
    ],
)
def test_kinds_of_errors_are_told_apart_by_the_tool_that_counts_them(script: str, inputs: PlanningInputs) -> None:
    found = texts(check(script, inputs, _KINDS))
    assert "does not tell them apart" in found and "server.grep_groups(" in found
    assert "does not tell them apart" not in texts(check(script, inputs, "how many errors are in the logs on my server"))


@pytest.mark.parametrize(
    "use",
    [
        "for line in found.splitlines():\n        print(line)",
        "print(found.split('ERROR')[1])",
        "print(re.findall('ERROR (.*)', found))",
        "for one in found:\n        print(one)",
    ],
)
def test_the_counted_kinds_are_not_taken_apart(use: str, inputs: PlanningInputs) -> None:
    script = "import re\n" + _EACH + f"found = server.grep_groups('ERROR', log.path)\n    {use}"
    assert "loses the numbers" in texts(check(script, inputs, _KINDS))


@pytest.mark.parametrize(
    "script",
    [
        _EACH + "print(log.name, server.grep_groups('ERROR', log.path))",
        "print(server.grep_groups('error', '/data/pai/logs', ignore_case=True))",
        _EACH + "found = server.grep_groups('ERROR', log.path)\n    if found:\n        print(summarize(found))",
    ],
)
def test_the_counted_kinds_are_printed_as_they_are(script: str, inputs: PlanningInputs) -> None:
    assert check(script, inputs, _KINDS) == []


def test_a_word_of_the_goal_is_no_name_of_a_log(inputs: PlanningInputs) -> None:
    script = "for log in server.ls('/data/pai/logs', pattern='PAI*.log'):\n    print(server.grep_groups('ERROR', log.path))"
    assert "nobody said that a file is called PAI*.log" in texts(check(script, inputs, _KINDS))
    assert check(script, inputs, "count the errors by kind in the logs pai-*.log on my server") == []


def test_every_match_in_a_log_is_not_looked_for_in_its_first_part(inputs: PlanningInputs) -> None:
    """ISS-0557: the text went through a list, and the numbers of the first 250 KB were given as those of the log."""
    script = (
        "import re\ntexts = []\n" + _EACH + "texts.append(server.cat(log.path))\n"
        "for text in texts:\n    print(len(re.findall('ERROR', text)))"
    )
    found = texts(check(script, inputs, "how many errors are in the logs on my server"))
    assert "only the first 250 KB" in found and "server.grep_count" in found
    last = script.replace("log.path)", "log.path, tail=100)")
    assert check(last, inputs, "how many errors are in the last 100 lines of the logs on my server") == []


def test_a_loop_over_a_text_goes_through_its_letters(inputs: PlanningInputs) -> None:
    script = "for line in server.cat('/data/pai/a.txt'):\n    print(line)"
    assert ".splitlines()" in texts(check(script, inputs, "show /data/pai/a.txt line by line"))


def test_a_folder_pai_may_not_use_is_not_looked_at(inputs: PlanningInputs) -> None:
    found = texts(check("print(server.cat(server.home + '/pai.log'))", inputs, "what does pai.log on my server say"))
    assert "its folders there are" in found


def test_a_document_is_not_on_the_device_that_should_open_it(inputs: PlanningInputs) -> None:
    goal = "make a checklist file and open it on my laptop"
    script = "made = document.create(name='list.txt', content='one')\nlaptop.app.open(url=made.name)"
    assert 'laptop.open(path, "w").write(text), then open that path' in texts(check(script, inputs, goal))
    script = "path = laptop.documents + '/list.txt'\nlaptop.open(path, 'w').write('one')\nlaptop.app.open(url=path)"
    assert check(script, inputs, goal) == []


def test_a_script_that_only_looks_is_told_the_one_line_that_counts(inputs: PlanningInputs) -> None:
    """A list of mistakes hid the line, and three drafts were refused for one thing after another."""
    script = "found = server.grep_groups('PAI', server.home + '/pai.log')\nfor line in found.splitlines():\n    print(line)"
    [issue] = check(script, inputs, _KINDS)
    assert "server.grep_groups(\"error\"" in issue.hint and "may not use files" in issue.text


def test_looking_for_a_log_by_a_guessed_name_is_refused_too(inputs: PlanningInputs) -> None:
    script = "server.ls('/data/pai', pattern='pai.log', type='file')\nmore('count the errors by kind')"
    assert "nobody said that a file is called pai.log" in texts(check(script, inputs, _KINDS))


_CONTAINER_GOAL = "summarize the last 100 lines of the nginx container's logs on my server"


@pytest.mark.parametrize(
    "script",
    [
        "print(server.cat('/var/log/nginx/access.log', tail=100))",
        "for log in server.ls('/data/pai', pattern='*nginx*'):\n    print(summarize(server.cat(log.path, tail=100)))",
    ],
)
def test_the_log_of_a_container_is_not_looked_for_in_files(script: str, inputs: PlanningInputs) -> None:
    [issue] = check(script, inputs, _CONTAINER_GOAL)
    assert "not a file" in issue.text and "server.docker.logs(" in issue.hint


def test_the_log_of_a_container_and_a_file_that_is_named(inputs: PlanningInputs) -> None:
    script = "print(server.cat('/data/pai/nginx.log', tail=100))"
    assert check(script, inputs, "show the container errors in /data/pai/nginx.log") == []
    assert check("print(server.docker.logs('nginx', tail=100))", inputs, _CONTAINER_GOAL) == []
