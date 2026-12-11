"""Core (root/tenant/shared outside any cloud/ dir) must not import SaaS-only code."""

import ast
from pathlib import Path

API = Path(__file__).resolve().parents[2]
CORE_DIRS = ("root", "tenant", "shared")
FORBIDDEN = ("root.cloud", "tenant.cloud", "shared.cloud", "billing", "admin")
# cloud_loader resolves the cloud package by name; migrations/config.py may only
# import the optional billing migration models (lazily), nothing else forbidden.
ALLOWED = {"shared/cloud_loader.py"}
ALLOWED_IMPORTS = {"shared/database/migrations/config.py": "billing.models"}


def _is_forbidden(name: str) -> bool:
    return any(name == f or name.startswith(f + ".") for f in FORBIDDEN) or "cloud" in name.split(
        "."
    )


def scan(
    root: Path, allowed: set[str] = frozenset(), allowed_imports: dict[str, str] | None = None
) -> list[str]:
    hits = []
    for d in CORE_DIRS:
        for path in sorted((root / d).rglob("*.py")):
            rel = path.relative_to(root)
            if "cloud" in rel.parts[:-1] or rel.as_posix() in allowed:
                continue
            pkg = list(rel.parts[:-1])
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    base = pkg[: len(pkg) - node.level + 1] if node.level else []
                    mod = ".".join([*base, *(node.module.split(".") if node.module else [])])
                    names = [mod, *(f"{mod}.{a.name}" for a in node.names)]
                ok = (allowed_imports or {}).get(rel.as_posix())
                hits += [
                    f"{rel}:{node.lineno} → {n}"
                    for n in names
                    if _is_forbidden(n) and not (ok and (n == ok or n.startswith(ok + ".")))
                ]
    return sorted(set(hits))


def test_core_never_imports_cloud_billing_or_admin():
    hits = scan(API, ALLOWED, ALLOWED_IMPORTS)
    assert not hits, "core imports SaaS-only code:\n" + "\n".join(hits)


def test_boundary_scan_detects_violation(tmp_path):
    (tmp_path / "root" / "services").mkdir(parents=True)
    (tmp_path / "root" / "cloud").mkdir()
    (tmp_path / "root" / "services" / "a.py").write_text(
        "def f():\n    from billing.models import X\n"
    )
    (tmp_path / "root" / "services" / "b.py").write_text("from ..cloud import y\n")
    (tmp_path / "root" / "services" / "ok.py").write_text("import os\n")
    (tmp_path / "root" / "cloud" / "c.py").write_text("import billing\n")  # cloud dir is exempt
    for d in ("tenant", "shared"):
        (tmp_path / d).mkdir()
    hits = scan(tmp_path)
    assert any(h.startswith("root/services/a.py:2") and "billing" in h for h in hits)
    assert any(h.startswith("root/services/b.py:1") for h in hits)
    assert not any("ok.py" in h or "root/cloud" in h for h in hits)
