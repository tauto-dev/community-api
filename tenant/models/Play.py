"""
Play Model

Represents an Ansible playbook configuration within a tenant.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, String, Table, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tenant.models.base import Base

if TYPE_CHECKING:
    from shared.models.KubernetesCluster import TenantKubernetesCluster
    from tenant.models.ConnectedNetwork import ConnectedNetwork
    from tenant.models.Credential import Credential
    from tenant.models.Inventory import Inventory
    from tenant.models.Project import Project

# ansible-vault passwords for vaulted vars/files in the project (type "vault").
# Several need distinct vault IDs: each becomes one `--vault-id label@file`.
play_vault_credentials = Table(
    "play_vault_credentials",
    Base.metadata,
    Column("play_id", Integer, ForeignKey("plays.id", ondelete="CASCADE"), primary_key=True),
    Column(
        "credential_id",
        Integer,
        ForeignKey("credentials.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class Play(Base):
    __tablename__ = "plays"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default="")
    description: Mapped[str] = mapped_column(String(1024), default="")
    inventory_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("inventories.id", ondelete="SET NULL"), default=None
    )
    project_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("projects.id", ondelete="SET NULL"), default=None
    )
    environment: Mapped[str] = mapped_column(String(4096), default="")

    # Ansible execution options
    verbosity: Mapped[int] = mapped_column(Integer, default=0)
    check_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    diff_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    tags: Mapped[str] = mapped_column(String(1024), default="")
    skip_tags: Mapped[str] = mapped_column(String(1024), default="")
    limit: Mapped[str] = mapped_column(String(512), default="")
    forks: Mapped[int] = mapped_column(Integer, default=5)
    become: Mapped[bool] = mapped_column(Boolean, default=False)
    connection_timeout: Mapped[int] = mapped_column(Integer, default=30)

    # Where runs go: "auto" = least-busy enabled external runner, else the managed cluster;
    # "customer" = an external runner (runner_id, or the least-busy one); "tauto" = managed cluster
    run_on: Mapped[str] = mapped_column(String(16), default="auto", server_default="auto")
    runner_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("kubernetes_clusters.id", ondelete="SET NULL"), default=None
    )

    # Runner version label from ANSIBLE_IMAGES; "" = default (first configured entry)
    ansible_version: Mapped[str] = mapped_column(String(64), default="", server_default="")

    connected_network_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("connected_networks.id", ondelete="SET NULL"), default=None
    )
    # RunOverrides field names a launch may not change (AWX's "prompt on
    # launch" turned off). Editing them needs plays:w; launching needs runs:w.
    locked_launch_options: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        default_factory=list,
        server_default="[]",
    )

    # Launch form: questions whose answers become extra vars (tenant/services/survey.py).
    survey: Mapped[list[dict]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        default_factory=list,
        server_default="[]",
    )

    # Provisioning callback: a host of the inventory may ask for its own run
    # with this key (Fernet token; tenant/services/provisioning_callback.py).
    host_config_key: Mapped[str] = mapped_column(String(512), default="", server_default="")

    createdBy: Mapped[str] = mapped_column(String(64), default="")
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updatedBy: Mapped[str] = mapped_column(String(64), default="")
    updatedAt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )
    inventory: Mapped[Inventory | None] = relationship(
        "Inventory", backref="plays", lazy="selectin", default=None
    )
    project: Mapped[Project | None] = relationship(
        "Project", backref="plays", lazy="selectin", default=None
    )
    connected_network: Mapped[ConnectedNetwork | None] = relationship(
        "ConnectedNetwork", lazy="selectin", default=None
    )
    runner: Mapped[TenantKubernetesCluster | None] = relationship(
        "TenantKubernetesCluster", lazy="selectin", default=None
    )
    vault_credentials: Mapped[list[Credential]] = relationship(
        "Credential",
        secondary=play_vault_credentials,
        lazy="selectin",
        order_by="Credential.name",
        default_factory=list,
    )
