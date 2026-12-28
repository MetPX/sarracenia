import copy
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sarracenia.config import default_config
from sarracenia.sr import sr_GlobalState


@pytest.mark.parametrize("has_log", [False, True])
def test_stop_with_no_state_directory(tmp_path, monkeypatch, has_log):
    # An earlier run may leave a log even after its state directory is gone.
    # Another process must be present for stop() to reach the foreground check.
    if has_log:
        log_dir = tmp_path / "log"
        log_dir.mkdir()
        (log_dir / "poll_old_01.log").write_text("previous run")

    live_dir = tmp_path / "poll" / "live"
    live_dir.mkdir(parents=True)
    (live_dir / "poll_live_01.pid").write_text("12345")
    (live_dir / "running").touch()

    state = sr_GlobalState.__new__(sr_GlobalState)
    state.user_cache_dir = str(tmp_path)
    state.hostdir = "host"
    state.components = ["poll"]
    state.configs = {"poll": {
        "old": {"options": SimpleNamespace(statehost=False)},
        "live": {"options": copy.deepcopy(default_config()), "instances": 1},
    }}
    state.options = SimpleNamespace(dry_run=True, dangerWillRobinson=False)
    state.procs = {12345: {
        "claimed": False, "cmdline": ["sr3", "foreground", "poll/live"],
        "memory": {"uss": 0, "rss": 0, "vms": 0},
        "cpu": {"user": 0, "system": 0},
    }}
    state.filtered_configurations = [os.path.join("poll", name) for name in ("live", "old")]
    state.leftovers = []
    state.status_active = ["running"]
    state._resolve_brokers = Mock()
    state._check_sanitizing = Mock(return_value=False)
    state._clean_missing_proc_state = Mock()
    signal_pid = Mock()
    monkeypatch.setattr("sarracenia.sr.signal_pid", signal_pid)
    monkeypatch.chdir(tmp_path)

    state._read_states()
    state._read_logs()
    state._resolve()
    assert state.stop() == 0
    assert state.states["poll"]["old"]["instance_pids"] == {}
    assert state.states["poll"]["old"]["has_state"] is False
    assert state.configs["poll"]["old"]["status"] == "new"
    if has_log:
        assert 1 in state.states["poll"]["old"]["logAge"]
    assert state.states["poll"]["live"]["instance_pids"] == {1: 12345}
    assert state._cfg_running_foreground("poll", "live") is True
    signal_pid.assert_not_called()
