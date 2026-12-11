"""Ansible variables written as YAML: host, inventory and play ``environment``.

Ansible only accepts a mapping (``key: value``) as variables. An empty or
comment-only document means "no variables"; anything else is rejected on save
so the error shows up in the form instead of at run time.
"""

from typing import Any

import yaml
from fastapi import HTTPException, status


def parse_vars_yaml(raw: str | None) -> dict[str, Any]:
    """Return the variables in *raw*, keeping their YAML types.

    Raises ValueError when *raw* is not valid YAML or not a mapping.
    """
    if not raw or not raw.strip():
        return {}
    try:
        parsed = yaml.safe_load(raw)
    except yaml.YAMLError as e:
        raise ValueError(f"Variables are not valid YAML: {e}") from e
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise ValueError("Variables must be a YAML mapping of name: value pairs")
    return {str(key): value for key, value in parsed.items()}


def require_vars_yaml(raw: str | None) -> str:
    """Return *raw* unchanged, or raise a 422 telling the user what is wrong."""
    try:
        parse_vars_yaml(raw)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    return raw or ""
