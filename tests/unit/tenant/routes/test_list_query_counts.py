"""Every tenant list endpoint runs a fixed number of queries, whatever the page holds.

A relationship read per row (N+1) makes the count grow with the rows: seed one,
measure, seed four more, measure again.
"""

import pytest

from shared.models.Role import Role
from tenant.models.Credential import Credential
from tenant.models.Host import Host
from tenant.models.Play import Play
from tenant.models.Project import Project
from tenant.routes.v1 import credentials, hosts, plays, projects, roles

pytestmark = pytest.mark.unit


def _project(i):
    return Project(name=f"p{i}", credential=Credential(name=f"pc{i}"))


def _host(i):
    return Host(name=f"h{i}", credential=Credential(name=f"hc{i}"))


def _play(i):
    return Play(name=f"pl{i}", project=Project(name=f"plp{i}"))


CASES = [
    (projects, "/api/v1/projects", _project),
    (hosts, "/api/v1/hosts", _host),
    (plays, "/api/v1/plays", _play),
    (credentials, "/api/v1/credentials", lambda i: Credential(name=f"c{i}")),
    (roles, "/api/v1/roles", lambda i: Role(name=f"r{i}")),
]


@pytest.mark.parametrize(("module", "path", "make"), CASES, ids=[c[1] for c in CASES])
def test_list_query_count_is_constant(route_client, tenant_db, count_queries, module, path, make):
    client = route_client(module)

    def queries() -> int:
        tenant_db.expire_all()
        with count_queries() as statements:
            resp = client.get(f"{path}?namespace=tenant-a")
            assert resp.status_code == 200, resp.text
        return len(statements)

    tenant_db.add(make(0))
    tenant_db.flush()
    one = queries()
    tenant_db.add_all([make(i) for i in range(1, 5)])
    tenant_db.flush()

    assert queries() == one
