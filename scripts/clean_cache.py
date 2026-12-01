"""
scripts/clean_cache.py
~~~~~~~~~~~~~~~~~~~~~~
Safely clean rebuildable build, test, lint, and frontend cache directories
under `.cache/` (and legacy root leftovers) while strictly protecting `data/`
and `web/node_modules/`.
"""

from __future__ import annotations

import argparse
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
    "logs",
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
    "logs",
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


def _collect_targets(*, clean_all: bool, include_venv: bool) -> list[Path]:
    """Collect candidate cache/build targets according to selected cleanup flags."""
    targets: list[Path] = []
    cache_root = PROJECT_ROOT / ".cache"

    for subdir in _DEFAULT_CACHE_SUBDIRS:
        candidate = cache_root / subdir
        if candidate.exists():
            targets.append(candidate)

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
    for pycache in PROJECT_ROOT.rglob("__pycache__"):
        # Never recurse into protected trees or preserved .cache/.venv
        if _is_protected(pycache):
            continue
        if not include_venv and any(pv in pycache.resolve().parents for pv in protected_venvs):
            continue
        targets.append(pycache)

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
        "--dry-run",
        action="store_true",
        help="List targets that would be removed without deleting anything.",
    )
    args = parser.parse_args(argv)

    targets = _collect_targets(clean_all=args.all, include_venv=args.include_venv)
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
