"""
Web package — shared HTTP helpers and cross-router request/response schemas.
"""

from shared.web.http import get_client_ip, get_external_origin, sanitize_next
from shared.web.schemas import BulkDeleteRequest, BulkDeleteResponse

__all__ = [
    "get_client_ip",
    "get_external_origin",
    "sanitize_next",
    "BulkDeleteRequest",
    "BulkDeleteResponse",
]
