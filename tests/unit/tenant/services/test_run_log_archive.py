from types import SimpleNamespace

import pytest

from tenant.models.Run import Run
from tenant.services import run_log_archive as archive

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "text",
    ["é" * 400_000, "line\n" * 10_000],
    ids=["long-multibyte-line", "many-short-lines"],
)
def test_live_tail_is_bounded_without_corrupting_utf8(text):
    tail, truncated = archive.live_tail(text)
    assert len(tail.encode()) <= archive.LIVE_LOG_BYTES
    assert len(tail.splitlines()) <= archive.LIVE_LOG_LINES
    assert text.endswith(tail)
    assert truncated


def test_complete_archive_roundtrips_long_multibyte_lines_and_growth(tenant_db):
    run = Run(name="archive", status="running")
    tenant_db.add(run)
    tenant_db.commit()
    original = "é" * 400_000 + "\nend\n"
    for text in (original, original, original + "final\n"):
        archive.capture_source(tenant_db, run.id, "main", lambda text=text: iter([text]))
        tenant_db.commit()
    assert "".join(archive.iter_archive(tenant_db, run.id)) == original + "final\n"
    assert len(tenant_db.identity_map) <= 1
    tail, truncated = archive.archive_tail(tenant_db, run.id)
    assert truncated and tail.endswith("final\n")
    assert len(tail.encode()) <= archive.LIVE_LOG_BYTES


def test_rotation_retains_every_previously_captured_byte(tenant_db):
    run = Run(name="rotate", status="running")
    tenant_db.add(run)
    tenant_db.commit()
    for text in ("first log\n", "rotated log\n"):
        archive.capture_source(tenant_db, run.id, "main", lambda text=text: iter([text]))
        tenant_db.commit()
    output = "".join(archive.iter_archive(tenant_db, run.id))
    assert "first log\n" in output and "rotated log\n" in output


def test_legacy_download_reads_bounded_sql_slices_without_changing_storage(tenant_db):
    text = "🙂" * 300_000
    run = Run(name="legacy", status="succeeded", stackTrace=text)
    tenant_db.add(run)
    tenant_db.commit()
    chunks = list(archive.iter_legacy(tenant_db, run.id))
    assert "".join(chunks) == text
    assert max(len(chunk.encode()) for chunk in chunks) <= archive.ARCHIVE_CHUNK_BYTES
    tail, truncated = archive.legacy_tail(tenant_db, run.id)
    assert truncated and text.endswith(tail)
    assert len(tail.encode()) <= archive.LIVE_LOG_BYTES
    tenant_db.expire(run)
    assert run.stackTrace == text


def test_kubernetes_stream_closes_response_and_never_preloads():
    from tenant.models.KubernetesManager import KubernetesManager

    class Response:
        closed = False

        def stream(self, amt, decode_content):
            assert amt == archive.ARCHIVE_CHUNK_BYTES
            yield b"\xc3"
            yield b"\xa9\n"

        def close(self):
            self.closed = True

        def release_conn(self):
            pass

    response = Response()
    calls = []

    def read(**kwargs):
        calls.append(kwargs)
        return response

    manager = KubernetesManager.__new__(KubernetesManager)
    manager.v1 = SimpleNamespace(read_namespaced_pod_log=read)
    assert "".join(manager.iter_pod_log("pod", "tenant")) == "é\n"
    assert calls[0]["_preload_content"] is False
    assert response.closed


def test_archive_capture_preserves_early_billing_marker_and_hides_machine_lines(tenant_db):
    from tenant.services.run_log_capture import capture_main

    run = Run(name="facts", status="running")
    tenant_db.add(run)
    tenant_db.commit()
    text = (
        "2026-08-01T10:00:00Z PLAY [web] ****\n"
        + "é" * 400_000
        + "\n2026-08-01T10:01:00Z TAUTO_HOST_FACTS ZXlKbWIyOGlPaUpDWVhJaWZRPT0=\n"
        + "done\n"
    )
    capture_main(tenant_db, run.id, lambda: iter([text]))
    tenant_db.commit()
    output = "".join(archive.iter_archive(tenant_db, run.id))
    assert "é" * 400_000 in output
    assert "TAUTO_HOST_FACTS" not in output
    assert "ZXlKbWIyOGlPaUpDWVhJaWZRPT0=" not in output
    tenant_db.refresh(run)
    assert run.playbook_started is True
    assert run.playbook_started_at is not None


def test_cluster_events_read_under_one_header_in_time_order(tenant_db):
    """Each event is its own source; the reader used to print a "Cluster
    events:" header per event, in hash order."""
    from tenant.services.run_log_capture import capture_event

    run = Run(name="events", status="failed")
    tenant_db.add(run)
    tenant_db.commit()
    archive.capture_source(tenant_db, run.id, "1-main", lambda: iter(["PLAY [all]\n"]))
    for line in (
        "[2026-01-01T00:00:03Z] Warning BackOff: back-off",
        "[2026-01-01T00:00:01Z] Normal Scheduled: assigned",
        "[2026-01-01T00:00:02Z] Normal Pulled: pulled",
    ):
        capture_event(tenant_db, run.id, line)
    capture_event(tenant_db, run.id, "[Tauto · Run failed] see output", source="4-outcome:")
    tenant_db.commit()

    for text in (
        "".join(archive.iter_archive(tenant_db, run.id)),
        archive.archive_tail(tenant_db, run.id)[0],
    ):
        assert text.count("Cluster events:") == 1
        assert text.index("Scheduled") < text.index("Pulled") < text.index("BackOff")
        assert text.rstrip().endswith("[Tauto · Run failed] see output")


def test_removed_container_log_body_is_not_archived_as_output(tenant_db):
    """Suspending a Job to capture its tail makes Kubernetes kill the pod; the
    kubelet then answers the log request 200 with "unable to retrieve container
    logs for containerd://…". Archived, that read as a log rotation followed by
    a Kubernetes error line in the user's output."""
    from tenant.models.KubernetesManager import KubernetesManager

    class Response:
        def stream(self, amt, decode_content):
            yield b"unable to retrieve container logs for containerd://51893fdbf3c1\n"

        def close(self):
            pass

        def release_conn(self):
            pass

    manager = KubernetesManager.__new__(KubernetesManager)
    manager.v1 = SimpleNamespace(read_namespaced_pod_log=lambda **kwargs: Response())
    run = Run(name="gone", status="cancelled")
    tenant_db.add(run)
    tenant_db.commit()
    archive.capture_source(tenant_db, run.id, "1-main", lambda: iter(["Runner: ansible\n"]))
    archive.capture_source(tenant_db, run.id, "1-main", lambda: manager.iter_pod_log("pod", "t"))
    tenant_db.commit()
    assert "".join(archive.iter_archive(tenant_db, run.id)) == "Runner: ansible\n"
