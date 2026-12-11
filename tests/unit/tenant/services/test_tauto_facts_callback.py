"""The runner's tauto_facts callback, run against a stubbed Ansible base class.

Ansible is not an API dependency (it lives in the runner image), so the plugin
is loaded from its file with ``ansible.plugins.callback`` faked in sys.modules.
"""

import base64
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

PLUGIN = Path(__file__).parents[4] / "tenant/ansible_plugins/callback/tauto_facts.py"


class _Display:
    def __init__(self):
        self.lines: list[str] = []

    def display(self, line):
        self.lines.append(line)


class _CallbackBase:
    def __init__(self):
        self._display = _Display()


@pytest.fixture
def plugin(monkeypatch):
    callback_mod = types.ModuleType("ansible.plugins.callback")
    callback_mod.CallbackBase = _CallbackBase
    for name in ("ansible", "ansible.plugins"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "ansible.plugins.callback", callback_mod)
    spec = importlib.util.spec_from_file_location("tauto_facts_under_test", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.CallbackModule()


def _result(host, task, *, changed=False, action="ansible.builtin.copy"):
    return types.SimpleNamespace(
        _host=types.SimpleNamespace(get_name=lambda: host),
        _task=types.SimpleNamespace(action=action, get_name=lambda: task),
        _result={"changed": changed},
    )


class _Stats:
    processed = {"web": 1, "db": 1}

    def summarize(self, host):
        return {"ok": 1, "changed": 1 if host == "web" else 0}


def _payloads(cb):
    return {
        p["host"]: p
        for p in (json.loads(base64.b64decode(line.split()[1])) for line in cb._display.lines)
        if "host" in p
    }


def test_emits_changed_task_names_once_per_host(plugin):
    plugin.v2_runner_on_ok(_result("web", "template nginx.conf", changed=True))
    plugin.v2_runner_on_ok(_result("web", "template nginx.conf", changed=True))  # loop item
    plugin.v2_runner_on_ok(_result("web", "ping"))
    plugin.v2_runner_on_ok(_result("db", "ping"))

    plugin.v2_playbook_on_stats(_Stats())

    payloads = _payloads(plugin)
    assert payloads["web"]["changed_tasks"] == ["template nginx.conf"]
    assert payloads["db"]["changed_tasks"] == []


def test_caps_the_changed_task_list(plugin):
    for i in range(80):
        plugin.v2_runner_on_ok(_result("web", f"task {i} " + "x" * 300, changed=True))

    plugin.v2_playbook_on_stats(_Stats())

    tasks = _payloads(plugin)["web"]["changed_tasks"]
    assert len(tasks) == 50
    assert all(len(t) <= 200 for t in tasks)
