"""
tauto_facts — Ansible callback plugin.

Baked into the Tauto runner image and enabled per run via
``ANSIBLE_CALLBACKS_ENABLED=timer,tauto_facts`` +
``ANSIBLE_CALLBACK_PLUGINS=/opt/ansible-plugins/callback``.

At the end of the run this prints one line per host the play touched::

    TAUTO_HOST_FACTS <base64(json)>
        json = {"host": "<inventory_hostname>", "facts": {...}, "stats": {...},
                "changed_tasks": [...]}

``facts`` is empty when the play skipped gather_facts; ``stats`` is the host's
PLAY RECAP (ok, changed, failures, unreachable, skipped, rescued, ignored);
``changed_tasks`` names the tasks that changed the host (in check mode: would
change it), deduplicated and capped. Task names already appear in the log's
``TASK [...]`` lines, so this carries nothing the log does not.
When the runner exports ``TAUTO_SCM_REVISION`` (the cloned commit), one more
line carries ``{"scm_revision": "<sha>"}``.

``tenant.services.host_facts`` and ``tenant.services.run_results`` parse those
lines back out of the persisted run log.

The fact dict is trimmed to ``_WHITELIST`` here, at the source: it must never
carry ``ansible_env`` or any other credential-bearing var off the runner.
"""

from __future__ import annotations

import base64
import json
import os

from ansible.plugins.callback import CallbackBase

DOCUMENTATION = r"""
    name: tauto_facts
    type: aggregate
    short_description: Emit host facts and recap stats as a single base64 line per host
    description:
        - Collects C(ansible_facts) from setup/gather_facts tasks and prints one
          TAUTO_HOST_FACTS line per host (facts + recap stats) in the stats phase.
    requirements:
        - enable in configuration
"""

# Keys kept from the gathered facts. Anything not here never leaves the runner.
_WHITELIST = (
    "distribution",
    "distribution_version",
    "distribution_major_version",
    "distribution_release",
    "os_family",
    "kernel",
    "architecture",
    "fqdn",
    "hostname",
    "uptime_seconds",
    "pkg_mgr",
    "service_mgr",
    "virtualization_type",
    "python_version",
    "default_ipv4",
    "tailscale0",
)

# A drift report lists task names, not a full trace: cap what one host sends.
_MAX_CHANGED_TASKS = 50
_MAX_TASK_NAME = 200

_SETUP_ACTIONS = {
    "setup",
    "gather_facts",
    "ansible.builtin.setup",
    "ansible.builtin.gather_facts",
    "ansible.legacy.setup",
}


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "tauto_facts"
    CALLBACK_NEEDS_ENABLED = True

    def __init__(self):
        super().__init__()
        self._facts_by_host: dict[str, dict] = {}
        self._changed_by_host: dict[str, list[str]] = {}

    def v2_runner_on_ok(self, result):
        action = getattr(result._task, "action", "") or ""
        data = result._result or {}
        if data.get("changed"):
            changed = self._changed_by_host.setdefault(result._host.get_name(), [])
            name = (result._task.get_name() or action)[:_MAX_TASK_NAME]
            if name not in changed and len(changed) < _MAX_CHANGED_TASKS:
                changed.append(name)
        gathered = data.get("ansible_facts")
        if action in _SETUP_ACTIONS and isinstance(gathered, dict):
            self._facts_by_host[result._host.get_name()] = gathered

    def _emit(self, payload: dict) -> None:
        blob = base64.b64encode(json.dumps(payload, default=str, sort_keys=True).encode()).decode()
        self._display.display(f"TAUTO_HOST_FACTS {blob}")

    def v2_playbook_on_stats(self, stats):
        hosts = sorted(set(stats.processed) | set(self._facts_by_host))
        for host in hosts:
            gathered = self._facts_by_host.get(host, {})
            trimmed: dict = {}
            for key in _WHITELIST:
                # setup returns keys with and without the ansible_ prefix
                # depending on the collection/version — accept either.
                for candidate in (key, f"ansible_{key}"):
                    if candidate in gathered:
                        trimmed[key] = gathered[candidate]
                        break
            self._emit(
                {
                    "host": host,
                    "facts": trimmed,
                    "stats": stats.summarize(host),
                    "changed_tasks": self._changed_by_host.get(host, []),
                }
            )
        revision = os.environ.get("TAUTO_SCM_REVISION", "").strip()
        if revision:
            self._emit({"scm_revision": revision})
