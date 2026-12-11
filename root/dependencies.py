"""Root API dependencies — FastAPI dependency injectors."""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from shared.database.engine import root_db_name
from shared.database.session import get_db_session

# ── Database dependency ──────────────────────────────────────────


def get_root_db():
    """Dependency to get root database session."""
    yield from get_db_session(root_db_name())


RootDB = Annotated[Session, Depends(get_root_db)]
