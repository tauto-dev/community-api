"""
Central permission/resource catalog for Root API.

This defines the canonical list of resource types used by:
- API token permission matrices
"""

# Internal permission names omitted from token-management UI responses.
HIDDEN_PERMISSIONS = ["blueprints", "namespace"]
