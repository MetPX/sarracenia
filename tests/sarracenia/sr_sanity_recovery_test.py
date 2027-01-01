"""sanity() must finish stopping strays and hung processes before it starts replacements."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import sarracenia.sr as sr


@pytest.fixture
def recovery():
    state = sr.sr_GlobalState.__new__(sr.sr_GlobalState)
    state.leftovers = []
    state._action_all_configs = True
    state.flux = {}
    state.please_stop = False
    state.options = SimpleNamespace(dry_run=False)
    state.filtered_configurations = ['flow/recovery']
    state.configs = {'flow': {'recovery': {'status': 'missing', 'instances': 1}}}
    state.states = {'flow': {'recovery': {'hung_instances': [], 'instance_pids': {}}}}
    state.missing = [['flow', 'recovery', 1]]
    state.strays = {123: 'python3 instance.py --no 1 start flow/recovery'}
    state.procs = {123: {'create_time': 10.0}}
    events = []
    state.events = events

    def stop_pids(pids, **kw):
        events.append(('stop', sorted(pids), kw))
        return (set(pids), set(), set())

    state._stop_pids = Mock(side_effect=stop_pids)
    state._tag_sanity = Mock()
    state._find_component_path = Mock(return_value='instance.py')
    state._find_missing_instances = Mock()
    state._clean_missing_proc_state = Mock()
    state._read_states = Mock()
    state._resolve = Mock()
    state._read_procs = Mock()
    state._start_missing = Mock(side_effect=lambda: events.append('start'))
    return state


def test_stray_is_stopped_before_replacement_starts(recovery):
    recovery.sanity()

    assert recovery.events == [('stop', [123], {'kill': True}), 'start']
    recovery._tag_sanity.assert_called_with(ending=True)


def test_existing_replacement_is_not_touched(recovery):
    recovery.configs['flow']['recovery']['status'] = 'running'
    recovery.states['flow']['recovery']['instance_pids'] = {1: 456}
    recovery.missing = []
    recovery.procs[456] = {'create_time': 20.0}

    recovery.sanity()

    assert recovery.events == [('stop', [123], {'kill': True})]
    assert recovery.states['flow']['recovery']['instance_pids'] == {1: 456}
    recovery._start_missing.assert_not_called()


def test_hung_instance_and_stray_are_stopped_together_first(recovery):
    recovery.states['flow']['recovery'] = {'hung_instances': [1], 'instance_pids': {1: 789}}
    recovery.procs[789] = {'create_time': 30.0}

    recovery.sanity()

    assert recovery.events == [('stop', [123, 789], {'kill': True}), 'start']


def test_no_replacement_while_a_process_survives(recovery):
    recovery._stop_pids = Mock(return_value=(set(), set(), {123}))

    recovery.sanity()

    recovery._start_missing.assert_not_called()
    recovery._tag_sanity.assert_called_with(ending=True)


def test_dry_run_does_not_stop_or_start(recovery):
    recovery.options.dry_run = True

    recovery.sanity()

    recovery._stop_pids.assert_not_called()
    recovery._start_missing.assert_not_called()


def test_nothing_to_stop_still_starts_missing(recovery):
    recovery.strays = {}

    recovery.sanity()

    recovery._stop_pids.assert_not_called()
    assert recovery.events == ['start']
