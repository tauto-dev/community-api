"""Inbound webhooks and the provisioning callback: what starts a run, and what doesn't."""

import hashlib
import hmac
import json
from types import SimpleNamespace

import pytest

from tenant.models.Host import Host
from tenant.models.InboundWebhook import InboundWebhook
from tenant.models.Inventory import Inventory
from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.services import inbound_webhooks, provisioning_callback
from tenant.services.inbound_webhooks import (
    Outcome,
    Push,
    handle_delivery,
    parse_push,
    push_launch,
    same_repository,
)
from tenant.services.run_overrides import PushOverrides, RunOverrides

pytestmark = pytest.mark.unit

NS = "tenant-a"
SECRET = "s3cret-value"
HOOK = "h" * 32
SHA = "a" * 40
PUSH = {
    "ref": "refs/heads/main",
    "after": SHA,
    "repository": {
        "full_name": "acme/infra",
        "clone_url": "https://github.com/acme/infra.git",
        "ssh_url": "git@github.com:acme/infra.git",
    },
    "commits": [{"message": "never forwarded"}],
}


@pytest.fixture
def hook(tenant_db, monkeypatch):
    play = Play(name="deploy")
    tenant_db.add(play)
    tenant_db.flush()
    row = InboundWebhook(
        name="gh",
        hook_id=HOOK,
        provider="github",
        secret=inbound_webhooks.seal(tenant_db, SECRET),
        play_id=play.id,
        branch="main",
    )
    tenant_db.add(row)
    tenant_db.commit()
    started = []

    def fake_start(db, namespace, hook, push):
        started.append(push.vars())
        return Outcome(202, "Run started", "job-1")

    monkeypatch.setattr(inbound_webhooks, "_start", fake_start)
    return row, started


def _github(body: bytes, event="push", delivery="d-1", secret=SECRET):
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {
        "x-hub-signature-256": signature,
        "x-github-event": event,
        "x-github-delivery": delivery,
    }


def _deliver(db, headers, body):
    return handle_delivery(db, NS, HOOK, headers, body).status_code


def test_a_signed_push_on_the_branch_starts_one_run(tenant_db, hook):
    _, started = hook
    body = json.dumps(PUSH).encode()

    outcome = handle_delivery(tenant_db, NS, HOOK, _github(body), body)

    assert (outcome.status_code, outcome.run_name) == (202, "job-1")
    assert started == [
        {
            "tauto_webhook_provider": "github",
            "tauto_webhook_event": "push",
            "tauto_webhook_ref": "refs/heads/main",
            "tauto_webhook_branch": "main",
            "tauto_webhook_sha": SHA,
            "tauto_webhook_repository": "acme/infra",
        }
    ]
    assert "commits" not in json.dumps(started)
    # The same delivery again starts nothing.
    assert _deliver(tenant_db, _github(body), body) == 200
    assert len(started) == 1


@pytest.mark.parametrize(
    "headers",
    [{}, {"x-hub-signature-256": "sha256=00", "x-github-event": "push"}],
)
def test_unsigned_or_badly_signed_deliveries_are_refused(tenant_db, hook, headers):
    _, started = hook
    body = json.dumps(PUSH).encode()

    assert _deliver(tenant_db, headers, body) == 401
    assert started == []


def test_signed_with_another_secret_is_refused(tenant_db, hook):
    body = json.dumps(PUSH).encode()
    assert _deliver(tenant_db, _github(body, secret="other"), body) == 401


def test_ping_other_events_and_other_branches_start_nothing(tenant_db, hook):
    _, started = hook
    body = json.dumps(PUSH).encode()
    other = json.dumps({**PUSH, "ref": "refs/heads/feature"}).encode()

    assert _deliver(tenant_db, _github(body, "ping"), body) == 200
    assert _deliver(tenant_db, _github(body, "issues"), body) == 202
    assert _deliver(tenant_db, _github(other, delivery="d-2"), other) == 202
    assert started == []


def test_unknown_or_disabled_webhooks_look_the_same(tenant_db, hook):
    row, _ = hook
    body = json.dumps(PUSH).encode()
    assert handle_delivery(tenant_db, NS, "x" * 32, _github(body), body).status_code == 404
    row.enabled = False
    tenant_db.commit()
    assert _deliver(tenant_db, _github(body), body) == 404


def _hmac(body: bytes, secret=SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _use(row, db, provider, branch="main"):
    row.provider, row.branch = provider, branch
    db.commit()


def test_a_deleted_branch_starts_nothing(tenant_db, hook):
    _, started = hook
    body = json.dumps({**PUSH, "after": "0" * 40, "deleted": True}).encode()

    outcome = handle_delivery(tenant_db, NS, HOOK, _github(body), body)

    assert (outcome.status_code, outcome.message) == (202, "Branch deleted, nothing to run")
    assert started == []


BITBUCKET_CLOUD = {
    "repository": {
        "full_name": "acme/infra",
        "links": {"html": {"href": "https://bitbucket.org/acme/infra"}},
    },
    "push": {
        "changes": [
            {"new": {"type": "tag", "name": "v1", "target": {"hash": "b" * 40}}},
            {"new": None, "old": {"type": "branch", "name": "main"}, "closed": True},
            {"new": {"type": "branch", "name": "main", "target": {"hash": SHA}}},
        ]
    },
}
BITBUCKET_DC = {
    "eventKey": "repo:refs_changed",
    "repository": {"slug": "infra", "project": {"key": "OPS"}},
    "changes": [
        {"ref": {"id": "refs/tags/v1", "displayId": "v1", "type": "TAG"}, "toHash": "c" * 40},
        {
            "ref": {"id": "refs/heads/main", "displayId": "main", "type": "BRANCH"},
            "toHash": SHA,
            "type": "UPDATE",
        },
    ],
}


@pytest.mark.parametrize(
    ("event", "payload", "delivery_header"),
    [
        ("repo:push", BITBUCKET_CLOUD, "x-request-uuid"),
        ("repo:refs_changed", BITBUCKET_DC, "x-request-id"),
    ],
)
def test_bitbucket_cloud_and_data_center_pushes_start_a_run(
    tenant_db, hook, event, payload, delivery_header
):
    row, started = hook
    _use(row, tenant_db, "bitbucket")
    body = json.dumps(payload).encode()
    headers = {"x-hub-signature": _hmac(body), "x-event-key": event, delivery_header: "u-1"}

    assert _deliver(tenant_db, headers, body) == 202
    assert [(v["tauto_webhook_branch"], v["tauto_webhook_sha"]) for v in started] == [("main", SHA)]
    assert _deliver(tenant_db, headers, body) == 200  # the same delivery again
    assert _deliver(tenant_db, {**headers, "x-hub-signature": _hmac(body, "no")}, body) == 401
    ping = {**headers, "x-event-key": "diagnostics:ping"}
    assert _deliver(tenant_db, ping, body) == 200
    assert len(started) == 1


def test_a_bitbucket_branch_deletion_starts_nothing(tenant_db, hook):
    row, started = hook
    _use(row, tenant_db, "bitbucket")
    payload = {"push": {"changes": [BITBUCKET_CLOUD["push"]["changes"][1]]}}
    body = json.dumps(payload).encode()
    headers = {"x-hub-signature": _hmac(body), "x-event-key": "repo:push"}

    assert _deliver(tenant_db, headers, body) == 202
    assert started == []


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        ({"x-tauto-token": SECRET}, 202),
        ({"x-tauto-token": "nope"}, 401),
        ({}, 401),
        ({"x-tauto-signature": "sha256=00", "x-tauto-token": SECRET}, 401),
    ],
)
def test_generic_takes_a_token_or_an_hmac(tenant_db, hook, headers, code):
    row, started = hook
    _use(row, tenant_db, "generic")
    body = json.dumps({"branch": "main", "commit": SHA}).encode()

    assert _deliver(tenant_db, headers, body) == code
    signed = {"x-tauto-signature": _hmac(body), "x-tauto-delivery": "g-1"}
    assert _deliver(tenant_db, signed, body) == 202
    assert started[-1]["tauto_webhook_sha"] == SHA


def test_a_generic_push_without_branch_passes_only_the_star_glob(tenant_db, hook):
    row, started = hook
    body = b"{}"
    _use(row, tenant_db, "generic", branch="main")
    assert _deliver(tenant_db, {"x-tauto-token": SECRET}, body) == 202
    assert started == []
    _use(row, tenant_db, "generic", branch="*")
    assert _deliver(tenant_db, {"x-tauto-token": SECRET}, body) == 202
    assert started[0]["tauto_webhook_branch"] == ""


@pytest.mark.parametrize(
    ("project", "urls", "repository", "same"),
    [
        ("https://github.com/acme/infra.git", ["https://github.com/acme/infra.git"], "", True),
        ("https://github.com/Acme/Infra", ["git@github.com:acme/infra.git"], "", True),
        ("https://bot:tok@github.com/acme/infra.git/", ["https://github.com/acme/infra"], "", True),
        ("https://github.com/acme/infra.git", ["https://github.com/acme/other.git"], "", False),
        ("https://gitlab.com/acme/infra.git", ["https://github.com/acme/infra.git"], "", False),
        (
            "https://bb.example.com/scm/ops/infra.git",
            ["ssh://git@bb.example.com:7999/ops/infra.git"],
            "",
            True,
        ),
        ("https://bb.example.com/scm/ops/infra.git", [], "OPS/infra", True),
        ("https://bb.example.com/scm/ops/infra.git", [], "infra", False),
        ("", ["https://github.com/acme/infra.git"], "", False),
    ],
)
def test_same_repository(project, urls, repository, same):
    push = Push(provider="github", repository=repository, repo_urls=tuple(urls))
    assert same_repository(project, push) is same


def _launch_play(locked=(), url="https://github.com/acme/infra.git"):
    project = SimpleNamespace(url=url, branch="main")
    return SimpleNamespace(locked_launch_options=list(locked), project=project)


def test_push_launch_pins_the_commit_of_the_play_repository_only():
    push = parse_push("github", {**PUSH, "ref": "refs/heads/release/1"})[0]

    launch = push_launch(_launch_play(), push)
    assert isinstance(launch, PushOverrides)
    assert (launch.git_branch, launch.git_commit) == ("release/1", SHA)
    assert "tauto_webhook_sha: " + SHA in launch.extra_vars

    other = push_launch(_launch_play(url="https://github.com/acme/other.git"), push)
    assert other.git_commit is None and "tauto_webhook_branch" in other.extra_vars


def test_push_launch_keeps_a_step_own_vars_and_honours_the_extra_vars_lock():
    push = parse_push("github", PUSH)[0]
    step = RunOverrides(extra_vars="tauto_webhook_branch: mine\nother: 1", limit="web")

    launch = push_launch(_launch_play(), push, step)
    assert launch.limit == "web" and launch.git_commit == SHA
    assert "tauto_webhook_branch: mine" in launch.extra_vars
    assert "tauto_webhook_sha" in launch.extra_vars

    locked = push_launch(_launch_play(locked=["extra_vars"]), push, step)
    assert locked.extra_vars == step.extra_vars and locked.git_commit == SHA
    unpinned = _launch_play(locked=["extra_vars"], url="https://github.com/acme/other.git")
    assert push_launch(unpinned, push) is None


def test_a_hostile_commit_never_reaches_the_run():
    push = parse_push("generic", {"branch": "main", "commit": "$(id)", "repository": "x"})[0]
    assert push.sha == ""
    assert push_launch(_launch_play(), push).git_commit is None


def test_gitlab_checks_its_token():
    assert inbound_webhooks.signature_ok("gitlab", SECRET, {"x-gitlab-token": SECRET}, b"{}")
    assert not inbound_webhooks.signature_ok("gitlab", SECRET, {"x-gitlab-token": "no"}, b"{}")
    assert not inbound_webhooks.signature_ok("gitlab", SECRET, {}, b"{}")


@pytest.fixture
def callback_play(tenant_db, monkeypatch):
    inventory = Inventory(name="fleet")
    inventory.hosts = [Host(name="web-1", ip="203.0.113.7"), Host(name="web-2", ip="203.0.113.8")]
    play = Play(name="bootstrap", inventory=inventory)
    tenant_db.add(play)
    tenant_db.flush()
    key = provisioning_callback.enable(tenant_db, play)
    launches = []

    class FakeRunner:
        def run(self, play, fernet_key, job_name, namespace, user, launch=None):
            launches.append((user, launch.limit))
            tenant_db.add(Run(name=job_name, play=play, status="running", runnedBy=user))
            tenant_db.commit()
            return SimpleNamespace(success=True, status_code=202, run_name=job_name, message="")

    monkeypatch.setattr("tenant.services.playbook_runner.PlaybookRunner", FakeRunner)
    monkeypatch.setattr("tenant.services.billing_gate.ensure_runs_allowed", lambda ns: None)
    monkeypatch.setattr("tenant.services.run_events.record_run_event", lambda *a: None)
    monkeypatch.setattr("shared.env.fernet_secret_key", lambda: "k")
    return play, key, launches


def _call(db, play, key, address):
    return provisioning_callback.handle_callback(db, NS, play, key, address).status_code


def test_a_known_host_with_the_key_gets_a_run_limited_to_itself(tenant_db, callback_play):
    _, key, launches = callback_play

    assert _call(tenant_db, "bootstrap", key, "203.0.113.7") == 202
    assert launches == [("callback:web-1", "web-1")]
    # A second call while that run is going is refused.
    assert _call(tenant_db, "bootstrap", key, "203.0.113.7") == 409


@pytest.mark.parametrize(
    ("play", "key", "address", "code"),
    [
        ("bootstrap", "wrong", "203.0.113.7", 403),
        ("missing", None, "203.0.113.7", 403),
        ("bootstrap", None, "198.51.100.1", 400),
    ],
)
def test_callback_refusals(tenant_db, callback_play, play, key, address, code):
    _, real_key, launches = callback_play
    assert _call(tenant_db, play, key or real_key, address) == code
    assert launches == []


def test_a_disabled_callback_refuses_the_old_key(tenant_db, callback_play):
    play, key, _ = callback_play
    provisioning_callback.disable(tenant_db, play)
    assert _call(tenant_db, "bootstrap", key, "203.0.113.7") == 403


def test_an_ipv4_mapped_caller_matches_its_ipv4_host(tenant_db, callback_play):
    _, key, launches = callback_play
    assert _call(tenant_db, "bootstrap", key, "::ffff:203.0.113.8") == 202
    assert launches == [("callback:web-2", "web-2")]


@pytest.fixture
def dns_host(tenant_db, callback_play, monkeypatch):
    play, key, launches = callback_play
    play.inventory.hosts.append(Host(name="db-1", hostname="db-1.example.com."))
    tenant_db.commit()
    lookups = []

    def fake_getaddrinfo(name, *args, **kwargs):
        lookups.append(name)
        if name != "db-1.example.com":
            raise OSError("unknown")
        return [(2, 1, 6, "", ("203.0.113.9", 0))]

    monkeypatch.setattr(provisioning_callback.socket, "getaddrinfo", fake_getaddrinfo)
    return key, launches, lookups


def test_a_host_registered_by_dns_name_matches(tenant_db, dns_host):
    key, launches, lookups = dns_host
    assert _call(tenant_db, "bootstrap", key, "203.0.113.9") == 202
    assert launches == [("callback:db-1", "db-1")]
    assert lookups == ["db-1.example.com"]


def test_no_lookup_happens_before_the_key_is_checked(tenant_db, dns_host):
    _, launches, lookups = dns_host
    assert _call(tenant_db, "bootstrap", "wrong", "203.0.113.9") == 403
    assert lookups == [] and launches == []


def test_a_slow_resolver_or_too_many_names_match_nothing(tenant_db, dns_host, monkeypatch):
    import threading

    key, launches, _ = dns_host
    monkeypatch.setattr(provisioning_callback, "DNS_MAX_NAMES", 0)
    assert _call(tenant_db, "bootstrap", key, "203.0.113.9") == 400

    release = threading.Event()
    monkeypatch.setattr(provisioning_callback, "DNS_MAX_NAMES", 256)
    monkeypatch.setattr(provisioning_callback, "DNS_TIMEOUT", 0.05)
    monkeypatch.setattr(provisioning_callback, "_resolve", lambda name: release.wait(5) and set())
    try:
        assert _call(tenant_db, "bootstrap", key, "203.0.113.9") == 400
    finally:
        release.set()
    assert launches == []
