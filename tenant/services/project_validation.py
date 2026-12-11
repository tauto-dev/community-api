"""
Validation of project git settings: repository URL, branch and playbook path.
"""

import posixpath
import re
from urllib.parse import urlparse

from fastapi import HTTPException, status

from shared.observability.logging import get_logger

logger = get_logger(__name__)

GIT_REPOSITORY_PATH_PATTERN = re.compile(r"^/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+(?:\.git)?/?$")
GIT_BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9._/\-]+$")


def validate_git_branch(branch: str) -> str:
    candidate = (branch or "").strip()
    if not candidate:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Git branch required",
        )
    if not GIT_BRANCH_PATTERN.fullmatch(candidate):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid branch format",
        )
    if ".." in candidate or candidate.startswith("/") or candidate.endswith("/"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid branch format",
        )
    return candidate


def validate_project_playbook_path(path: str) -> str:
    candidate = (path or "").strip()
    if not candidate:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Path required",
        )

    normalized = posixpath.normpath("/" + candidate.lstrip("/"))
    if normalized == "/" or "/../" in f"{normalized}/" or normalized.endswith("/.."):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid playbook path",
        )
    if not normalized.endswith((".yml", ".yaml")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Playbook path must end with .yml or .yaml",
        )

    return normalized


def validate_git_repository_url(url: str) -> str:
    """Validate and normalize repository URL for project operations."""
    normalized = url.strip()

    if not normalized:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Git URL required")

    if len(normalized) > 128:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Git URL must be 128 characters or fewer",
        )

    if any(ch.isspace() for ch in normalized):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Git URL must not contain spaces"
        )

    parsed = urlparse(normalized)

    if parsed.scheme != "https" or not parsed.netloc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Git URL must use https://"
        )

    if parsed.username or parsed.password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Git URL must not embed credentials"
        )

    if parsed.params or parsed.query or parsed.fragment:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Git URL must not include query parameters or fragments",
        )

    if not GIT_REPOSITORY_PATH_PATTERN.fullmatch(parsed.path):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Git URL must match https://host/owner/repository(.git)",
        )

    return normalized.rstrip("/")
