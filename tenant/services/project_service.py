"""Project write operations used by ``tenant/routes/v1/projects_mutations.py``."""

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shared.observability.logging import get_logger
from tenant.models.Credential import Credential, CredentialType
from tenant.models.Project import Project
from tenant.services.project_validation import (
    validate_git_branch,
    validate_git_repository_url,
    validate_project_playbook_path,
)
from tenant.services.resource_versioning import record_version

logger = get_logger(__name__)


def _get_project(db: Session, name: str) -> Project:
    project = db.query(Project).filter_by(name=name).first()
    if not project:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    return project


def _get_credential(db: Session, name: str, detail: str) -> Credential:
    credential = db.query(Credential).filter_by(name=name).first()
    if not credential:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)
    return credential


def _galaxy_credential(db: Session, name: str) -> Credential:
    credential = _get_credential(db, name, f"Credential '{name}' not found")
    if credential.type != CredentialType.GALAXY:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Credential '{name}' is not a Galaxy credential",
        )
    return credential


def _server_error(action: str) -> HTTPException:
    # Exception text can carry SQL or connection details; it goes to the log only.
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to {action} project"
    )


def create_project(
    db: Session,
    *,
    name: str,
    description: str,
    url: str,
    branch: str,
    path: str,
    credential: str | None,
    user: str,
    galaxy_credential: str | None = None,
) -> Project:
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Project name required")
    project = Project(
        name=name,
        description=description,
        url=validate_git_repository_url(url),
        branch=validate_git_branch(branch),
        path=validate_project_playbook_path(path),
        createdBy=user,
    )
    if db.query(Project).filter_by(name=name).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Project already exists")
    if credential:
        project.credential = _get_credential(db, credential, "Credential not found")
    if galaxy_credential:
        project.galaxy_credential = _galaxy_credential(db, galaxy_credential)

    try:
        db.add(project)
        db.flush()
        record_version(db, project, "projects", "create", user)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("project_service.create_failed", project=name)
        raise _server_error("create") from exc
    return project


def update_project(
    db: Session,
    name: str,
    *,
    new_name: str | None,
    description: str,
    url: str,
    branch: str,
    path: str,
    credential: str | None,
    user: str,
    galaxy_credential: str | None = None,
) -> Project:
    project = _get_project(db, name)
    if new_name and new_name != project.name:
        if db.query(Project).filter_by(name=new_name).first():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Project already exists"
            )
        project.name = new_name

    normalized_url = validate_git_repository_url(url)
    normalized_branch = validate_git_branch(branch)
    normalized_path = validate_project_playbook_path(path)
    if credential:
        project.credential = _get_credential(db, credential, "Associated credential not found")
    if galaxy_credential is not None:
        project.galaxy_credential = (
            _galaxy_credential(db, galaxy_credential) if galaxy_credential else None
        )

    project.description = description
    project.url = normalized_url
    project.branch = normalized_branch
    project.path = normalized_path
    project.updatedBy = user

    try:
        db.merge(project)
        db.flush()
        record_version(db, project, "projects", "update", user)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Project already exists"
        ) from exc
    except Exception as exc:
        db.rollback()
        logger.exception("project_service.update_failed", project=name)
        raise _server_error("update") from exc
    return project


def delete_projects(db: Session, names: list[str]) -> tuple[list[str], dict[str, str]]:
    deleted: list[str] = []
    errors: dict[str, str] = {}
    for name in names:
        project = db.query(Project).filter_by(name=name).first()
        if project is None:
            errors[name] = "Not found"
            continue
        try:
            db.delete(project)
            db.commit()
            deleted.append(name)
        except Exception:
            db.rollback()
            logger.exception("project_service.bulk_delete_failed", project=name)
            errors[name] = "Delete failed"
    return deleted, errors


def delete_project(db: Session, name: str) -> None:
    project = _get_project(db, name)
    try:
        db.delete(project)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("project_service.delete_failed", project=name)
        raise _server_error("delete") from exc


def delete_all_projects(db: Session) -> None:
    projects = db.query(Project).all()
    if not projects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No projects found in database"
        )
    for project in projects:
        try:
            db.delete(project)
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.exception("project_service.delete_failed", project=project.name)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to delete project {project.name}",
            ) from exc
