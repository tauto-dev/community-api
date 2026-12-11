"""
The RuntimeClass a run's pod uses (RUNNER_RUNTIME_CLASS).

On the managed cluster, playbooks run under gVisor: a user-space kernel
between the playbook and the node's, so a kernel bug is no way out of the pod.
"""

from __future__ import annotations

import os
from typing import Any

RUNTIME_CLASS_ENV_VAR = "RUNNER_RUNTIME_CLASS"


def runner_runtime_class(execution_target: str | None, vpn_attachment: Any | None) -> str | None:
    """Return the RuntimeClass for a run's pod, or None for the node default (runc).

    Only runs on the managed cluster ("tauto") get it: a customer runner
    cluster may not have the class. A VPN sidecar gVisor cannot run (see
    VpnContainerSpec.gvisor_compatible) keeps the run on runc, with the pod's
    other hardening unchanged.
    """
    runtime_class = os.getenv(RUNTIME_CLASS_ENV_VAR, "").strip()
    if not runtime_class or execution_target != "tauto":
        return None
    if vpn_attachment is not None and not vpn_attachment.gvisor_compatible:
        return None
    return runtime_class
