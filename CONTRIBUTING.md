# Contributing

Thanks for helping. Bug reports, fixes and small features are welcome as
issues and pull requests on this repository.

## Contributor License Agreement

Before a pull request can be merged you must sign the CLA (a bot comments on
your first pull request with the link). The CLA lets the maintainers reuse your
contribution in other editions of Tauto, including the maintainers' hosted
service, while you keep your copyright. Pull requests without a signed CLA are
not merged.

## How a pull request is merged

This public repository is exported from the maintainers' private development
repository. So a pull request here is reviewed here, then **re-applied by the
maintainers in the private repository** (with your authorship kept in the
commit). The next export brings the change back to this repository (an export replaces the whole
tree, so a change merged here and not first re-applied privately would be overwritten). Expect the
merged change to appear in a later sync commit, not as your original commit.

For this reason, please:

- keep a pull request small and focused, so it is easy to re-apply;
- do not rebase or force-push it after review starts;
- open an issue first for anything large.

## Before you push

```bash
uv sync
uv run ruff check . && uv run ruff format --check .
TAUTO_EDITION=community uv run pytest tests/unit tests/test_permissions.py
```

## Rules that matter here

- Thin routes; logic in `services/`, shared code in `shared/`.
- A model change ships with its Alembic migration
  (`uv run python -m root.cli db evolve "..."`, or `tenant.cli`).
- Never log or return decrypted secrets or credential material.
- Auth, tokens, SSO and encryption changes need a test for the failure path.

## Commits

Use a short imperative subject, for example `fix: reject empty host pattern`.
