"""Projects write paths: create, update, bulk delete, delete, delete all."""

import pytest

from tenant.models.Credential import Credential
from tenant.models.Project import Project
from tenant.routes.v1 import projects_mutations

pytestmark = pytest.mark.unit

NS = "?namespace=tenant-a"
GIT = {"url": "https://github.com/acme/infra.git", "branch": "main", "path": "site.yml"}


@pytest.fixture
def client(route_client, tenant_db):
    tenant_db.add_all([Credential(name="git-token"), Project(name="app", **GIT)])
    tenant_db.flush()
    return route_client(projects_mutations)


def _project(tenant_db, name):
    tenant_db.expire_all()
    return tenant_db.query(Project).filter_by(name=name).first()


def test_create(client, tenant_db):
    resp = client.post(
        f"/api/v1/projects{NS}", data={"name": "new", "credential": "git-token", **GIT}
    )

    assert resp.status_code == 201, resp.text
    project = _project(tenant_db, "new")
    assert (project.url, project.branch, project.path) == (GIT["url"], "main", "/site.yml")
    assert (project.credential.name, project.createdBy) == ("git-token", "bob")


@pytest.mark.parametrize(
    ("data", "code"),
    [
        ({"name": "app", **GIT}, 409),
        ({"name": "new", **GIT, "credential": "nope"}, 404),
        ({"name": "new", **GIT, "url": "http://github.com/a/b"}, 400),
        ({"name": "new", **GIT, "path": "site.txt"}, 400),
    ],
)
def test_create_rejects(client, data, code):
    assert client.post(f"/api/v1/projects{NS}", data=data).status_code == code


def test_create_failure_hides_exception_text(client, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("psycopg: password=s3cr3t")

    monkeypatch.setattr("tenant.services.project_service.record_version", boom)

    resp = client.post(f"/api/v1/projects{NS}", data={"name": "new", **GIT})

    assert resp.status_code == 500
    assert "s3cr3t" not in resp.text


def test_update(client, tenant_db):
    resp = client.post(
        f"/api/v1/projects/app{NS}",
        data={**GIT, "name": "app2", "branch": "dev", "description": "d"},
    )

    assert resp.status_code == 200, resp.text
    project = _project(tenant_db, "app2")
    assert (project.branch, project.description, project.updatedBy) == ("dev", "d", "bob")


def test_update_rejects(client, tenant_db):
    tenant_db.add(Project(name="other", **GIT))
    tenant_db.flush()

    assert client.post(f"/api/v1/projects/missing{NS}", data=GIT).status_code == 404
    assert (
        client.post(f"/api/v1/projects/app{NS}", data={**GIT, "name": "other"}).status_code == 409
    )
    resp = client.post(f"/api/v1/projects/app{NS}", data={**GIT, "credential": "nope"})
    assert resp.status_code == 404


def test_bulk_delete(client, tenant_db):
    resp = client.request("DELETE", f"/api/v1/projects/bulk{NS}", json={"names": ["app", "x"]})

    assert resp.json() == {"deleted": ["app"], "errors": {"x": "Not found"}}
    assert _project(tenant_db, "app") is None


def test_delete(client):
    assert client.delete(f"/api/v1/projects/app{NS}").json() == {"message": "Project deleted"}
    assert client.delete(f"/api/v1/projects/app{NS}").status_code == 404


def test_delete_all(client, tenant_db):
    resp = client.delete(f"/api/v1/projects{NS}")

    assert resp.json() == {"message": "Projects deleted successfully"}
    assert _project(tenant_db, "app") is None
    assert client.delete(f"/api/v1/projects{NS}").status_code == 404


@pytest.mark.parametrize(
    "bad", [{"url": "https://example.com/" + "r" * 128}, {"branch": "b" * 129}, {"name": "n" * 65}]
)
def test_create_refuses_overlong_values(client, bad):
    assert (
        client.post(f"/api/v1/projects{NS}", data={"name": "new", **GIT, **bad}).status_code == 422
    )


def test_update_refuses_overlong_description(client):
    data = {**GIT, "description": "d" * 1025}

    assert client.post(f"/api/v1/projects/app{NS}", data=data).status_code == 422
