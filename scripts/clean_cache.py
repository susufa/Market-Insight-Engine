"""
scripts/clean_cache.py
~~~~~~~~~~~~~~~~~~~~~~
Safely clean rebuildable build, test, lint, and frontend cache directories
under `.cache/` (and legacy root leftovers) while strictly protecting `data/`
and `web/node_modules/`.
"""

from __future__ import annotations

import argparse
import os
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Hard-protected paths that must NEVER be deleted by cache cleanup.
_PROTECTED_PATHS: tuple[Path, ...] = (
    (PROJECT_ROOT / "data").resolve(),
    (PROJECT_ROOT / "web" / "node_modules").resolve(),
)

_DEFAULT_CACHE_SUBDIRS: tuple[str, ...] = (
    "pytest",
    "mypy",
    "ruff",
    "coverage",
    "vite",
    "ts",
    "npm",
    "dist",
    "reports",
)

_LEGACY_ROOT_PATHS: tuple[str, ...] = (
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".coverage",
    "htmlcov",
    "build",
    "dist",
    "reports",
    ".runtime",
    "web/.vite",
    "web/.npm-cache",
)


def _is_protected(target: Path) -> bool:
    """Return True if target equals or overlaps with a hard-protected path."""
    resolved = target.resolve()
    try:
        resolved.relative_to(PROJECT_ROOT.resolve())
    except ValueError:
        return True
    for protected in _PROTECTED_PATHS:
        if resolved == protected or protected in resolved.parents or resolved in protected.parents:
            return True
    return False


def _collect_targets(
    *,
    clean_all: bool,
    include_venv: bool,
    include_logs: bool = False,
) -> list[Path]:
    """Collect candidate cache/build targets according to selected cleanup flags."""
    targets: list[Path] = []
    cache_root = PROJECT_ROOT / ".cache"

    for subdir in _DEFAULT_CACHE_SUBDIRS:
        candidate = cache_root / subdir
        if candidate.exists():
            targets.append(candidate)

    if include_logs:
        for log_path in (cache_root / "logs", PROJECT_ROOT / "logs"):
            if log_path.exists():
                targets.append(log_path)

    if clean_all:
        runtime_dir = cache_root / "runtime"
        if runtime_dir.exists():
            targets.append(runtime_dir)

    if include_venv:
        for venv_name in (".venv", "venv"):
            venv_dir = cache_root / venv_name
            if venv_dir.exists():
                targets.append(venv_dir)

    for rel in _LEGACY_ROOT_PATHS:
        candidate = PROJECT_ROOT / rel
        if candidate.exists():
            targets.append(candidate)

    egg_dirs = list(PROJECT_ROOT.glob("*.egg-info")) + list(
        (PROJECT_ROOT / "src").glob("*.egg-info")
    )
    for egg_dir in egg_dirs:
        if egg_dir.exists():
            targets.append(egg_dir)

    protected_venvs = (
        (cache_root / ".venv").resolve(),
        (cache_root / "venv").resolve(),
    )
    skip_top_dirs = frozenset({"data", ".git"})
    node_modules_dir = (PROJECT_ROOT / "web" / "node_modules").resolve()
    for root_str, dirnames, _filenames in os.walk(PROJECT_ROOT, topdown=True):
        root_path = Path(root_str).resolve()
        # Prune protected trees before descending (`SCR-06`).
        pruned: list[str] = []
        for dname in dirnames:
            child = (root_path / dname).resolve()
            if root_path == PROJECT_ROOT.resolve() and dname.lower() in skip_top_dirs:
                continue
            if child == node_modules_dir:
                continue
            if not include_venv and child in protected_venvs:
                continue
            if dname == "__pycache__":
                if not _is_protected(child):
                    targets.append(child)
                continue
            pruned.append(dname)
        dirnames[:] = pruned

    # Deduplicate while preserving order and verifying hard guards
    unique: list[Path] = []
    seen: set[Path] = set()
    for target in targets:
        resolved = target.resolve()
        if resolved in seen or _is_protected(resolved):
            continue
        seen.add(resolved)
        unique.append(resolved)
    return unique


def main(argv: list[str] | None = None) -> int:
    """Execute cache cleanup CLI."""
    parser = argparse.ArgumentParser(
        description=(
            "Clean MIE rebuildable caches under .cache/ "
            "(protects data/ and web/node_modules/)."
        )
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Also remove ephemeral runtime state (.cache/runtime).",
    )
    parser.add_argument(
        "--include-venv",
        action="store_true",
        help="Also remove the local virtual environment (.cache/.venv or .cache/venv).",
    )
    parser.add_argument(
        "--include-logs",
        action="store_true",
        help="Also remove active and cached log directories (logs/, .cache/logs/).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List targets that would be removed without deleting anything.",
    )
    args = parser.parse_args(argv)

    targets = _collect_targets(
        clean_all=args.all,
        include_venv=args.include_venv,
        include_logs=args.include_logs,
    )
    if not targets:
        print("No rebuildable cache targets found. Nothing to clean.")
        return 0

    prefix = "[DRY-RUN] Would remove" if args.dry_run else "Removing"
    for target in targets:
        if _is_protected(target):
            raise RuntimeError(f"Refusing to touch protected path: {target}")
        rel = target.relative_to(PROJECT_ROOT.resolve())
        print(f"{prefix}: {rel}")
        if not args.dry_run:
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=False)
            elif target.exists():
                target.unlink()

    if args.dry_run:
        print(f"[DRY-RUN] {len(targets)} target(s) listed. Protected: data/, web/node_modules/.")
    else:
        print(f"Cleaned {len(targets)} target(s). Protected: data/, web/node_modules/.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
