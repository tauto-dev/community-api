"""
Health check routes for monitoring and load balancers.

Each app wires in only the services/features it owns via
``build_health_router()``. Overall ``/health`` and ``/ready`` status is
driven by ``services`` only — a disabled or degraded optional feature must
never flip the load-balancer health check, or a misconfigured feature (e.g.
a missing Stripe key) would take an otherwise-healthy app out of rotation.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from shared.database import DatabaseManager
from shared.env import env_flag
from shared.security.sessions import check_session_health


class ServiceCheck(BaseModel):
    status: Literal["up", "down"]


class FeatureState(BaseModel):
    enabled: bool
    status: Literal["ok", "degraded", "disabled"]


class HealthResponse(BaseModel):
    status: Literal["healthy", "degraded"]
    services: dict[str, ServiceCheck]
    features: dict[str, FeatureState]


@dataclass(frozen=True)
class FeatureCheck:
    """An optional, env-flagged feature and the services it needs to work."""

    name: str
    env_var: str
    depends_on: tuple[str, ...] = ()


def _probe_db(db_name: str) -> bool:
    """Ping *db_name* using the existing pooled engine — no new connection setup."""
    try:
        with DatabaseManager.get_engine(db_name).connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except OperationalError:
        return False


def _feature_state(check: FeatureCheck, services: dict[str, bool]) -> FeatureState:
    enabled = env_flag(check.env_var)
    if not enabled:
        return FeatureState(enabled=False, status="disabled")
    if not check.depends_on:
        return FeatureState(enabled=True, status="ok")
    ok = all(services.get(dep, False) for dep in check.depends_on)
    return FeatureState(enabled=True, status="ok" if ok else "degraded")


def build_health_router(
    *,
    db_name: str | None = None,
    extra_checks: dict[str, Callable[[], bool]] | None = None,
    features: Sequence[FeatureCheck] = (),
) -> APIRouter:
    """Build a ``/health``, ``/ready``, ``/live`` router for one app.

    ``db_name``/``extra_checks`` declare which services this app can actually
    probe; ``features`` map optional env-flagged features to the services
    they depend on, so ``/health`` can report whether an enabled feature is
    actually able to work, not just whether its flag is set.
    """
    router = APIRouter(tags=["health"])
    extra_checks = extra_checks or {}

    def _gather_services() -> dict[str, bool]:
        services = {"redis": check_session_health()}
        if db_name:
            services["database"] = _probe_db(db_name)
        for name, check in extra_checks.items():
            services[name] = check()
        return services

    @router.get("/health", response_model=HealthResponse)
    async def health_check():
        """
        Health check endpoint for load balancers and monitoring.

        Returns:
            200: All services healthy
            503: One or more services degraded
        """
        services = _gather_services()
        healthy = all(services.values())
        response = HealthResponse(
            status="healthy" if healthy else "degraded",
            services={
                name: ServiceCheck(status="up" if up else "down") for name, up in services.items()
            },
            features={f.name: _feature_state(f, services) for f in features},
        )
        return JSONResponse(content=response.model_dump(), status_code=200 if healthy else 503)

    @router.get("/ready")
    async def readiness_check():
        """
        Readiness check endpoint for Kubernetes.

        Returns:
            200: Application ready to serve traffic
            503: Application not ready
        """
        services = _gather_services()
        down = [name for name, up in services.items() if not up]
        if not down:
            return {"ready": True}
        return JSONResponse(
            content={"ready": False, "reason": f"{down[0]} unavailable"}, status_code=503
        )

    @router.get("/live")
    async def liveness_check():
        """
        Liveness check endpoint for Kubernetes.

        Returns:
            200: Application is alive
        """
        return {"alive": True}

    return router
