"""Every /api/v1 router of the tenant API, in registration order."""

from tenant.routes.v1.audit import router as audit_router
from tenant.routes.v1.blueprints import router as blueprints_router
from tenant.routes.v1.credentials import router as credentials_router
from tenant.routes.v1.credentials_mutations import router as credentials_mutations_router
from tenant.routes.v1.hooks import router as hooks_router
from tenant.routes.v1.hosts import router as hosts_router
from tenant.routes.v1.hosts_mutations import router as hosts_mutations_router
from tenant.routes.v1.inventories import router as inventories_router
from tenant.routes.v1.inventory_sources import router as inventory_sources_router
from tenant.routes.v1.notifications import router as notifications_router
from tenant.routes.v1.play_actions import router as play_actions_router
from tenant.routes.v1.play_schedules import router as play_schedules_router
from tenant.routes.v1.play_schedules import workflow_router as workflow_schedules_router
from tenant.routes.v1.plays import router as plays_router
from tenant.routes.v1.plays_mutations import router as plays_mutations_router
from tenant.routes.v1.projects import router as projects_router
from tenant.routes.v1.projects_mutations import router as projects_mutations_router
from tenant.routes.v1.roles import router as roles_router
from tenant.routes.v1.roles_mutations import router as roles_mutations_router
from tenant.routes.v1.run_actions import router as run_actions_router
from tenant.routes.v1.run_logs import router as run_logs_router
from tenant.routes.v1.runs import router as runs_router
from tenant.routes.v1.security import router as security_router
from tenant.routes.v1.statistics import router as statistics_router
from tenant.routes.v1.topology import router as topology_router
from tenant.routes.v1.users import router as namespace_users_router
from tenant.routes.v1.users_mutations import router as users_mutations_router
from tenant.routes.v1.versions import router as versions_router
from tenant.routes.v1.webhooks import callback_router as play_callback_router
from tenant.routes.v1.webhooks import router as webhooks_router
from tenant.routes.v1.workflows import router as workflows_router
from tenant.routes.v1.workflows import runs_router as workflow_runs_router

V1_ROUTERS = (
    projects_router,
    projects_mutations_router,
    credentials_router,
    credentials_mutations_router,
    hosts_router,
    hosts_mutations_router,
    inventories_router,
    inventory_sources_router,
    plays_router,
    plays_mutations_router,
    play_actions_router,
    play_schedules_router,
    workflow_schedules_router,
    notifications_router,
    workflows_router,
    workflow_runs_router,
    webhooks_router,
    play_callback_router,
    hooks_router,
    audit_router,
    runs_router,
    run_logs_router,
    run_actions_router,
    roles_router,
    roles_mutations_router,
    namespace_users_router,
    users_mutations_router,
    statistics_router,
    blueprints_router,
    versions_router,
    topology_router,
    security_router,
)
