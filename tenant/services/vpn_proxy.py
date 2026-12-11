"""SSH through a VPN sidecar's SOCKS5 proxy: the ProxyCommand wrapper and its env."""

import re

_SOCKS5_PROXY_RE = re.compile(r"^[A-Za-z0-9.\-]+:\d{1,5}$")

# Path where the VPN SSH ProxyCommand wrapper is mounted in the main container.
VPN_PROXY_SCRIPT_PATH = "/home/ansible/vpn-proxy.sh"

# SSH ProxyCommand wrapper: tunnels stdio to $1:$2 through the VPN sidecar's
# SOCKS5 proxy. Raw nc failures ("SOCKSv5 error: General SOCKS server failure")
# are opaque in Ansible's UNREACHABLE output, so wrap them in a plain
# host-unreachable message; stdout is the SSH data channel and must stay clean.
_VPN_PROXY_SCRIPT_TEMPLATE = """#!/bin/sh
host="$1"; port="$2"
err="/tmp/vpn-proxy-$$.err"
nc -X 5 -x {socks5_proxy} "$host" "$port" 2>"$err"
rc=$?
if [ "$rc" -ne 0 ]; then
  detail=$(tr '\\n' ' ' < "$err" 2>/dev/null)
  echo "Host unreachable through the VPN tunnel: cannot open $host:$port via the connected network. The target is offline, not joined to the VPN, or blocked by its ACLs. ($detail)" >&2
fi
rm -f "$err"
exit "$rc"
"""


def _render_vpn_proxy_script(socks5_proxy: str) -> str:
    """Render the SOCKS5 ProxyCommand wrapper script for the given proxy address."""
    if not _SOCKS5_PROXY_RE.fullmatch(socks5_proxy):
        raise ValueError(f"Invalid SOCKS5 proxy address: {socks5_proxy!r}")
    return _VPN_PROXY_SCRIPT_TEMPLATE.format(socks5_proxy=socks5_proxy)


def _build_socks5_ssh_args_export(socks5_proxy: str) -> str:
    """Shell fragment exporting ANSIBLE_SSH_ARGS to route SSH through a SOCKS5 proxy.

    Needed for userspace VPNs (Tailscale userspace-networking): tunnel hosts are
    only reachable through the sidecar's SOCKS5 proxy, and Ansible must be told
    to use it. Note this replaces Ansible's default ControlMaster ssh args, so
    connection multiplexing is disabled on VPN runs.
    """
    if not _SOCKS5_PROXY_RE.fullmatch(socks5_proxy):
        raise ValueError(f"Invalid SOCKS5 proxy address: {socks5_proxy!r}")
    # Fail fast with an actionable message when the image ships BusyBox nc
    # (no SOCKS support) — otherwise every host fails with a cryptic
    # "nc: unrecognized option: X" usage dump.
    nc_guard = (
        "if ! nc -h 2>&1 | grep -q -- '-X'; then "
        "echo 'ERROR: runner image nc lacks SOCKS support (netcat-openbsd missing) — "
        "rebuild the Ansible runner image from docker/ansible-runner.Dockerfile'; exit 1; fi; "
    )
    ssh_args = f'-o ProxyCommand="sh {VPN_PROXY_SCRIPT_PATH} %h %p" -o StrictHostKeyChecking=no'
    return f"{nc_guard}export ANSIBLE_SSH_ARGS='{ssh_args}'; "
