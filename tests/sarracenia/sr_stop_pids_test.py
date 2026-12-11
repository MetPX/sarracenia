"""Tests for sr_GlobalState._stop_pids: SIGTERM, wait, optional SIGKILL, three result sets."""

import subprocess
import sys
import time

import psutil
import pytest

import sarracenia.sr as sr

OBEYS = "import time; time.sleep(60)"
IGNORES_TERM = ("import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "print('ready', flush=True); time.sleep(60)")


@pytest.fixture
def state():
    s = sr.sr_GlobalState.__new__(sr.sr_GlobalState)
    s.procs = {}
    return s


@pytest.fixture
def spawn(state):
    children = []

    def _spawn(code, wait_ready=False):
        child = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, text=True)
        children.append(child)
        if wait_ready:
            assert child.stdout.readline().strip() == 'ready'
        state.procs[child.pid] = {'create_time': psutil.Process(child.pid).create_time()}
        return child

    yield _spawn
    for child in children:
        if child.poll() is None:
            child.kill()
        child.wait()
        child.stdout.close()


def test_term_is_enough(state, spawn):
    child = spawn(OBEYS)
    stopped, killed, survivors = state._stop_pids([child.pid], kill=True, max_wait=5)
    assert (stopped, killed, survivors) == ({child.pid}, set(), set())
    assert child.wait(timeout=1) == -15


def test_escalates_to_kill_after_wait(state, spawn):
    child = spawn(IGNORES_TERM, wait_ready=True)
    start = time.monotonic()
    stopped, killed, survivors = state._stop_pids([child.pid], kill=True, max_wait=1)
    assert (stopped, killed, survivors) == (set(), {child.pid}, set())
    assert child.wait(timeout=1) == -9
    assert time.monotonic() - start >= 1


def test_kill_disabled_gives_up_after_wait(state, spawn):
    child = spawn(IGNORES_TERM, wait_ready=True)
    start = time.monotonic()
    stopped, killed, survivors = state._stop_pids([child.pid], kill=False, max_wait=1)
    assert (stopped, killed, survivors) == (set(), set(), {child.pid})
    assert child.poll() is None
    assert 1 <= time.monotonic() - start < 3


def test_mixed_pids_are_classified_separately(state, spawn):
    polite = spawn(OBEYS)
    stubborn = spawn(IGNORES_TERM, wait_ready=True)
    stopped, killed, survivors = state._stop_pids([polite.pid, stubborn.pid], kill=True, max_wait=1)
    assert (stopped, killed, survivors) == ({polite.pid}, {stubborn.pid}, set())


def test_already_gone_pid_counts_as_stopped(state, spawn):
    child = spawn("pass")
    child.wait()
    stopped, killed, survivors = state._stop_pids([child.pid], kill=True, max_wait=1)
    assert (stopped, killed, survivors) == ({child.pid}, set(), set())


def test_reused_pid_is_not_signalled(state, spawn):
    child = spawn(OBEYS)
    state.procs[child.pid]['create_time'] -= 100
    assert state._stop_pids([child.pid], kill=True, max_wait=1) == (set(), set(), set())
    assert child.poll() is None


def test_unsignallable_pid_is_a_survivor(state, spawn, monkeypatch):
    child = spawn(OBEYS)

    def denied(self, sig):
        raise psutil.AccessDenied(pid=self.pid)

    monkeypatch.setattr(psutil.Process, 'send_signal', denied)
    stopped, killed, survivors = state._stop_pids([child.pid], kill=True, max_wait=1)
    assert (stopped, killed, survivors) == (set(), set(), {child.pid})
    assert child.poll() is None


def test_empty_input(state):
    assert state._stop_pids([], kill=True, max_wait=1) == (set(), set(), set())
