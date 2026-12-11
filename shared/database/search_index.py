"""Substring-search indexes (PostgreSQL ``pg_trgm``).

Admin search runs ``column ILIKE '%term%'``, which no B-tree index can serve:
without these every search scans the table. A GIN trigram index serves it for
terms of three characters or more. On SQLite (unit tests) the same
declaration becomes a plain index, which is harmless.

The migrations that add them create the ``pg_trgm`` extension when allowed;
where it is not, they skip the indexes and search stays a scan.
"""

from sqlalchemy import Index


def trigram_index(name: str, column: str) -> Index:
    return Index(name, column, postgresql_using="gin", postgresql_ops={column: "gin_trgm_ops"})
