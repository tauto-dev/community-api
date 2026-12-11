"""Validation of a play's execution inputs before anything reaches the cluster.

Every value interpolated into the Job's shell command is checked here first.
"""

import posixpath
import re
from urllib.parse import quote, urlparse

from cryptography.fernet import InvalidToken

from shared.crypto.fernet import namespace_cipher
from shared.observability.logging import get_logger
from tenant.services.credential_secrets import secret_value
from tenant.services.runner_types import AnsibleCommandConfig, CredentialDecryptionError, JobResult
from tenant.services.vars_yaml import parse_vars_yaml

logger = get_logger(__name__)


class RunInputMixin:
    _SAFE_CLI_VALUE = re.compile(r"^[A-Za-z0-9_.,:@+\-/ ]*$")
    _SAFE_BRANCH = re.compile(r"^[A-Za-z0-9._/\-]+$")

    @classmethod
    def _validate_safe_cli_value(cls, value: str, field_name: str) -> str:
        candidate = (value or "").strip()
        if not candidate:
            return ""
        if not cls._SAFE_CLI_VALUE.fullmatch(candidate):
            raise ValueError(f"Invalid characters in {field_name}")
        return candidate

    @classmethod
    def _normalize_playbook_path(cls, raw_path: str | None) -> str:
        candidate = (raw_path or "").strip()
        if not candidate:
            raise ValueError("Missing playbook path (.yml/.yaml)")

        normalized = posixpath.normpath("/" + candidate.lstrip("/"))
        if normalized == "/" or "/../" in f"{normalized}/" or normalized.endswith("/.."):
            raise ValueError("Invalid playbook path")
        if not normalized.endswith((".yml", ".yaml")):
            raise ValueError("Missing playbook path (.yml/.yaml)")

        return normalized

    @classmethod
    def _extract_project_dir(cls, project_url: str) -> str:
        parsed = urlparse(project_url)
        repo = parsed.path.rsplit("/", 1)[-1]
        if repo.endswith(".git"):
            repo = repo[:-4]
        if not repo or not re.fullmatch(r"[A-Za-z0-9._-]+", repo):
            raise ValueError("Cannot extract project name from Git URL")
        return repo

    @classmethod
    def _validate_branch(cls, branch: str) -> str:
        candidate = (branch or "").strip()
        if not candidate or not cls._SAFE_BRANCH.fullmatch(candidate):
            raise ValueError("Invalid git branch")
        if ".." in candidate or candidate.endswith("/") or candidate.startswith("/"):
            raise ValueError("Invalid git branch")
        return candidate

    @staticmethod
    def _build_git_credentials_line(project_url: str, username: str, password: str) -> str:
        parsed = urlparse(project_url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("Project URL is not in expected format (https://...)")
        auth_user = quote((username or "oauth2"), safe="")
        auth_password = quote(password, safe="")
        path = parsed.path or "/"
        return f"https://{auth_user}:{auth_password}@{parsed.netloc}{path}"

    @staticmethod
    def _validate_int_range(value: int | None, minimum: int, maximum: int, field_name: str) -> int:
        candidate = value if value is not None else minimum
        if candidate < minimum or candidate > maximum:
            raise ValueError(f"{field_name} must be between {minimum} and {maximum}")
        return candidate

    @staticmethod
    def _decrypt_credentials(play, fernet_key: str, namespace: str) -> tuple[str, str]:
        """Decrypt and return project credentials."""
        if not play.project or not play.project.credential:
            return "", ""
        if not fernet_key:
            raise CredentialDecryptionError("Server is missing FERNET_SECRET_KEY configuration")
        try:
            credential = play.project.credential
            credential_type_raw = getattr(credential, "type", "")
            credential_type = getattr(credential_type_raw, "value", credential_type_raw)
            is_git_credential = str(credential_type).lower() == "git"

            field = "token" if is_git_credential else "password"
            # This namespace's data key (falls back to the master key for old data).
            cipher = namespace_cipher(namespace)
            password = secret_value(
                credential, field, lambda value: cipher.decrypt(value.encode()).decode()
            )
            return credential.username, password
        except InvalidToken as e:
            raise CredentialDecryptionError(
                "Credential secret cannot be decrypted. It may have been encrypted with a different FERNET_SECRET_KEY. Please re-save this credential."
            ) from e
        except Exception as e:
            raise CredentialDecryptionError(f"Failed to decrypt project credentials: {e}") from e

    def _build_run_config(
        self, exec_play, fernet_key: str, namespace: str
    ) -> "tuple[AnsibleCommandConfig, str | None] | JobResult":
        """Validate the play's execution inputs; return (config, git credentials) or a failure."""
        try:
            username, password = self._decrypt_credentials(exec_play, fernet_key, namespace)
            playbook_path = self._normalize_playbook_path(exec_play.project.path)
            project_dir = self._extract_project_dir(exec_play.project.url)
            branch = self._validate_branch(exec_play.project.branch)
            commit = getattr(exec_play.project, "commit", "") or ""
            if commit and not re.fullmatch(r"[0-9a-f]{7,64}", commit):
                raise ValueError("Invalid git commit")
            forks = self._validate_int_range(exec_play.forks, 1, 100, "forks")
            connection_timeout = self._validate_int_range(
                exec_play.connection_timeout,
                5,
                300,
                "connection_timeout",
            )

            tags = self._validate_safe_cli_value(exec_play.tags or "", "tags")
            skip_tags = self._validate_safe_cli_value(exec_play.skip_tags or "", "skip_tags")
            # Comment-only YAML is no variables: `-e @env.yml` on it fails the run.
            play_vars = parse_vars_yaml(exec_play.environment)
            launch_vars = parse_vars_yaml(getattr(exec_play, "launch_vars", ""))
            limit = self._validate_safe_cli_value(exec_play.limit or "", "limit")

            git_credentials_line = None
            if password:
                git_credentials_line = self._build_git_credentials_line(
                    exec_play.project.url,
                    username,
                    password,
                )
        except (CredentialDecryptionError, ValueError) as e:
            decryption = isinstance(e, CredentialDecryptionError)
            logger.warning(
                "run.credential_decrypt_failed" if decryption else "run.invalid_git_url",
                play=getattr(exec_play, "name", "unknown"),
                project=getattr(exec_play.project, "name", "unknown")
                if exec_play.project
                else "unknown",
                namespace=namespace,
                error=e,
            )
            return JobResult(str(e), 422 if decryption else 400, success=False)

        config = AnsibleCommandConfig(
            project_url=exec_play.project.url,
            branch=branch,
            commit=commit,
            playbook_path=playbook_path,
            project_dir=project_dir,
            has_environment=bool(play_vars),
            has_launch_vars=bool(launch_vars),
            verbosity=exec_play.verbosity or 0,
            check_mode=exec_play.check_mode or False,
            diff_mode=exec_play.diff_mode or False,
            tags=tags,
            skip_tags=skip_tags,
            limit=limit,
            forks=forks,
            become=exec_play.become or False,
            connection_timeout=connection_timeout,
            has_git_auth=bool(git_credentials_line),
        )
        return config, git_credentials_line
