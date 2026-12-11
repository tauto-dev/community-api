"""Play write operations used by ``tenant/routes/v1/plays_mutations.py``.

The form (``tenant/schemas/plays.py``) arrives validated; unknown ansible versions
still fall back to the default image.
"""

import json

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shared.crypto.fernet import cipher_for_session
from shared.env import is_community
from shared.models.KubernetesCluster import TenantKubernetesCluster
from shared.observability.logging import get_logger
from tenant.models.ConnectedNetwork import ConnectedNetwork
from tenant.models.Credential import Credential, CredentialType
from tenant.models.Inventory import Inventory
from tenant.models.Play import Play
from tenant.models.Project import Project
from tenant.schemas.plays import PlayForm
from tenant.services import vpn_hook
from tenant.services.ansible_images import get_ansible_images
from tenant.services.resource_versioning import record_version
from tenant.services.runner_scheduling import external_runners_unavailable
from tenant.services.survey import SurveyError, parse_survey
from tenant.services.survey_impact import affected_launches, answer_launches, hide_workflows
from tenant.services.vars_yaml import require_vars_yaml

logger = get_logger(__name__)


def _parse_ansible_version(value: str) -> str:
    """'' means the default image; unknown labels fall back to it."""
    v = (value or "").strip()
    return v if v in get_ansible_images() else ""


def _apply_settings(play: Play, form: PlayForm) -> None:
    # Validate and parse everything first: a rejected value must not leave the ORM
    # object half-updated in the session.
    if form.run_on == "customer" and is_community():
        raise external_runners_unavailable()
    environment = require_vars_yaml(form.environment)
    ansible_version = _parse_ansible_version(form.ansible_version)
    try:
        survey = parse_survey(form.survey)
    except SurveyError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e

    play.description = form.description
    play.environment = environment
    play.verbosity = form.verbosity
    play.check_mode = form.check_mode
    play.diff_mode = form.diff_mode
    play.tags = form.tags
    play.skip_tags = form.skip_tags
    play.limit = form.limit
    play.forks = form.forks
    play.become = form.become
    play.connection_timeout = form.connection_timeout
    play.run_on = form.run_on
    play.ansible_version = ansible_version
    play.locked_launch_options = sorted(set(form.locked_launch_options))
    play.survey = survey


def _answer_saved_launches(
    db: Session, play: Play, raw: str, can_answer_workflows: bool, can_see_workflows: bool
) -> None:
    """Store the form's answers in the play's saved launches, then refuse the
    save (422, with the list) while the new survey leaves one unable to start."""
    try:
        entries = json.loads(raw) if raw.strip() else []
    except ValueError:
        entries = None
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="launch_answers: expected a JSON list",
        )
    if not can_answer_workflows and any(e.get("kind") == "workflow" for e in entries):
        db.rollback()
        # 422, not 403: the form shows it; a 403 sends the browser to "access denied".
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Answering a workflow's survey needs the Workflows write permission",
        )
    cipher = cipher_for_session(db)
    try:
        answer_launches(db, play.id, play.survey, cipher, entries)
    except SurveyError as e:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    broken = affected_launches(db, play.id, play.survey, cipher)
    if broken:
        db.rollback()  # the play's changes too: nothing is half-saved
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "message": "Answer the survey for these workflows and schedules",
                "launches": broken if can_see_workflows else hide_workflows(broken),
            },
        )


def _by_name(db: Session, model, name: str):
    return db.query(model).filter_by(name=name).first()


def _require_networks(form: PlayForm) -> None:
    if form.connected_network and vpn_hook.backend() is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=vpn_hook.UNAVAILABLE
        )


def _runner(db: Session, play: Play, form: PlayForm) -> TenantKubernetesCluster | None:
    """The runner a play pins — only "customer" plays pin one; unknown names pin none."""
    if play.run_on != "customer" or not form.runner:
        return None
    return _by_name(db, TenantKubernetesCluster, form.runner)


def _vault_credentials(db: Session, names: list[str]) -> list[Credential]:
    """The named vault credentials. Other types are refused, and with several,
    each needs its own vault ID: ansible-vault tells them apart by that label."""
    credentials = []
    for name in dict.fromkeys(names):
        credential = _by_name(db, Credential, name)
        if credential is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"Credential '{name}' not found"
            )
        if credential.type != CredentialType.VAULT:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Credential '{name}' is not a vault credential",
            )
        credentials.append(credential)
    if len(credentials) > 1:
        ids = [(c.username or "").strip() for c in credentials]
        if not all(ids) or len(set(ids)) != len(ids):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Several vault credentials each need a different vault ID",
            )
    return credentials


def _server_error(action: str) -> HTTPException:
    # Exception text can carry SQL or connection details; it goes to the log only.
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to {action} play"
    )


def create_play(db: Session, *, name: str, form: PlayForm, user: str) -> Play:
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Name is required")
    if _by_name(db, Play, name):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Play already exists")

    # Unknown references are ignored on create. Resolve them all before building
    # the Play: a lookup after `play.project = ...` autoflushes a Play that is
    # not in the session yet.
    project = _by_name(db, Project, form.project) if form.project else None
    inventory = _by_name(db, Inventory, form.inventory) if form.inventory else None
    _require_networks(form)
    cn = _by_name(db, ConnectedNetwork, form.connected_network) if form.connected_network else None
    vaults = _vault_credentials(db, form.vault_credentials)

    play = Play(name=name, createdBy=user)
    _apply_settings(play, form)
    runner = _runner(db, play, form)
    if runner:
        play.runner = runner
    if project:
        play.project = project
    if inventory:
        play.inventory = inventory
    if cn:
        play.connected_network = cn
    if vaults:
        play.vault_credentials = vaults

    try:
        db.add(play)
        db.flush()
        record_version(db, play, "plays", "create", user)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("play_service.create_failed", play=name)
        raise _server_error("create") from exc
    return play


def update_play(
    db: Session,
    name: str,
    *,
    new_name: str | None,
    form: PlayForm,
    user: str,
    runner_submitted: bool,
    can_answer_workflows: bool = False,
    can_see_workflows: bool = False,
) -> Play:
    """``runner_submitted``: the request carried a ``runner`` field, even empty
    (empty clears the pin, omitted keeps it). Read from the raw form by the route,
    because the parsed model can't tell an empty field from a missing one."""
    play = _by_name(db, Play, name)
    if not play:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Play not found")

    if new_name and new_name != play.name:
        if _by_name(db, Play, new_name):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Play already exists")
        play.name = new_name

    old_survey = play.survey
    _apply_settings(play, form)
    launch_answers = getattr(form, "launch_answers", "")
    if play.survey != old_survey or launch_answers:
        _answer_saved_launches(db, play, launch_answers, can_answer_workflows, can_see_workflows)
    # On update a given-but-unknown reference unlinks it; an omitted network clears it.
    if form.inventory:
        play.inventory = _by_name(db, Inventory, form.inventory)
    if form.project:
        play.project = _by_name(db, Project, form.project)
    _require_networks(form)
    if form.connected_network:
        play.connected_network = _by_name(db, ConnectedNetwork, form.connected_network)
    else:
        play.connected_network = None
        play.connected_network_id = None
    # Like the network: omitted vault credentials clear them.
    play.vault_credentials = _vault_credentials(db, form.vault_credentials)
    if play.run_on != "customer" or runner_submitted:
        play.runner = _runner(db, play, form)
        play.runner_id = play.runner.id if play.runner else None
    play.updatedBy = user

    try:
        db.merge(play)
        db.flush()
        record_version(db, play, "plays", "update", user)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Play already exists"
        ) from exc
    except Exception as exc:
        db.rollback()
        logger.exception("play_service.update_failed", play=name)
        raise _server_error("update") from exc
    return play


def delete_plays(db: Session, names: list[str]) -> tuple[list[str], dict[str, str]]:
    deleted: list[str] = []
    errors: dict[str, str] = {}
    for name in names:
        play = _by_name(db, Play, name)
        if play is None:
            errors[name] = "Not found"
            continue
        try:
            db.delete(play)
            db.commit()
            deleted.append(name)
        except Exception:
            db.rollback()
            logger.exception("play_service.bulk_delete_failed", play=name)
            errors[name] = "Delete failed"
    return deleted, errors


def delete_play(db: Session, name: str) -> None:
    play = _by_name(db, Play, name)
    if not play:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Play not found")
    try:
        db.delete(play)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("play_service.delete_failed", play=name)
        raise _server_error("delete") from exc
