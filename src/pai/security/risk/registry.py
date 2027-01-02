"""The static risk registry: the authoritative risk level of each capability and permission.

This cannot be overridden by LLM/planner output.
"""

from __future__ import annotations

from collections.abc import Mapping

from pai.common.enums.permission import RiskLevel

CAPABILITY_RISK_REGISTRY: dict[str, RiskLevel] = {
    # Shell — HIGH: never runs without the user's approval, remembered at most for the session and
    # only for that exact command (consent.binding.BOUND_PARAMETERS). Not CRITICAL: that is a hard deny.
    "shell.exec": RiskLevel.HIGH,
    # Copying a file between the user's devices: reads on one, writes on another. Asks every time unless the user
    # remembers it for this session for exactly that file and destination (see consent.binding.BOUND_PARAMETERS).
    "transfer.send": RiskLevel.HIGH,
    "transfer.stage": RiskLevel.HIGH,
    # Files
    "files.delete": RiskLevel.HIGH,
    "files.write": RiskLevel.HIGH,
    "files.move": RiskLevel.MEDIUM,
    "files.copy": RiskLevel.MEDIUM,
    "files.read": RiskLevel.LOW,
    "files.list": RiskLevel.LOW,
    "files.stat": RiskLevel.LOW,
    "files.grep": RiskLevel.LOW,  # reads like files.read, but only returns matching lines
    "files.read_many": RiskLevel.LOW,
    "files.hash": RiskLevel.LOW,
    "files.count": RiskLevel.LOW,
    "files.grep_groups": RiskLevel.LOW,
    "files.diff": RiskLevel.LOW,
    "files.du": RiskLevel.LOW,
    "files.mkdir": RiskLevel.MEDIUM,
    "files.archive": RiskLevel.MEDIUM,
    "files.extract": RiskLevel.HIGH,  # writes many files at once
    # Server health and containers (system_server, git_server, docker_server plugins). Stopping a process or a container
    # asks every time and is pinned to that pid / container (consent.binding.BOUND_PARAMETERS).
    "system.info": RiskLevel.LOW,
    "system.cpu": RiskLevel.LOW,
    "system.memory": RiskLevel.LOW,
    "system.disk": RiskLevel.LOW,
    "service.status": RiskLevel.LOW,
    "process.list": RiskLevel.MEDIUM,  # command lines (secrets are blanked, but still private)
    "process.kill": RiskLevel.HIGH,
    "network.check": RiskLevel.MEDIUM,  # makes this server open a connection
    "git.status": RiskLevel.LOW,
    "git.branch": RiskLevel.LOW,
    "git.log": RiskLevel.LOW,
    "git.diff": RiskLevel.LOW,
    "git.show": RiskLevel.LOW,
    "docker.ps": RiskLevel.LOW,
    "docker.stats": RiskLevel.LOW,
    "docker.logs": RiskLevel.MEDIUM,
    "docker.inspect": RiskLevel.MEDIUM,
    "docker.start": RiskLevel.HIGH,
    "docker.stop": RiskLevel.HIGH,
    "docker.restart": RiskLevel.HIGH,
    # Camera / media
    "camera.capture": RiskLevel.MEDIUM,
    "camera.stream": RiskLevel.HIGH,
    # Desktop
    "clipboard.read": RiskLevel.MEDIUM,
    "clipboard.write": RiskLevel.MEDIUM,
    "app.launch": RiskLevel.MEDIUM,
    "audio.play": RiskLevel.LOW,
    "audio.speak": RiskLevel.LOW,
    "media.control": RiskLevel.LOW,
    "notifications.read": RiskLevel.LOW,
    "notifications.dismiss": RiskLevel.LOW,
    # Builtins
    "chat.reply": RiskLevel.LOW,
    "chat.ask": RiskLevel.LOW,
    "task.create": RiskLevel.LOW,
    "task.list": RiskLevel.LOW,
    "device.list": RiskLevel.LOW,
    "plugin.list": RiskLevel.LOW,
    "capability.list": RiskLevel.LOW,
    "account.activity": RiskLevel.LOW,
    "usage.get": RiskLevel.LOW,
    "memory.search": RiskLevel.LOW,
    "calc.eval": RiskLevel.LOW,
    "text.render_list": RiskLevel.LOW,
    "data.select": RiskLevel.LOW,  # pure code: picks items out of an earlier result (PAI-ORCH-034)
    "text.format": RiskLevel.LOW,  # pure code: fills a fixed template with earlier results
    "time.now": RiskLevel.LOW,
    "plan.continue": RiskLevel.LOW,
    "time.convert": RiskLevel.LOW,
    "task.update": RiskLevel.LOW,
    "task.cancel": RiskLevel.LOW,
    "schedule.create": RiskLevel.LOW,
    "schedule.list": RiskLevel.LOW,
    "schedule.delete": RiskLevel.LOW,
    "document.search": RiskLevel.MEDIUM,  # reveals file contents; gated by the user's 'Index documents' switch
    # Built-ins that ASK FIRST. Each is classified on purpose (tests/security/test_builtin_safety_consistency.py fails for
    # a new asking built-in with no entry); the generate_* ones are HIGH (they spend money), the rest MEDIUM (the default they always had).
    "document.generate_image": RiskLevel.HIGH,  # outside service, costs money: asks every time, never "always"
    "document.generate_audio": RiskLevel.HIGH,
    "document.generate_video": RiskLevel.HIGH,
    "image.describe": RiskLevel.MEDIUM,  # sends the picture to the vision model
    "notes.delete": RiskLevel.MEDIUM,
    "todo.add": RiskLevel.LOW,  # the user's own list, and every change but delete can be undone
    "todo.list": RiskLevel.LOW,
    "situation.get": RiskLevel.LOW,  # the user's own running work and devices; no parameters, no output text
    "todo.update": RiskLevel.LOW,
    "todo.complete": RiskLevel.LOW,
    "todo.reopen": RiskLevel.LOW,
    "todo.delete": RiskLevel.MEDIUM,
    "notes.organize": RiskLevel.MEDIUM,  # can rename / retag many notes
    "web.get_page_metadata": RiskLevel.MEDIUM,  # server fetches a URL
    "web.resolve_url": RiskLevel.MEDIUM,
    # Built-ins that used to read DEFAULT_RISK (ISS-0352): each is written out at exactly the level classify_risk gave
    # it before (MEDIUM), so the generated manifest shows a level chosen here, not a fallback. Nothing got lower;
    # tests/security/test_builtin_risk_entries.py holds the levels derived before this list existed.
    "admin.test.echo": RiskLevel.MEDIUM,  # admin tester only (dev tools)
    "admin.test.fail": RiskLevel.MEDIUM,
    "admin.test.sleep": RiskLevel.MEDIUM,
    "admin.test.stream": RiskLevel.MEDIUM,
    "agent.start": RiskLevel.MEDIUM,  # an agent acts with the user's own capabilities (each still authorized)
    "agent.message": RiskLevel.MEDIUM,
    "agent.status": RiskLevel.MEDIUM,
    "agent.list": RiskLevel.MEDIUM,
    "agent.cancel": RiskLevel.MEDIUM,
    "artifact.create": RiskLevel.MEDIUM,  # a server-held file a later step may copy to a device
    "artifact.inspect": RiskLevel.MEDIUM,
    "request.diagnose": RiskLevel.MEDIUM,  # explains the caller's own requests from their traces
    "document.list": RiskLevel.MEDIUM,  # the user's uploaded documents: reading reveals their contents
    "document.read": RiskLevel.MEDIUM,
    "document.parse": RiskLevel.MEDIUM,
    "document.extract_tables": RiskLevel.MEDIUM,
    "document.query_table": RiskLevel.MEDIUM,
    "document.summarize": RiskLevel.MEDIUM,  # sends document text to the model
    "document.ask": RiskLevel.MEDIUM,
    "document.ocr": RiskLevel.MEDIUM,
    "document.index": RiskLevel.MEDIUM,
    "document.unindex": RiskLevel.MEDIUM,
    "document.create": RiskLevel.MEDIUM,  # writes a new document (never overwrites)
    "document.write": RiskLevel.MEDIUM,  # edits a document; the previous version is kept
    "notes.create": RiskLevel.MEDIUM,  # the user's notes: private data, read and written
    "notes.update": RiskLevel.MEDIUM,
    "notes.get": RiskLevel.MEDIUM,
    "notes.list": RiskLevel.MEDIUM,
    "notes.search": RiskLevel.MEDIUM,
    "notes.tag": RiskLevel.MEDIUM,
    "notes.link": RiskLevel.MEDIUM,
    "notes.export": RiskLevel.MEDIUM,
    "task.get": RiskLevel.MEDIUM,
    "text.summarize": RiskLevel.MEDIUM,  # sends text to the model
    "transfer.status": RiskLevel.MEDIUM,
    "transfer.cancel": RiskLevel.MEDIUM,
    "watch.create": RiskLevel.MEDIUM,  # a device watches a process / log tail and reports back
    "watch.status": RiskLevel.MEDIUM,
    "watch.list": RiskLevel.MEDIUM,
    "watch.stop": RiskLevel.MEDIUM,
    # maps / web_search (ISS-0352, last part): outside services the server calls; place and page text is untrusted data.
    "maps.geocode": RiskLevel.MEDIUM,  # sends an address to the maps provider
    "maps.reverse_geocode": RiskLevel.MEDIUM,  # sends a position to the maps provider
    "maps.search_places": RiskLevel.MEDIUM,
    "maps.search_nearby": RiskLevel.MEDIUM,
    "maps.get_place_details": RiskLevel.MEDIUM,
    "maps.get_directions": RiskLevel.MEDIUM,
    "maps.get_route_options": RiskLevel.MEDIUM,
    "maps.calculate_eta": RiskLevel.MEDIUM,
    "maps.calculate_distance": RiskLevel.MEDIUM,
    "maps.get_static_map": RiskLevel.MEDIUM,  # returns a link only, no image fetched
    "web.search": RiskLevel.MEDIUM,  # sends the query to the search provider
    "web.search_news": RiskLevel.MEDIUM,
    "web.search_images": RiskLevel.MEDIUM,
    "web.search_videos": RiskLevel.MEDIUM,
    "web.search_places": RiskLevel.MEDIUM,
    "research.search_papers": RiskLevel.MEDIUM,
    "research.search_scholar": RiskLevel.MEDIUM,
    # Network
    "network.request": RiskLevel.MEDIUM,
    # Device
    "device.control": RiskLevel.HIGH,
    # System
    "system.execute": RiskLevel.CRITICAL,
}


DEFAULT_RISK = RiskLevel.MEDIUM


def register_risk(capability: str, level: RiskLevel) -> None:
    """Add a connected service's tool, from its reviewed connector file. An id that already has a level keeps it."""
    known = CAPABILITY_RISK_REGISTRY.setdefault(capability, level)
    if known is not level:
        raise ValueError(f"{capability} already has the risk level {known.value}")


def classify_risk(capability: str) -> RiskLevel:
    """Return the static risk level for a capability.

    Risk is NEVER derived from LLM output or planner parameters.
    Only the static registry is authoritative.
    """
    return CAPABILITY_RISK_REGISTRY.get(capability, DEFAULT_RISK)


class RiskRegistry:
    def __init__(self, mapping: Mapping[str, RiskLevel] | None = None) -> None:
        self.mapping = dict(mapping or {})

    @classmethod
    def with_defaults(cls) -> RiskRegistry:
        return cls(CAPABILITY_RISK_REGISTRY)

    def get(self, permission: str, default: RiskLevel | None = None) -> RiskLevel | None:
        return self.mapping.get(permission, default)
