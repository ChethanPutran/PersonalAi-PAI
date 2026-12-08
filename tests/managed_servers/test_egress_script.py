"""docker/managed-servers-egress.sh: parses, prints one rule list, never touches iptables unless asked as root."""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "docker" / "managed-servers-egress.sh"


def run(*args, **env):
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env={**os.environ, **env})


def test_script_is_valid_bash_and_executable():
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0
    assert os.access(SCRIPT, os.X_OK)


def test_print_lists_the_policy_without_changing_anything():
    out = run("print", "--backend-port", "8123", PAI_EGRESS_SUBNET="172.30.0.0/24")
    assert out.returncode == 0, out.stderr
    rules = out.stdout.strip().splitlines()
    assert all(r.startswith("iptables -I ") and "--comment pai-managed-servers" in r for r in rules)
    text = out.stdout
    for dest in ("169.254.0.0/16", "10.0.0.0/8", "192.168.0.0/16", "100.64.0.0/10", "-d 172.30.0.0/24"):
        assert f"-d {dest.removeprefix('-d ')} -j DROP" in text, dest              # LAN, metadata, other servers
    assert "-p tcp --dport 8123 -j ACCEPT" in text                                 # only the backend port on the host
    assert rules[-1].startswith("iptables -I INPUT") and "-j DROP" in rules[-1]


def test_bad_input_is_refused_and_apply_needs_root():
    assert run("print", "--backend-port", "80; reboot").returncode == 2
    assert run("explode").returncode == 2
    if os.geteuid() != 0:
        assert run("apply", PAI_EGRESS_SUBNET="172.30.0.0/24").returncode == 1
