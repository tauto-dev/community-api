"""Resource provenance: what exactly a run executed against, recorded per run."""

from tenant.services.runner_types import RunnerBase


class SnapshotMixin(RunnerBase):
    @staticmethod
    def _snapshot_live_resource(session, run_id, resource_type, resource):
        """Record one live resource against a run at its current revision.

        Shared by the fresh-launch and rerun paths — a rerun still records
        credentials and connected networks this way, because it executes with
        their current values (see ``tenant/services/rerun_resolver``).
        """
        import json

        from tenant.models.RunResourceSnapshot import RunResourceSnapshot
        from tenant.services.resource_versioning import _snapshot_resource, get_latest_revision

        if not resource:
            return
        revision = get_latest_revision(session, resource_type, resource.id)
        snap = _snapshot_resource(resource, resource_type)
        session.add(
            RunResourceSnapshot(
                run_id=run_id,
                resource_type=resource_type,
                resource_id=resource.id,
                resource_name=resource.name,
                revision=revision,
                snapshot=json.dumps(snap, default=str),
            )
        )

    @classmethod
    def _capture_rerun_snapshots(cls, session, run, exec_overrides):
        """Record provenance for a rerun: pinned rows copied, live rows re-read.

        The two halves must be recorded differently or the new run would
        misreport what it actually used. Play/project/inventory/host content was
        replayed verbatim from the original run, so those snapshot rows are
        copied forward with their original ``revision``. Credentials and the
        connected network were read live, so they are re-snapshotted at their
        *current* revision — carrying the original revision forward would claim
        a secret value this run never used.
        """
        from tenant.models.RunResourceSnapshot import RunResourceSnapshot

        for row in exec_overrides.pinned_snapshots:
            session.add(
                RunResourceSnapshot(
                    run_id=run.id,
                    resource_type=row.resource_type,
                    resource_id=row.resource_id,
                    resource_name=row.resource_name,
                    revision=row.revision,
                    snapshot=row.snapshot,
                )
            )

        for credential in exec_overrides.live_credentials:
            cls._snapshot_live_resource(session, run.id, "credentials", credential)
        cls._snapshot_live_resource(
            session, run.id, "connected-networks", exec_overrides.live_network
        )

    @classmethod
    def _capture_run_snapshots(cls, session, run, play):
        """Capture immutable snapshots of all resources used in a run."""

        def _add_snapshot(resource_type, resource, run_id):
            cls._snapshot_live_resource(session, run_id, resource_type, resource)

        # Play
        _add_snapshot("plays", play, run.id)

        # Project (via play.project)
        project = getattr(play, "project", None)
        _add_snapshot("projects", project, run.id)

        # Inventory (via play.inventory)
        inventory = getattr(play, "inventory", None)
        _add_snapshot("inventories", inventory, run.id)

        # Hosts (via inventory.hosts)
        if inventory:
            for host in getattr(inventory, "hosts", []):
                _add_snapshot("hosts", host, run.id)
                # Host credential
                host_cred = getattr(host, "credential", None)
                if host_cred:
                    _add_snapshot("credentials", host_cred, run.id)

        # Project credentials (git, and the Galaxy server, if any)
        if project:
            for key in ("credential", "galaxy_credential"):
                proj_cred = getattr(project, key, None)
                if proj_cred:
                    _add_snapshot("credentials", proj_cred, run.id)

        # Vault credentials (ansible-vault passwords)
        for vault_cred in getattr(play, "vault_credentials", None) or []:
            _add_snapshot("credentials", vault_cred, run.id)

        # Connected network (VPN) used to reach hosts, if any
        network = getattr(play, "connected_network", None)
        _add_snapshot("connected-networks", network, run.id)
