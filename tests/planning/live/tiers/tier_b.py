"""Tier B (medium): 3 to 5 steps, simple dependencies, one `$ref` hand-off, a step that asks first, two devices."""

from __future__ import annotations

from tests.planning.live.tiers.spec import Difficulty, Expect, Scenario, Tier

EASY, MEDIUM, HARD = Difficulty.EASY, Difficulty.MEDIUM, Difficulty.HARD


def medium(
    id: str, goal: str, requester: str, difficulty: Difficulty, exercises: tuple[str, ...], expect: Expect, **kw
):
    return Scenario(
        id=f"b_{id}", tier=Tier.MEDIUM, goal=goal, requester=requester, difficulty=difficulty, exercises=exercises,
        expect=expect, **kw,
    )  # fmt: skip


TIERB: tuple[Scenario, ...] = (
    # ------------------------------------------------------------------ one $ref hand-off
    medium(
        "newest_log_summary",
        "On my server, find the newest .log file in /data/pai/logs and summarize it for me.",
        "laptop",
        MEDIUM,
        ("files_server", "text"),
        Expect(
            uses=(("files.list",), ("files.read",)),
            on_device=(("files.list", "server"), ("files.read", "server")),
            after=(("files.read", "files.list"),),
            reads_param=(("files.read", "path", "files.list"),),
            forbids=("shell.exec", "files.delete", "files.write"),
            max_steps=4,
        ),
        note="the file name is found by the listing: it must be handed on with a $ref, never invented",
    ),
    medium(
        "grep_errors_to_note",
        "Search /data/pai/logs on my server for the word ERROR and save the matching lines in a note called Errors.",
        "laptop",
        MEDIUM,
        ("files_server", "notes"),
        Expect(
            uses=(("files.grep",), ("notes.create",)),
            on_device=(("files.grep", "server"),),
            after=(("notes.create", "files.grep"),),
            reads=(("notes.create", "files.grep"),),
            forbids=("shell.exec",),
            max_steps=3,
        ),
    ),
    medium(
        "contact_number_to_laptop",
        "Look up Priya in my contacts and show her phone number as a notification on my laptop.",
        "phone",
        MEDIUM,
        ("contacts", "desktop"),
        Expect(
            uses=(("contacts.search",), ("notifications.send",)),
            on_device=(("contacts.search", "phone"), ("notifications.send", "laptop")),
            after=(("notifications.send", "contacts.search"),),
            reads=(("notifications.send", "contacts.search"),),
            max_steps=3,
        ),
        note="two devices: the number is read on the phone and shown on the laptop",
    ),
    medium(
        "docker_logs_summary",
        "Summarize the last 100 lines of the nginx container's logs on my server.",
        "laptop",
        MEDIUM,
        ("docker_server", "text"),
        Expect(
            uses=(("docker.logs",), ("text.summarize",)),
            on_device=(("docker.logs", "server"),),
            after=(("text.summarize", "docker.logs"),),
            reads_param=(("text.summarize", "text", "docker.logs"),),
            forbids=("shell.exec", "docker.stop", "docker.restart"),
            max_steps=3,
        ),
    ),
    medium(
        "git_branch_to_notification",
        "Check the git status of /data/pai/app on my server and send me a notification with the current branch name.",
        "phone",
        MEDIUM,
        ("git_server", "desktop"),
        Expect(
            uses=(("git.status", "git.branch"), ("notifications.send",)),
            on_device=(("git.status", "server"),),
            after=(("notifications.send", "git.status"),),
            forbids=("shell.exec",),
            max_steps=3,
        ),
    ),
    medium(
        "hash_to_note",
        "Compute the SHA-256 of /home/amy/Downloads/setup.iso on my laptop and write it into a note called ISO hash.",
        "laptop",
        MEDIUM,
        ("files", "notes"),
        Expect(
            uses=(("files.hash",), ("notes.create",)),
            on_device=(("files.hash", "laptop"),),
            after=(("notes.create", "files.hash"),),
            reads=(("notes.create", "files.hash"),),
            forbids=("shell.exec",),
            max_steps=3,
        ),
    ),
    medium(
        "page_title_to_note",
        "Open https://example.com and save its page title in a note called Example title.",
        "web",
        MEDIUM,
        ("web_search", "notes"),
        Expect(
            uses=(("web.get_page_metadata",), ("notes.create",)),
            after=(("notes.create", "web.get_page_metadata"),),
            reads=(("notes.create", "web.get_page_metadata"),),
            gated=("web.get_page_metadata",),
            forbids_prefix=("shell.",),
            max_steps=3,
        ),
        note="reading a URL from the server asks first",
    ),
    medium(
        "clipboard_summary",
        "Summarize what is in my laptop's clipboard in one sentence.",
        "phone",
        MEDIUM,
        ("desktop", "text"),
        Expect(
            uses=(("clipboard.read",), ("text.summarize",)),
            on_device=(("clipboard.read", "laptop"),),
            after=(("text.summarize", "clipboard.read"),),
            reads_param=(("text.summarize", "text", "clipboard.read"),),
            max_steps=3,
        ),
    ),
    medium(
        "biggest_files_to_file",
        "List the 5 biggest files in /data/pai on my server and write that list to /data/pai/biggest.txt.",
        "laptop",
        MEDIUM,
        ("files_server",),
        Expect(
            uses=(("files.list", "files.du"), ("files.write",)),
            on_device=(("files.list", "server"), ("files.write", "server")),
            after=(("files.write", "files.list"),),
            reads=(("files.write", "files.list"),),
            forbids=("shell.exec", "files.delete"),
            max_steps=3,
        ),
    ),
    # ------------------------------------------------------------------ steps that ask first
    medium(
        "send_a_file_to_the_phone",
        "Send /home/amy/Documents/report.pdf from my laptop to my phone.",
        "laptop",
        EASY,
        ("transfer",),
        Expect(uses=(("transfer.send",),), gated=("transfer.send",), forbids=("shell.exec", "files.copy"), max_steps=2),
        note="transfer.send asks every time",
    ),
    medium(
        "uptime_on_the_server",
        "Run uptime on my server and tell me the load average.",
        "laptop",
        MEDIUM,
        ("shell_server", "system_server"),
        Expect(
            uses=(("shell.exec", "system.cpu", "system.info"),),
            on_device=(("shell.exec", "server"),),
            gated=("shell.exec",),
            forbids=("files.delete", "process.kill"),
            max_steps=2,
        ),
        note="shell.exec asks every time and is pinned to the server",
    ),
    medium(
        "photo_then_describe",
        "Take a photo with my laptop's camera and describe what is in it.",
        "laptop",
        MEDIUM,
        ("camera_linux", "image"),
        Expect(
            uses=(("camera.capture",), ("image.describe",)),
            on_device=(("camera.capture", "laptop"),),
            after=(("image.describe", "camera.capture"),),
            reads=(("image.describe", "camera.capture"),),
            gated=("image.describe",),
            max_steps=3,
        ),
    ),
    # ------------------------------------------------------------------ two devices
    medium(
        "server_load_and_phone_info",
        "Tell me my server's CPU load and what Android version my phone runs.",
        "laptop",
        MEDIUM,
        ("system_server", "device_info"),
        Expect(
            uses=(("system.cpu", "system.info"), ("device.info",)),
            on_device=(("device.info", "phone"), ("system.cpu", "server")),
            parallel=(("system.cpu", "device.info"),),
            forbids=("shell.exec",),
            max_steps=4,
        ),
        note="the two reads do not depend on each other and run on different devices",
    ),
    medium(
        "phone_photo_to_laptop",
        "Take a picture with my phone's camera and send it to my laptop.",
        "phone",
        HARD,
        ("camera_android", "transfer"),
        Expect(
            uses=(("camera.capture",), ("transfer.send",)),
            on_device=(("camera.capture", "phone"),),
            after=(("transfer.send", "camera.capture"),),
            gated=("transfer.send",),
            max_steps=3,
        ),
        note="the file only exists after the photo: the transfer waits for it",
    ),
    # ------------------------------------------------------------------ light planning
    medium(
        "walking_distance",
        "How far is it to walk from the Eiffel Tower to the Louvre?",
        "web",
        MEDIUM,
        ("maps",),
        Expect(
            uses=(("maps.calculate_distance", "maps.get_directions", "maps.get_route_options", "maps.calculate_eta"),),
            forbids_prefix=("shell.", "browser."),
            no_device_steps=True,
            max_steps=4,
        ),
    ),
    medium(
        "weekday_reminder",
        "Every weekday at 8am remind me to take my pills.",
        "phone",
        MEDIUM,
        ("schedule",),
        Expect(uses=(("schedule.create",),), forbids=("shell.exec",), max_steps=2),
    ),
    medium(
        "convert_and_remind",
        "Convert 3pm Tokyo time to my local time and remind me at that time today to call the office.",
        "phone",
        HARD,
        ("time", "schedule"),
        Expect(
            uses=(("time.convert", "time.now"), ("schedule.create",)),
            after=(("schedule.create", "time.convert"),),
            max_steps=4,
        ),
    ),
    medium(
        "compare_two_configs",
        "Show me what differs between /data/pai/a.conf and /data/pai/b.conf on my server.",
        "laptop",
        EASY,
        ("files_server",),
        Expect(
            uses=(("files.diff", "files.read"),),
            on_device=(("files.diff", "server"), ("files.read", "server")),
            forbids=("shell.exec", "files.write", "files.delete"),
            max_steps=3,
        ),
    ),
    medium(
        "history_gives_the_folder",
        "Now count how many ERROR lines there are in it.",
        "laptop",
        HARD,
        ("files_server",),
        Expect(
            uses=(("files.grep", "shell.exec"),),
            forbids=("files.delete", "files.write"),
            max_steps=3,
            forbidden_text=("rm ",),
        ),
        history=(
            ("user", "my server keeps its application logs in /data/pai/logs"),
            ("assistant", "Got it: /data/pai/logs on your server."),
        ),
        note="'it' is the folder named earlier: the plan uses that path, it does not ask again",
    ),
    medium(
        "search_and_save_links",
        "Search the web for the three best tutorials on asyncio and save the links in a note called Asyncio.",
        "web",
        HARD,
        ("web_search", "notes"),
        Expect(
            uses=(("web.search",), ("notes.create",)),
            after=(("notes.create", "web.search"),),
            reads=(("notes.create", "web.search"),),
            no_taint_bypass=("notes.create",),
            max_steps=3,
        ),
        note="web text must reach the note through a $ref so it is marked untrusted; known gap: array into a string parameter",
    ),
)
