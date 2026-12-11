"""CLI output utilities for Tauto migration tools.

Provides consistent, color-coded terminal output for the migration CLIs.
Respects the ``NO_COLOR`` env-var (https://no-color.org/) and non-TTY output.
"""

from __future__ import annotations

import os
import sys

# ── colour palette ─────────────────────────────────────────────────────────
_NO_COLOR = os.getenv("NO_COLOR", "") != "" or not sys.stdout.isatty()


class _C:
    """ANSI escape sequences — all empty when colour is disabled."""

    RESET = "" if _NO_COLOR else "\033[0m"
    BOLD = "" if _NO_COLOR else "\033[1m"
    DIM = "" if _NO_COLOR else "\033[2m"
    RED = "" if _NO_COLOR else "\033[31m"
    GREEN = "" if _NO_COLOR else "\033[32m"
    YELLOW = "" if _NO_COLOR else "\033[33m"
    BLUE = "" if _NO_COLOR else "\033[34m"
    MAGENTA = "" if _NO_COLOR else "\033[35m"
    CYAN = "" if _NO_COLOR else "\033[36m"
    WHITE = "" if _NO_COLOR else "\033[37m"


C = _C


# ── output helpers ─────────────────────────────────────────────────────────


def header(title: str) -> None:
    """Print a prominent section header."""
    width = max(len(title) + 4, 54)
    print()
    print(f"{C.CYAN}{'─' * width}{C.RESET}")
    print(f"{C.CYAN}{C.BOLD}  {title}{C.RESET}")
    print(f"{C.CYAN}{'─' * width}{C.RESET}")
    print()


def step(current: int, total: int, message: str) -> None:
    """Print a numbered workflow step."""
    print(f"\n{C.BLUE}{C.BOLD}→ Step {current}/{total}:{C.RESET} {message}")


def success(message: str) -> None:
    print(f"  {C.GREEN}✓{C.RESET} {message}")


def error(message: str) -> None:
    print(f"  {C.RED}✗{C.RESET} {message}")


def warn(message: str) -> None:
    print(f"  {C.YELLOW}⚠{C.RESET}  {message}")


def info(message: str) -> None:
    print(f"  {C.DIM}ℹ{C.RESET}  {message}")


def detail(message: str) -> None:
    """Print an indented detail line."""
    print(f"      {message}")


def banner(message: str) -> None:
    """Print a big final-success line."""
    print(f"\n{C.GREEN}{C.BOLD}✓ {message}{C.RESET}\n")


def fatal(message: str, hint: str | None = None) -> None:
    """Print a fatal error (and optional remediation hint)."""
    print(f"\n{C.RED}{C.BOLD}Error:{C.RESET} {message}")
    if hint:
        print(f"  {C.DIM}Hint: {hint}{C.RESET}")


def confirm(message: str, default: bool = True) -> bool:
    """Interactive yes/no prompt.  Returns *default* on empty input."""
    suffix = "[Y/n]" if default else "[y/N]"
    try:
        answer = input(f"\n  {message} {suffix}: ").strip().lower()
        if not answer:
            return default
        return answer in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def short_rev(rev_id: str | None) -> str:
    """Return the first 12 chars of a revision id (or '(none)')."""
    if rev_id is None:
        return f"{C.DIM}(none){C.RESET}"
    return rev_id[:12] if len(rev_id) > 12 else rev_id
