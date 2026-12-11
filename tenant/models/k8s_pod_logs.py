"""Cluster events and pod logs for a runner Job."""

import codecs
from collections.abc import Iterable
from datetime import UTC, datetime

from kubernetes import client

from shared.observability.logging import get_logger

# from kubernetes import watch
from tenant.models.k8s_types import (
    CLUSTER_LOG_BANNER,
    MONITOR_REQUEST_TIMEOUT,
    K8sBase,
)
from tenant.services.run_log_archive import (
    ARCHIVE_CHUNK_BYTES,
    LIVE_LOG_BYTES,
    LIVE_LOG_LINES,
    live_tail,
)

logger = get_logger(__name__)

_CONTAINER_LOGS_GONE = "unable to retrieve container logs for "


class PodLogsMixin(K8sBase):
    @staticmethod
    def _event_timestamp(event) -> str:
        ts = (
            getattr(event, "event_time", None)
            or getattr(event, "last_timestamp", None)
            or getattr(event, "first_timestamp", None)
            or getattr(getattr(event, "metadata", None), "creation_timestamp", None)
        )
        return ts.isoformat() if ts else "unknown-time"

    def _list_events(
        self, namespace: str, involved_object_name: str | None
    ) -> tuple[list, str | None]:
        """Return (events, error_notice). error_notice is a formatted event-style
        line describing why listing failed (commonly an RBAC gap) so the failure
        is visible in the run's Cluster Events instead of silently empty."""
        if not involved_object_name:
            return [], None
        try:
            retained = []
            token = None
            retained_bytes = 0
            while True:
                kwargs = dict(
                    namespace=namespace,
                    field_selector=f"involvedObject.name={involved_object_name}",
                    limit=32,
                    _request_timeout=MONITOR_REQUEST_TIMEOUT,
                )
                if token:
                    kwargs["_continue"] = token
                events = self.v1.list_namespaced_event(**kwargs)
                for event in events.items:
                    line = self._format_events([event])
                    if self.event_sink:
                        self.event_sink(line)
                    event.message = live_tail(getattr(event, "message", "") or "")[0]
                    size = len(self._format_events([event]).encode())
                    retained.append((event, size))
                    retained_bytes += size
                    while retained and (
                        retained_bytes > LIVE_LOG_BYTES or len(retained) > LIVE_LOG_LINES
                    ):
                        _, removed = retained.pop(0)
                        retained_bytes -= removed
                token = getattr(getattr(events, "metadata", None), "_continue", None)
                if not isinstance(token, str) or not token:
                    break
            return (
                sorted(
                    (item[0] for item in retained), key=lambda event: self._event_timestamp(event)
                ),
                None,
            )
        except client.ApiException as e:
            reason = getattr(e, "reason", None) or str(e)
            logger.warning(
                "run.events_list_failed",
                involved_object_name=involved_object_name,
                namespace=namespace,
                reason=reason,
            )
            notice = (
                f"[{datetime.now(UTC).isoformat()}] Warning EventListingFailed: "
                f"could not list cluster events ({reason}) — the cluster service "
                "account may lack 'list events' RBAC"
            )
            return [], notice

    def _collect_relevant_events(
        self,
        namespace: str,
        job_name: str,
        pod_name: str | None,
    ) -> tuple[list, list[str]]:
        """Return (deduplicated events, listing-error notice lines)."""
        seen: set[tuple[str, str, str]] = set()
        collected = []
        notices: list[str] = []
        for target in [job_name, pod_name]:
            events, notice = self._list_events(namespace, target)
            if notice and notice not in notices:
                notices.append(notice)
            for event in events:
                key = (
                    self._event_timestamp(event),
                    getattr(event, "reason", ""),
                    getattr(event, "message", ""),
                )
                if key in seen:
                    continue
                seen.add(key)
                collected.append(event)
        return collected, notices

    @staticmethod
    def _format_events(events: Iterable) -> str:
        lines: list[str] = []
        for event in events:
            event_type = getattr(event, "type", "Normal")
            reason = getattr(event, "reason", "Unknown")
            message = getattr(event, "message", "")
            ts = PodLogsMixin._event_timestamp(event)
            lines.append(f"[{ts}] {event_type} {reason}: {message}")
        return "\n".join(lines)

    def _build_cluster_logs(
        self,
        reason: str,
        events: Iterable,
        extra: str | None = None,
    ) -> str:
        event_block = self._format_events(events)
        parts = [CLUSTER_LOG_BANNER, f"Reason: {reason}"]
        if extra:
            parts.append(extra)
        if event_block:
            parts.extend(["", "Cluster events:", event_block])
        else:
            parts.append("No cluster events were reported.")
        return live_tail("\n".join(parts))[0]

    def _safe_read_pod_log(
        self, pod_name: str, namespace: str, container: str | None = None
    ) -> str:
        try:
            return self._live_pod_log(pod_name, namespace, container)
        except client.ApiException as log_error:
            return f"Could not retrieve container logs: {log_error.reason}"
        except Exception as e:
            return f"Error retrieving container logs: {str(e)}"

    def get_vpn_sidecar_logs(self, pod_name: str, namespace: str, sidecar_name: str) -> str:
        """Fetch VPN sidecar container logs for inclusion in the Run log.

        Returns "" on any failure (e.g. 400 while the container is still
        starting) so callers can retry on the next poll instead of caching an
        error string as the sidecar output.
        """
        try:
            return self._live_pod_log(pod_name, namespace, sidecar_name)
        except Exception:
            return ""

    def _live_pod_log(self, pod_name, namespace, container):
        tail = ""
        for part in self.iter_pod_log(pod_name, namespace, container, live=True):
            tail = live_tail(tail + part)[0]
        return tail

    def iter_pod_log(
        self, pod_name: str, namespace: str, container: str | None = None, *, live=False
    ):
        """Stream the complete available source without urllib3 preloading it."""
        kwargs = dict(
            name=pod_name,
            namespace=namespace,
            timestamps=True,
            _preload_content=False,
            _request_timeout=MONITOR_REQUEST_TIMEOUT,
        )
        if container:
            kwargs["container"] = container
        if live:
            kwargs.update(limit_bytes=LIVE_LOG_BYTES + 4, tail_lines=LIVE_LOG_LINES + 1)
        response = self.v1.read_namespaced_pod_log(**kwargs)
        decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore" if live else "replace")
        try:
            started = False
            for data in response.stream(amt=ARCHIVE_CHUNK_BYTES, decode_content=True):
                text = decoder.decode(data)
                if not started and text.startswith(_CONTAINER_LOGS_GONE):
                    # Once a container is removed (a suspended Job's pod is
                    # killed) the kubelet answers 200 with this body instead of
                    # logs. It is no output: yield nothing, keep what we have.
                    return
                started = started or bool(text)
                yield text
            yield decoder.decode(b"", final=True)
        finally:
            response.close()
            response.release_conn()
