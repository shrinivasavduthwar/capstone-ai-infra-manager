"""The node sequence in core/actions.py, with fake Kubernetes and ASG clients that only
record calls. Checks the ORDER and the decrement flag, without any cluster or AWS.
"""

from types import SimpleNamespace as NS

import pytest
from kubernetes import client

from core import actions


class FakeCore:
    def __init__(self, ready):
        self.ready, self.calls = ready, []

    def read_node(self, name):
        if self.ready is None:
            raise client.ApiException(status=404)
        return NS(status=NS(conditions=[NS(type="Ready", status="True" if self.ready else "Unknown")]))

    def list_pod_for_all_namespaces(self, field_selector):
        return NS(items=[])                      # nothing left to evict

    def patch_node(self, name, body):
        self.calls.append(("cordon", name))

    def delete_node(self, name):
        self.calls.append(("delete_node", name))


class FakeASG:
    def __init__(self):
        self.calls = []

    def terminate_instance_in_auto_scaling_group(self, InstanceId, ShouldDecrementDesiredCapacity):
        self.calls.append(("terminate", InstanceId, ShouldDecrementDesiredCapacity))


@pytest.fixture
def fakes(monkeypatch):
    def make(ready):
        core, asg = FakeCore(ready), FakeASG()
        monkeypatch.setattr(actions, "core_api", lambda: core)
        monkeypatch.setattr(actions, "asg_client", lambda: asg)
        return core, asg
    return make


STATE = {"asg_desired": 1, "asg_instances": ["i-1"]}


def test_replace_ready_node_drains_terminates_without_decrement_then_deletes(fakes):
    core, asg = fakes(ready=True)
    msg = actions.do_replace_node({"instance_id": "i-1"}, STATE)
    assert core.calls == [("cordon", "i-1"), ("delete_node", "i-1")]
    assert asg.calls == [("terminate", "i-1", False)]          # ASG launches a replacement
    assert "drained" in msg and "replacement launches" in msg


def test_replace_dead_node_skips_drain(fakes):
    core, asg = fakes(ready=False)
    msg = actions.do_replace_node({"instance_id": "i-1"}, STATE)
    assert core.calls == [("delete_node", "i-1")]                # no cordon / evictions
    assert asg.calls == [("terminate", "i-1", False)]
    assert "not drained" in msg


def test_replace_instance_without_node_object(fakes):
    core, asg = fakes(ready=None)                               # never joined (node_missing)
    actions.do_replace_node({"instance_id": "i-1"}, STATE)
    assert core.calls == [] and asg.calls == [("terminate", "i-1", False)]


def test_replace_already_terminated_worker_only_deletes_stale_node(fakes):
    core, asg = fakes(ready=False)
    msg = actions.do_replace_node({"instance_id": "i-old"}, {**STATE, "asg_former_instances": ["i-old"]})
    assert asg.calls == []                                       # nothing left to terminate
    assert core.calls == [("delete_node", "i-old")] and "stale Node object deleted" in msg


def test_scale_down_with_target_removes_exactly_that_worker_and_decrements(fakes):
    core, asg = fakes(ready=True)
    msg = actions.do_scale_nodes({"delta": -1, "instance_id": "i-1"}, STATE)
    assert asg.calls == [("terminate", "i-1", True)]
    assert ("delete_node", "i-1") in core.calls and "desired 1 -> 0" in msg
