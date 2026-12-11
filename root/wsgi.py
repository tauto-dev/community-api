"""WSGI/ASGI entry point for Root API."""

import os

os.environ.setdefault("TAUTO_SERVICE", "root")
import uvicorn

from root.app import create_app
from shared.env import is_development

app = create_app()


if __name__ == "__main__":
    port = int(os.getenv("ROOT_API_PORT", "5000"))
    uvicorn.run(
        "root.wsgi:app",
        host="0.0.0.0",  # nosec B104 — intentional: bound by container/reverse-proxy, not exposed directly
        port=port,
        reload=is_development(),
    )
