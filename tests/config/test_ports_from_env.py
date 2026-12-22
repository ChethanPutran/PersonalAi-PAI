"""Ports come from the environment: one variable moves the server, the URLs built from it and the compose files (ISS-0404)."""

import os
import re
import subprocess
from pathlib import Path

import pytest

from pai.config.models.app import APIConfig
from pai.config.models.database import DatabaseConfig
from pai.config.models.managed_servers import ManagedServersConfig
from pai.config.ports import DEFAULT_PORTS, PortVar, env_port

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _no_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Away from the developer's own `.env`, with none of the variables set."""
    monkeypatch.chdir(tmp_path)
    for var in PortVar:
        monkeypatch.delenv(var, raising=False)


def test_backend_port_moves_the_server_and_the_cloud_server_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PortVar.BACKEND, "9000")
    assert APIConfig().port == 9000
    assert ManagedServersConfig().backend_url == "http://host.docker.internal:9000"


def test_other_ports_follow_their_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PortVar.PROVISIONER, "9100")
    monkeypatch.setenv(PortVar.DATABASE_ADMIN, "8182")
    assert ManagedServersConfig().provisioner_url == "http://provisioner:9100"
    assert (DatabaseConfig().admin_url or "").startswith("http://localhost:8182/")


def test_dotenv_is_read_and_the_environment_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("PAI_PORT=9001\n")
    assert env_port(PortVar.BACKEND) == 9001
    monkeypatch.setenv(PortVar.BACKEND, "9002")
    assert env_port(PortVar.BACKEND) == 9002


def test_unset_or_empty_uses_the_default_and_an_explicit_url_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PortVar.BACKEND, "")
    assert env_port(PortVar.BACKEND) == DEFAULT_PORTS[PortVar.BACKEND]
    assert ManagedServersConfig(backend_url="http://pai-api:1234").backend_url == "http://pai-api:1234"


@pytest.mark.parametrize("bad", ["http", "0", "70000", "-1"])
def test_a_bad_port_names_the_variable(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    monkeypatch.setenv(PortVar.BACKEND, bad)
    with pytest.raises(ValueError, match="PAI_PORT"):
        env_port(PortVar.BACKEND)


@pytest.mark.parametrize("name", ["compose.yaml", "compose.dev.yaml", "docker/docker-compose.yml"])
def test_compose_publishes_no_literal_host_port(name: str) -> None:
    text = "\n".join(line.split(" #")[0] for line in (ROOT / name).read_text().splitlines())
    literal = [m for m in re.findall(r'"([^"\s]*:\d+)"', text) if re.match(r"^(\$\{[^}]*\}:|[\d.]+:)?\d+:\d+$", m)]
    assert literal == []


def test_egress_script_uses_the_backend_port_variable() -> None:
    env = {**os.environ, "PAI_PORT": "9000", "PAI_EGRESS_SUBNET": "172.30.0.0/24"}
    script = ROOT / "docker" / "managed-servers-egress.sh"
    out = subprocess.run(["bash", str(script), "print"], capture_output=True, text=True, env=env, check=True)
    assert "--dport 9000 -j ACCEPT" in out.stdout
