"""
Run provenance: the resources a run used, as snapshotted when it started,
flagged with whether each one still exists.
"""

import json

from sqlalchemy.orm import Session

from tenant.models import Credential, Host, Inventory, Play, Project
from tenant.models.ConnectedNetwork import ConnectedNetwork
from tenant.models.RunResourceSnapshot import RunResourceSnapshot
from tenant.schemas.runs import RelatedResource

_MODELS: dict[str, type[Credential | Host | Inventory | Play | Project | ConnectedNetwork]] = {
    "credentials": Credential,
    "hosts": Host,
    "inventories": Inventory,
    "plays": Play,
    "projects": Project,
    "connected-networks": ConnectedNetwork,
}


def related_resources(db: Session, run_id: int) -> list[RelatedResource]:
    # Deduplicate (e.g. same credential used by host and project), keeping the first.
    unique: dict[tuple[str, int | None], RunResourceSnapshot] = {}
    for snap in db.query(RunResourceSnapshot).filter_by(run_id=run_id).all():
        unique.setdefault((snap.resource_type, snap.resource_id), snap)

    # One IN query per resource type instead of one query per snapshot.
    wanted: dict[str, set[int]] = {}
    for rtype, rid in unique:
        if rid is not None and rtype in _MODELS:
            wanted.setdefault(rtype, set()).add(rid)
    existing = {
        (rtype, rid)
        for rtype, ids in wanted.items()
        for (rid,) in db.query(_MODELS[rtype].id).filter(_MODELS[rtype].id.in_(ids))
    }

    return [
        RelatedResource(
            resource_type=snap.resource_type,
            resource_name=snap.resource_name,
            resource_id=snap.resource_id,
            revision=snap.revision,
            exists=key in existing,
            deleted_message=(
                None if key in existing else f"Related {snap.resource_type[:-1]} has been deleted"
            ),
            snapshot=json.loads(snap.snapshot) if snap.snapshot else {},
            captured_at=snap.captured_at.isoformat() if snap.captured_at else None,
        )
        for key, snap in unique.items()
    ]
