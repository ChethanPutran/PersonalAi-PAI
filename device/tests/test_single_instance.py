import os
import subprocess
import sys

import pytest

from pai_device.single_instance import AgentAlreadyRunning, InstanceLock

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="flock is POSIX only")


def test_second_lock_on_same_state_dir_is_refused(tmp_path):
    with InstanceLock(tmp_path):
        with pytest.raises(AgentAlreadyRunning) as e:
            InstanceLock(tmp_path).acquire()
        assert e.value.pid == os.getpid()
        assert "already running" in str(e.value)


def test_lock_is_free_after_release(tmp_path):
    InstanceLock(tmp_path).acquire().release()
    with InstanceLock(tmp_path):
        pass


def test_different_state_dirs_do_not_conflict(tmp_path):
    with InstanceLock(tmp_path / "a"), InstanceLock(tmp_path / "b"):
        pass


def test_lock_is_released_when_the_holder_dies(tmp_path):
    code = (
        "import sys,time; from pai_device.single_instance import InstanceLock; "
        "InstanceLock(sys.argv[1]).acquire(); print('held',flush=True); time.sleep(60)"
    )
    p = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "held"
        with pytest.raises(AgentAlreadyRunning) as e:
            InstanceLock(tmp_path).acquire()
        assert e.value.pid == p.pid
    finally:
        p.kill()
        p.wait()
    with InstanceLock(tmp_path):  # killed holder leaves no stale lock
        pass
