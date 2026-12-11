"""WSGI/ASGI entry point for Tenant API."""

import os

os.environ.setdefault("TAUTO_SERVICE", "tenant")
import uvicorn

from shared.env import is_development
from tenant.app import create_app

app = create_app()


if __name__ == "__main__":
    port = int(os.getenv("TENANT_API_PORT", "5001"))
    uvicorn.run(
        "tenant.wsgi:app",
        host="0.0.0.0",  # nosec B104 — intentional: bound by container/reverse-proxy, not exposed directly
        port=port,
        reload=is_development(),
    )
