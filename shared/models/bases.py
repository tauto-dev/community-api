"""
Shared declarative bases for SQLAlchemy models.

RootBase: For models in the root/control-plane database (users, namespaces, api_tokens, invitations).
TenantBase: For models in tenant databases (namespace_users, roles, credentials, hosts, etc.).

These are kept separate because root and tenant models live in different databases
with isolated metadata registries.
"""

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase, MappedAsDataclass

# Names for constraints SQLAlchemy would otherwise leave anonymous.
#
# These reproduce **PostgreSQL's own default names**, not the `uq_`/`fk_` style
# from the SQLAlchemy docs, and that choice is load-bearing. Every constraint in
# the initial migrations was created unnamed (`0001_initial_root.py:36-38,49-51`
# and friends), so Postgres named them `users_email_key`, `api_tokens_user_id_fkey`,
# `users_pkey`. Matching those means metadata now carries the names that are
# already in every root, tenant and billing database, and the first autogenerate
# after this change emits no renames at all. The docs' style would disagree with
# reality everywhere and produce a wave of drop+create pairs across every tenant
# database.
#
# What this buys: autogenerate renders `op.create_unique_constraint("users_email_key", …)`
# instead of `…(None, …)`, so the paired `drop_constraint` on downgrade can
# actually resolve a name. It renames nothing in any existing database.
NAMING_CONVENTION = {
    "pk": "%(table_name)s_pkey",
    "uq": "%(table_name)s_%(column_0_N_name)s_key",
    "fk": "%(table_name)s_%(column_0_N_name)s_fkey",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    # SQLAlchemy's own default for indexes. Overriding the dict without it left
    # `index=True` columns unnamed in the metadata, so autogenerate could not
    # match them to the chain's `op.f("ix_...")` indexes and proposed drop+add.
    "ix": "ix_%(column_0_label)s",
}


class RootBase(MappedAsDataclass, DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TenantBase(MappedAsDataclass, DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class BillingBase(MappedAsDataclass, DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
