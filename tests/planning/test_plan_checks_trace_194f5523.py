"""Plan checks added after trace 194f5523 (list + per-file grep, 'phone' sent to a desktop, 'notify me' dropped)."""

import asyncio
import types

from pai.planning.coverage import (
    coverage_issues,
    device_param_issues,
    missing_device_kind,
    redundant_listing_issues,
    unmet_requests,
)
from pai.planning.models import TaskSpec
from pai.planning.plan_verifier import PlanVerifier
from pai.planning.planner import Planner

GOAL = (
    "On my server, find the 3 largest log files under /data/pai, summarize the errors in each, write the summary to a "
    "file called error_report.txt, send that file to my phone, and notify me when it arrives."
)
# asks for a notification the transfer does not send by itself
NOTIFY_GOAL = GOAL.replace("notify me when it arrives", "notify me about the worst error")
DESKTOP = {"id": "d-desk", "name": "PAI Chethan-Aspire-A514-53G", "type": "desktop"}
SERVER = {"id": "d-srv", "name": "catanzaro", "type": "server"}
PHONE = {"id": "d-ph", "name": "Pixel 8", "type": "phone"}


def t(i, cap, **params):
    """A step; `depends_on` is derived from the $refs it holds (the verifier requires it)."""
    deps = [v["$ref"]["task"] for v in params.values() if isinstance(v, dict) and "$ref" in v]
    return TaskSpec(id=i, capability=cap, parameters=params, depends_on=deps)


def ref(task, path):
    return {"$ref": {"task": task, "path": path}}


def per_entry_plan(to="PAI Chethan-Aspire-A514-53G"):
    """The shape the model produced in the trace: a listing, a grep per entry, summaries, an artifact, a transfer."""
    return [
        t("task_1", "files.list", path="/data/pai", pattern="*.log", sort="size", limit=3),
        t("task_2", "files.grep", pattern="error", path=ref("task_1", "/entries/0")),
        t("task_3", "text.summarize", text=ref("task_2", "/text")),
        t("task_4", "artifact.create", name="error_report.txt", content=ref("task_3", "/text")),
        t("task_5", "transfer.send", to_device=to, path=ref("task_4", "/file")),
        t("task_6", "chat.reply", answer="done", raw=True),
    ]


def one_grep_plan(to):
    return [
        t("task_1", "files.grep", path="/data/pai", glob="*.log", sort="size", max_files=3, pattern="error"),
        t("task_2", "text.summarize", text=ref("task_1", "/text")),
        t("task_3", "artifact.create", name="error_report.txt", content=ref("task_2", "/text")),
        t("task_4", "transfer.send", to_device=to, path=ref("task_3", "/file")),
    ]


# ------------------------------------------------------------------------------------------------ unit checks


def test_redundant_listing_is_reported_and_a_single_grep_is_not():
    assert "One files.grep does both" in redundant_listing_issues(per_entry_plan())[0]
    assert redundant_listing_issues(one_grep_plan("Pixel 8")) == []
    # a listing the user wanted to see, or a grep on a written path, is fine
    assert (
        redundant_listing_issues([t("a", "files.list", path="/x"), t("b", "files.grep", path="/x/a.log", pattern="e")])
        == []
    )


def test_a_device_parameter_must_be_a_listed_device_of_the_kind_the_goal_names():
    devs = [DESKTOP, SERVER, PHONE]
    bad = device_param_issues(GOAL, per_entry_plan(), devs)
    assert len(bad) == 1 and "a desktop" in bad[0] and 'Use "Pixel 8"' in bad[0]
    assert device_param_issues(GOAL, one_grep_plan("Pixel 8"), devs) == []
    assert "not one of the connected devices" in device_param_issues(GOAL, one_grep_plan("Nokia"), devs)[0]
    assert device_param_issues("send it to catanzaro", one_grep_plan("catanzaro"), devs) == []  # no kind named


def test_no_device_of_the_named_kind_means_a_question_not_a_substitute():
    devs = [DESKTOP, SERVER]
    assert missing_device_kind(GOAL, per_entry_plan(), devs) == "phone"
    assert missing_device_kind(GOAL, per_entry_plan(), [DESKTOP, SERVER, PHONE]) is None
    assert missing_device_kind("send it to catanzaro", one_grep_plan("catanzaro"), devs) is None
    assert "do not substitute" in device_param_issues(GOAL, per_entry_plan(), devs)[0]


def test_notify_is_a_gap_only_when_it_is_offered_and_a_limitation_when_it_is_not():
    plan = one_grep_plan("Pixel 8")
    assert coverage_issues(GOAL, plan, offered={"files.grep", "notifications.send"})[0].startswith(
        "The goal asks to notify"
    )
    assert coverage_issues(GOAL, plan, offered={"files.grep"}) == [] and coverage_issues(GOAL, plan) == []
    assert (
        unmet_requests(NOTIFY_GOAL, plan, {"files.grep"})
        and "Tell the user it was not done" in unmet_requests(NOTIFY_GOAL, plan, {"files.grep"})[0]
    )
    assert unmet_requests(GOAL, plan, {"notifications.send"}) == [] and unmet_requests(GOAL, plan, None) == []
    for goal in ("summarize the alerts in my log", "what is a notification", "show notifications settings"):
        assert unmet_requests(goal, plan, set()) == [] and coverage_issues(goal, plan, {"notifications.send"}) == [], (
            goal
        )


# ------------------------------------------------------------------------------------------------ the planner


class _Router:
    def __init__(self, ids):
        self.ids = ids

    async def describe_capabilities_with_schema(self, user_id):
        return {i: {} for i in self.ids}


class _Decomposer:
    def __init__(self, devices, offered, *plans):
        self.devices, self.plans, self.calls = devices, list(plans), []
        self.capability_router = _Router(offered)

    async def _online_devices(self, user_id):
        return [dict(d) for d in self.devices]

    async def decompose(self, goal, context=None, *, _show_all=False):
        self.calls.append((context or {}).get("plan_feedback"))
        return self.plans.pop(0)


def planner(dec):
    p = Planner.__new__(Planner)
    p._event_bus = None
    p.goal_decomposer = dec
    p.verifier = PlanVerifier(None)
    p.verifier.task_references = True

    async def _noop(*a, **k):
        return None

    p._publish = _noop
    return p


def run(dec):
    return asyncio.run(planner(dec).create_plan(GOAL, {"user_id": "u"}))


def test_no_phone_connected_gives_one_question_and_no_second_model_call():
    dec = _Decomposer([DESKTOP, SERVER], {"files.grep"}, per_entry_plan())
    plan = run(dec)
    assert [x.capability for x in plan.tasks] == ["chat.ask"] and len(dec.calls) == 1
    q = plan.tasks[0].parameters
    assert "No phone is connected" in q["question"] and q["options"] == [DESKTOP["name"], SERVER["name"], "Cancel"]


def test_a_replan_that_drops_the_missing_phone_is_a_question_not_a_partial_run():
    # ISS-0480: the first plan only replied, so nothing was missing for it; the corrected one saved the file and left
    # out the phone, and the request was reported as completed
    goal = "Find the errors in my server's logs, write them to a file called report.txt and send that file to my phone"
    reply = [TaskSpec(id="task_1", capability="chat.reply", parameters={"answer": "Your phone is offline."})]
    write = [TaskSpec(id="task_1", capability="files.write", parameters={"path": "report.txt", "content": "x"})]
    dec = _Decomposer([DESKTOP, SERVER], {"files.write"}, reply, write)
    plan = asyncio.run(planner(dec).create_plan(goal, {"user_id": "u"}))
    assert len(dec.calls) == 2 and [x.capability for x in plan.tasks] == ["chat.ask"]
    assert "No phone is connected" in plan.tasks[0].parameters["question"]

    dec = _Decomposer([DESKTOP, SERVER, PHONE], {"files.write"}, reply, write)
    plan = asyncio.run(planner(dec).create_plan(goal, {"user_id": "u"}))
    assert "files.write" in [x.capability for x in plan.tasks]  # the phone is there: the plan is kept


def test_a_desktop_for_my_phone_is_replanned_with_the_phone_named():
    dec = _Decomposer([DESKTOP, SERVER, PHONE], {"files.grep"}, per_entry_plan(), one_grep_plan("Pixel 8"))
    plan = run(dec)
    assert len(dec.calls) == 2 and 'Use "Pixel 8"' in " ".join(dec.calls[1])
    send = next(x for x in plan.tasks if x.capability == "transfer.send")
    assert send.parameters["to_device"] == "Pixel 8" and not any(x.capability == "files.list" for x in plan.tasks)


def test_list_then_grep_per_file_is_replanned_once_even_when_the_device_is_right():
    dec = _Decomposer([DESKTOP, SERVER, PHONE], {"files.grep"}, per_entry_plan("Pixel 8"), one_grep_plan("Pixel 8"))
    plan = run(dec)
    assert len(dec.calls) == 2 and "One files.grep does both" in " ".join(dec.calls[1])
    assert next(x.capability for x in plan.tasks) == "files.grep"


def test_notify_me_when_it_arrives_is_done_by_the_transfer_itself():
    # ISS-0484: the file arrived and the user was notified, but the reply said no notification was possible
    plan = one_grep_plan("Pixel 8")
    assert unmet_requests(GOAL, plan, {"files.grep"}) == []
    assert unmet_requests("send r.txt to my phone and alert me once it has been delivered", plan, set()) == []
    assert unmet_requests(GOAL, plan[:3], {"files.grep"})  # no transfer in the plan: nobody notifies
    dec = _Decomposer([DESKTOP, SERVER, PHONE], {"files.grep"}, one_grep_plan("Pixel 8"))
    assert "Not done" not in str([t.parameters for t in run(dec).tasks])


def test_a_notification_nobody_offers_is_reported_in_the_closing_reply():
    dec = _Decomposer([DESKTOP, SERVER, PHONE], {"files.grep"}, one_grep_plan("Pixel 8"))
    plan = asyncio.run(planner(dec).create_plan(NOTIFY_GOAL, {"user_id": "u"}))
    reply = plan.tasks[-1]
    assert reply.capability == "chat.reply" and reply.parameters["raw"] is True
    assert "Not done" in reply.parameters["answer"] and "notifications.send" in reply.parameters["answer"]


def test_a_missing_notification_that_is_offered_is_replanned_and_nothing_is_added_once_it_is_there():
    with_notify = [*one_grep_plan("Pixel 8"), t("task_5", "notifications.send", title="Sent", message="ok")]
    dec = _Decomposer(
        [DESKTOP, SERVER, PHONE], {"files.grep", "notifications.send"}, one_grep_plan("Pixel 8"), with_notify
    )
    plan = run(dec)
    assert len(dec.calls) == 2 and "notifications.send" in " ".join(dec.calls[1])
    assert "Not done" not in str(plan.tasks[-1].parameters)


def test_the_planner_lists_only_devices_with_a_live_connection():
    from pai.devices.models import DeviceStatus
    from pai.planning.goal_decomposer import GoalDecomposer

    def dev(i, name):
        return types.SimpleNamespace(id=i, name=name, device_type="desktop", status=DeviceStatus.ONLINE)

    class DM:
        async def list_devices(self, user_id):
            return [dev("a", "Chrome on Linux"), dev("b", "catanzaro")]

        async def is_connected(self, device_id):
            return device_id == "b"

    d = GoalDecomposer.__new__(GoalDecomposer)
    d.capability_router = types.SimpleNamespace(device_manager=DM())
    assert [x["name"] for x in asyncio.run(d._online_devices("u"))] == ["catanzaro"]


def test_notify_my_mobile_with_no_phone_online_is_a_question_not_a_guess():
    """Trace 6965c768: "Send notification to my mobile saying Hi" with only a server online: the model asked which
    device is the phone and offered the server. "mobile" is a phone; a tool step with no phone online means ask."""
    from pai.planning.models import TaskSpec

    plan = [TaskSpec(id="t1", capability="notification.send", parameters={"message": "Hi"})]
    server_only = [SERVER]
    for goal in (
        "Send notification to my mobile saying Hi",
        "notify my phone",
        "ping my smartphone",
        "remind me on my phone",
    ):
        assert missing_device_kind(goal, plan, server_only) in {"mobile", "phone", "smartphone"}, goal
    assert missing_device_kind("notify my mobile", plan, [SERVER, PHONE]) is None
    assert missing_device_kind("what is my phone number", plan, server_only) is None
    # a laptop reported as "desktop" is still "my laptop"
    assert missing_device_kind("send it to my laptop", plan, [DESKTOP, SERVER]) is None


def test_the_question_names_an_offline_device_of_the_kind():
    from pai.planning.planner import Planner

    off = [{"id": "p", "name": "Pixel 8", "type": "phone"}]
    q = Planner._ask_device_kind("notify my mobile", {}, "mobile", [SERVER], off).tasks[0].parameters
    assert "Your mobile (Pixel 8) is offline" in q["question"] and q["options"] == [SERVER["name"], "Cancel"]
    q = Planner._ask_device_kind("notify my mobile", {}, "mobile", [SERVER], []).tasks[0].parameters
    assert q["question"].startswith("No mobile is connected right now")


def test_a_goal_that_names_two_targets_lets_each_transfer_go_to_either_ISS_0317():
    """"to my server's folder and also to my laptop": the second send is NOT a wrong kind (live tier C, 5 of 5 runs)."""
    goal = "Take a photo on my phone, send it to my server's /data/pai/photos folder and also to my laptop."
    devs = [DESKTOP, SERVER, PHONE]
    plan = [
        t("task_1", "camera.capture"),
        t("task_2", "transfer.send", to_device="catanzaro", path=ref("task_1", "/file")),
        t("task_3", "transfer.send", to_device="PAI Chethan-Aspire-A514-53G", path=ref("task_1", "/file")),
    ]
    assert device_param_issues(goal, plan, devs) == []
    # a device of a kind the goal never names is still refused, and the message lists the allowed kinds
    plan[2] = t("task_3", "transfer.send", to_device="Pixel 8", path=ref("task_1", "/file"))
    bad = device_param_issues(goal, plan, devs)
    assert len(bad) == 1 and "server or laptop" in bad[0]
    # one kind missing from the fleet is still a question
    assert missing_device_kind(goal, plan, [DESKTOP, PHONE]) == "server"
