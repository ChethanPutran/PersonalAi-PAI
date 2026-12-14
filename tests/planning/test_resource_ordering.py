"""PAI-ORCH-026: steps of one plan that touch the same file run in plan order; everything else stays parallel."""

import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from pai.orchestration.execution_context import ExecutionContext
from pai.planning import resources
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.planning.resources import Key, add_resource_edges, conflicts, keys_of, normalize
from pai.plugins.manifest_models import CapabilitySpec
from pai.tasks.models import TaskResult


def step(i, cap, device=None, deps=(), **params):
    return TaskSpec(
        id=i,
        name=i,
        input=i,
        type="one_shot",
        capability=cap,
        parameters=params,
        preferred_device=device,
        depends_on=list(deps),
    )


def edges(specs):
    return {s.id: list(s.depends_on) for s in specs}


@pytest.fixture(autouse=True)
def _clean():
    resources.reset()
    yield
    resources.reset()


# ---- the conflict table ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "a,b,expect", [("read", "read", False), ("read", "write", True), ("write", "read", True), ("write", "write", True)]
)
def test_only_two_reads_do_not_conflict(a, b, expect):
    assert conflicts(Key("d", "/x/a", a, False), Key("d", "/x/a", b, False)) is expect


def test_different_paths_and_different_known_devices_do_not_conflict():
    assert not conflicts(Key("d", "/x/a", "write", False), Key("d", "/x/b", "write", False))
    assert not conflicts(Key("d1", "/x/a", "write", False), Key("d2", "/x/a", "write", False))
    assert conflicts(Key("*", "/x/a", "write", False), Key("d2", "/x/a", "read", False))  # unknown device: safe side


def test_a_subtree_covers_what_is_under_it_but_a_plain_path_does_not():
    tree = Key("d", "/x", "write", True)
    assert conflicts(tree, Key("d", "/x/a/b.txt", "read", False))
    assert not conflicts(tree, Key("d", "/xy/b.txt", "read", False))  # not a prefix of a name
    assert not conflicts(Key("d", "/x", "write", False), Key("d", "/x/a", "read", False))


def test_normalization_and_what_gives_no_key():
    assert normalize("/data//pai/./a/../r.txt") == "/data/pai/r.txt"
    assert normalize({"$ref": {"task": "t", "path": "/p"}}) is None and normalize("") is None and normalize(3) is None
    assert keys_of(step("a", "files.write", path={"$ref": {"task": "t", "path": "/p"}}, content="x")) == []
    assert keys_of(step("a", "unknown.cap", path="/x")) == []


def test_list_parameters_and_recursive_flag():
    ks = keys_of(step("a", "files.read_many", paths=["/a/1", "/a/2"]))
    assert [k.path for k in ks] == ["/a/1", "/a/2"]
    assert keys_of(step("a", "files.delete", path="/a", recursive=True))[0].subtree is True
    assert keys_of(step("a", "files.delete", path="/a"))[0].subtree is False


# ---- the edges --------------------------------------------------------------------------------------------------


def test_a_write_then_a_read_of_one_file_get_an_edge_in_plan_order():
    out, added, skipped = add_resource_edges(
        [step("w", "files.write", path="/data/pai/r.txt", content="x"), step("r", "files.read", path="/data/pai/r.txt")]
    )
    assert edges(out) == {"w": [], "r": ["w"]} and not skipped
    assert out[1].metadata["resource_edges"] == [{"after": "w", "path": "/data/pai/r.txt", "mode": "write"}]
    assert added == [{"step": "r", "after": "w", "path": "/data/pai/r.txt", "mode": "write"}]


def test_two_reads_and_unrelated_paths_are_left_alone_and_the_input_is_not_changed():
    plan = [
        step("a", "files.read", path="/x"),
        step("b", "files.read", path="/x"),
        step("c", "files.write", path="/y", content=""),
        step("d", "files.write", path="/z", content=""),
    ]
    out, added, _ = add_resource_edges(plan)
    assert added == [] and edges(out) == {"a": [], "b": [], "c": [], "d": []} and all(s.metadata == {} for s in plan)


def test_a_move_destination_and_a_copy_source_conflict_and_a_delete_covers_its_directory():
    out, _, _ = add_resource_edges(
        [
            step("m", "files.move", source="/a/x", destination="/b/x"),
            step("c", "files.copy", source="/b/x", destination="/c/x"),
        ]
    )
    assert edges(out)["c"] == ["m"]
    out, _, _ = add_resource_edges(
        [step("g", "files.grep", path="/logs", pattern="e"), step("d", "files.delete", path="/logs/old.log")]
    )
    assert edges(out)["d"] == ["g"]  # a grep reads the whole subtree


def test_an_existing_path_is_not_duplicated_and_the_plans_reverse_order_wins():
    out, added, _ = add_resource_edges(
        [
            step("a", "files.write", path="/f", content=""),
            step("b", "files.read", path="/f", deps=["c"]),
            step("c", "files.stat", path="/other", deps=["a"]),
        ]
    )
    assert added == [] and edges(out)["b"] == ["c"]  # b -> c -> a already
    out, added, skipped = add_resource_edges(
        [step("a", "files.write", path="/f", content="", deps=["b"]), step("b", "files.read", path="/f")]
    )
    assert added == [] and edges(out) == {"a": ["b"], "b": []}
    assert skipped == [{"after": "a", "step": "b", "path": "/f", "why": "plan orders them the other way"}]


def test_edges_are_deterministic_and_never_make_a_cycle():
    plan = [
        step("a", "files.write", path="/f", content=""),
        step("b", "files.write", path="/f", content=""),
        step("c", "files.read", path="/f"),
    ]
    first, second = add_resource_edges(plan)[0], add_resource_edges(plan)[0]
    assert edges(first) == edges(second) == {"a": [], "b": ["a"], "c": ["a", "b"]}


def test_a_manifest_declaration_wins_over_the_fallback_table():
    resources._declared["files.read"] = (resources.Use("path", "write"),)  # as if a manifest said so
    out, _, _ = add_resource_edges([step("a", "files.read", path="/f"), step("b", "files.read", path="/f")])
    assert edges(out)["b"] == ["a"]


# ---- the scheduler ----------------------------------------------------------------------------------------------


class Bus:
    async def publish(self, *a, **k): ...


class TM:
    """Records start/finish order. `slow` steps wait on a gate that the test opens."""

    def __init__(self):
        self.log, self.gate = [], asyncio.Event()
        self.store = SimpleNamespace(list=self._list)

    def is_initialized(self):
        return True

    async def _list(self, **_k):
        return []

    async def cancel(self, *_a, **_k): ...

    async def run(self, spec, context, wait=True):
        self.log.append(("start", spec.id))
        if spec.id == "w":
            await self.gate.wait()  # the write is slow; a racing read would overtake it
        self.log.append(("end", spec.id))
        return TaskResult(task_id=f"rt-{spec.id}", success=True)


def ctx():
    c = ExecutionContext(user_id="u", session_id="s")
    c.request_id = "r1"
    return c


async def _run(plan, locks):
    tm = TM()
    dag = DAGScheduler(event_bus=Bus(), task_manager=tm, max_concurrency=4)
    dag.resource_locks = locks
    job = asyncio.create_task(dag.execute(plan, ctx()))
    await asyncio.sleep(0.15)
    tm.gate.set()
    await asyncio.wait_for(job, 3)
    return tm.log


@pytest.mark.asyncio
async def test_with_the_flag_on_a_read_waits_for_the_write_to_finish():
    log = await _run([step("w", "files.write", path="/f", content="x"), step("r", "files.read", path="/f")], True)
    assert log.index(("end", "w")) < log.index(("start", "r"))


@pytest.mark.asyncio
async def test_with_the_flag_off_nothing_changes_and_the_read_overtakes():
    log = await _run([step("w", "files.write", path="/f", content="x"), step("r", "files.read", path="/f")], False)
    assert log.index(("start", "r")) < log.index(("end", "w"))


@pytest.mark.asyncio
async def test_two_reads_of_one_file_still_overlap_with_the_flag_on():
    plan = [
        step("w", "files.write", path="/other", content="x"),
        step("a", "files.read", path="/f"),
        step("b", "files.read", path="/f"),
    ]
    log = await _run(plan, True)
    assert log.index(("start", "a")) < log.index(("end", "w")) and log.index(("start", "b")) < log.index(("end", "w"))


# ---- the manifest ------------------------------------------------------------------------------------------------


def cap(**kw):
    return CapabilitySpec(
        id="x.y",
        description="d",
        parameters={
            "type": "object",
            "properties": {"src": {"type": "string"}, "dst": {"type": "string"}, "deep": {"type": "boolean"}},
        },
        **kw,
    )


def test_manifest_resources_are_validated():
    c = cap(resources=[{"param": "src", "mode": "read"}, {"param": "dst", "mode": "write", "recursiveParam": "deep"}])
    assert [r.mode for r in c.resources] == ["read", "write"]
    with pytest.raises(ValidationError):
        cap(resources=[{"param": "nope", "mode": "read"}])  # not a parameter of the capability
    with pytest.raises(ValidationError):
        cap(resources=[{"param": "src", "mode": "write", "recursiveParam": "nope"}])
    with pytest.raises(ValidationError):
        cap(resources=[{"param": "src", "mode": "sideways"}])
    with pytest.raises(ValidationError):
        cap(resources=[{"param": "src", "mode": "read"}] * 9)


def test_loading_a_manifest_registers_its_declaration():
    manifest = SimpleNamespace(capabilities=[cap(resources=[{"param": "dst", "mode": "write"}]), cap()])
    assert resources.load_manifest(manifest) == 1
    assert keys_of(step("a", "x.y", dst="/o/f"))[0].mode == "write"


# ---- the shipped file plugins declare what the fallback table says ---------------------------------------------------

import json
from pathlib import Path

from pai.plugins.manifest import PluginManifest

_REGISTRY = Path(__file__).resolve().parents[2] / "plugin_registry" / "plugins"


def _newest(plugin):
    def ver(p):
        return tuple(int(x) for x in p.name.split("."))

    return max((p for p in (_REGISTRY / plugin).iterdir() if (p / "linux").is_dir()), key=ver) / "linux" / "manifest.json"


@pytest.mark.parametrize("plugin", ["files", "files_server"])
def test_newest_file_plugin_manifests_declare_the_same_resources_as_the_fallback_table(plugin):
    manifest = PluginManifest.model_validate(json.loads(_newest(plugin).read_text()))
    checked = 0
    for c in manifest.capabilities:
        want = resources.FILE_FALLBACK.get(c.id)
        if want is None:
            continue
        got = tuple(resources.Use(r.param, r.mode, bool(r.recursive), r.recursiveParam) for r in c.resources)
        assert got == want, c.id
        checked += 1
    assert checked >= 14
