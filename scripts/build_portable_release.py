"""
scripts/build_portable_release.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
One-command Windows portable release builder for Market Insight Engine (`0.13.9`).

Produces `dist_release/Market_Insight_Engine/` with:
- Thin PyInstaller stub `MIE_Launcher.exe` (icon converted verbatim from favicon SVG)
- External plaintext `src/`, `desktop/`, `config/` (incl. `custom_theme.css`), `web/dist/`, `docs/`
- Reserved empty `data/models/custom/example_momentum_plugin.py.template` & `logs/`
- Portable `runtime/python-embed/` (configured `python<XY>._pth` for `..\\..` & `..\\..\\src`)
- `UPGRADE.md`, `README.md`, `README_CN.md`, and `docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md`
- `Market_Insight_Engine_v<version>_win64_portable.zip` + `.sha256`

Supports `--skip-frontend-build`, `--skip-embed-download`, `--python-embed-zip`, and `--dry-run`.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import re
import shutil
import subprocess
import sys
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PIL import ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from core.version import APP_VERSION  # noqa: E402


def _ensure_build_tools_installed(
    *,
    require_pyinstaller: bool = True,
    require_pillow: bool = True,
) -> None:
    """Verify optional `.exe` build dependencies (`pyinstaller`, `pillow`) cleanly."""
    missing: list[str] = []
    if require_pillow and importlib.util.find_spec("PIL") is None:
        missing.append("pillow")
    if require_pyinstaller and importlib.util.find_spec("PyInstaller") is None:
        missing.append("pyinstaller")
    if missing:
        pkg_list = ", ".join(missing)
        raise RuntimeError(
            f"Missing build dependencies ({pkg_list}). Install them via:\n"
            '  .\\.cache\\.venv\\Scripts\\python.exe -m pip install -e ".[build]"'
        )

PYTHON_EMBED_VERSION = "3.11.9"
PYTHON_EMBED_URL = (
    f"https://www.python.org/ftp/python/{PYTHON_EMBED_VERSION}/"
    f"python-{PYTHON_EMBED_VERSION}-embed-amd64.zip"
)
# Official SHA-256 checksums for pinned Windows embeddable Python ZIP releases.
PYTHON_EMBED_SHA256: dict[str, str] = {
    "3.11.9": "009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b",
}


def python_embed_tag(version: str = PYTHON_EMBED_VERSION) -> str:
    """Return compact major/minor tag (e.g. `3.11.9` -> `311`) for `.zip` / `._pth` names."""
    parts = version.strip().split(".")
    if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise ValueError(f"Invalid PYTHON_EMBED_VERSION: {version!r}")
    return f"{parts[0]}{parts[1]}"


def _infer_embed_version(zip_path: Path, default: str = PYTHON_EMBED_VERSION) -> str:
    match = re.match(r"^python-(\d+\.\d+\.\d+)-embed-", zip_path.name, flags=re.IGNORECASE)
    return match.group(1) if match else default


def compute_file_sha256(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a file using 1 MiB chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def verify_embed_zip_sha256(
    zip_path: Path,
    version: str = PYTHON_EMBED_VERSION,
    *,
    require_pinned: bool = True,
) -> str:
    """Verify embeddable Python archive SHA-256 against the pinned trusted manifest."""
    expected = PYTHON_EMBED_SHA256.get(version)
    actual = compute_file_sha256(zip_path)
    if expected is None:
        if require_pinned:
            raise RuntimeError(
                f"No pinned SHA-256 digest registered for Python embeddable {version}; "
                "refusing unverified archive."
            )
        print(f"[WARN] No pinned SHA-256 for Python {version}; actual={actual}")
        return actual
    if actual.lower() != expected.lower():
        raise RuntimeError(
            f"SHA-256 verification failed for {zip_path.name}: "
            f"expected {expected.lower()}, got {actual.lower()}."
        )
    return actual


_FORBIDDEN_DIR_NAMES = frozenset(
    {
        ".venv",
        "venv",
        ".cache",
        "__pycache__",
        "node_modules",
        "tests",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".git",
        ".github",
        ".runtime",
    }
)
_FORBIDDEN_FILE_SUFFIXES = frozenset(
    {
        ".pyc",
        ".pyo",
        ".db",
        ".db-wal",
        ".db-shm",
        ".db-journal",
        ".sqlite",
        ".sqlite3",
        ".log",
        ".parquet",
        ".key",
        ".pem",
        ".p12",
        ".pfx",
        ".bak",
        ".tmp",
    }
)
_FORBIDDEN_EXACT_NAMES_LOWER = frozenset({".env", ".vault_master.key"})
_FORBIDDEN_DATA_SUBDIRS_LOWER = frozenset(
    {"data/config/", "data/raw/", "data/parquet/", "data/quarantine/", "data/evaluations/"}
)
_DEV_ONLY_SITE_PACKAGES_PREFIXES = (
    "pytest",
    "_pytest",
    "mypy",
    "ruff",
    "coverage",
    "pre_commit",
    "pip",
    "wheel",
    "setuptools",
    "PyInstaller",
    "pyinstaller",
    "_pyinstaller_hooks_contrib",
    "altgraph",
    "pefile",
    "pywin32_ctypes",
    "pluggy",
    "iniconfig",
    "mypy_extensions",
    "torch",
    "tensorflow",
    "tensorboard",
    "keras",
    "nvidia",
    "cuda",
    "triton",
    "playwright",
    "market_insight_engine",
)

UPGRADE_MD_TEMPLATE = """# Market Insight Engine 原地升级指南 (v{version})

本便携发行版采用**“极薄启动器 + 外置明文代码与静态产物”**架构。
日后升级版本或热更新功能时，请按以下安全原则操作，无需担心丢失本地行情库与自定义配色：

1. **直接覆盖升级的目录（系统代码与界面产物）：**
   - `src/`（后端核心代码）
   - `desktop/`（桌面窗体壳源码）
   - `web/dist/`（前端编译后静态资源）
   - 如发布说明明确要求升级运行时依赖，再同步替换 `runtime/` 与 `MIE_Launcher.exe`。

2. **务必保留的用户数据与配置目录：**
   - `data/`（含本地 Parquet 行情仓、`meta.db` 元数据库及 `0.5.x` 预留 `data/models/` 权重目录）
   - `config/custom_theme.css`（个人零编译实时主题覆写样式）
   - `config/`（或 `.env` 运行配置，新增配置项可按新版对照补充）
   - `logs/`（每日脱敏运行日志与 `launcher_boot.log`）

3. **仅改配色或小补丁：**
   - 修改 `config/custom_theme.css` 后直接刷新界面或重启 `MIE_Launcher.exe`
     即可即时生效，无需安装 Node.js 或重编 `.exe`。
   - 修改 `src/` 或 `desktop/` 内 `.py` 文件后，退出并重新双击 `MIE_Launcher.exe` 即可生效。
"""


@dataclass(frozen=True)
class BuildPlan:
    version: str
    staging_dir: Path
    output_dir: Path
    zip_path: Path
    sha256_path: Path
    ico_path: Path
    embed_zip: Path | None
    embed_present: bool
    excluded_patterns: tuple[str, ...]
    expected_top_entries: tuple[str, ...] = field(
        default=(
            "MIE_Launcher.exe",
            "UPGRADE.md",
            "runtime/python-embed",
            "desktop",
            "src",
            "config",
            "web/dist",
            "data/models",
            "logs",
        )
    )


def _extract_svg_from_index_html(html_path: Path) -> str | None:
    if not html_path.is_file():
        return None
    text = html_path.read_text(encoding="utf-8")
    match = re.search(r"data:image/svg\+xml,([^\"']+)", text)
    if not match:
        return None
    return match.group(1).replace("%23", "#")


def resolve_favicon_svg_text(repo_root: Path = REPO_ROOT) -> tuple[str, Path]:
    """Read verbatim favicon SVG markup from `web/public/favicon.svg` (or `web/index.html`)."""
    svg_path = repo_root / "web" / "public" / "favicon.svg"
    if svg_path.is_file():
        return svg_path.read_text(encoding="utf-8"), svg_path
    html_path = repo_root / "web" / "index.html"
    extracted = _extract_svg_from_index_html(html_path)
    if extracted:
        return extracted, html_path
    raise FileNotFoundError(f"Canonical favicon SVG not found at {svg_path} or {html_path}")


def _draw_thick_polyline(
    draw: ImageDraw.ImageDraw,
    points: list[tuple[float, float]],
    width: float,
    color: str,
) -> None:
    """Rasterize stroke-linecap=round stroke-linejoin=round polyline cleanly via caps."""
    radius = width / 2.0
    for idx in range(len(points) - 1):
        p0 = points[idx]
        p1 = points[idx + 1]
        draw.line([p0, p1], fill=color, width=max(1, int(round(width))))
    for px, py in points:
        draw.ellipse((px - radius, py - radius, px + radius, py + radius), fill=color)


def convert_svg_to_ico(
    svg_text: str,
    ico_path: Path,
    *,
    sizes: tuple[tuple[int, int], ...] = (
        (256, 256),
        (128, 128),
        (64, 64),
        (48, 48),
        (32, 32),
        (24, 24),
        (16, 16),
    ),
) -> Path:
    """
    Convert verbatim Market Insight Engine favicon SVG primitives into a multi-size `.ico`
    using high-resolution supersampling (1024x1024 -> LANCZOS pyramid).
    """
    root = ET.fromstring(svg_text.strip())
    vb_parts = [float(x) for x in root.attrib.get("viewBox", "0 0 24 24").split()]
    vb_w = vb_parts[2] if len(vb_parts) == 4 else 24.0
    vb_h = vb_parts[3] if len(vb_parts) == 4 else 24.0

    canvas_px = 1024
    sx = canvas_px / vb_w
    sy = canvas_px / vb_h
    scale = (sx + sy) / 2.0

    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:
        raise RuntimeError(
            "Missing `pillow` for SVG->ICO generation. Install via:\n"
            '  .\\.cache\\.venv\\Scripts\\python.exe -m pip install -e ".[build]"'
        ) from exc

    img = Image.new("RGBA", (canvas_px, canvas_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    for elem in root:
        tag = elem.tag.rsplit("}", 1)[-1]
        if tag == "rect":
            x = float(elem.attrib.get("x", "0")) * sx
            y = float(elem.attrib.get("y", "0")) * sy
            w = float(elem.attrib.get("width", str(vb_w))) * sx
            h = float(elem.attrib.get("height", str(vb_h))) * sy
            rx = float(elem.attrib.get("rx", "0")) * scale
            fill = elem.attrib.get("fill", "#000000")
            stroke = elem.attrib.get("stroke", "#C8F135")
            sw = float(elem.attrib.get("stroke-width", "1.8")) * scale
            draw.rounded_rectangle(
                (x, y, x + w, y + h),
                radius=rx,
                fill=None if fill == "none" else fill,
                outline=None if stroke == "none" else stroke,
                width=max(1, int(round(sw))),
            )
        elif tag == "path":
            d = elem.attrib.get("d", "")
            tokens = re.findall(r"-?\d+(?:\.\d+)?", d)
            pts: list[tuple[float, float]] = []
            for idx in range(0, len(tokens) - 1, 2):
                pts.append((float(tokens[idx]) * sx, float(tokens[idx + 1]) * sy))
            stroke = elem.attrib.get("stroke", "#FFFFFF")
            sw = float(elem.attrib.get("stroke-width", "2")) * scale
            if len(pts) >= 2 and stroke != "none":
                _draw_thick_polyline(draw, pts, sw, stroke)
        elif tag == "circle":
            cx = float(elem.attrib.get("cx", "0")) * sx
            cy = float(elem.attrib.get("cy", "0")) * sy
            r = float(elem.attrib.get("r", "1.9")) * scale
            fill = elem.attrib.get("fill", "#C8F135")
            if fill != "none":
                draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fill)

    ico_path.parent.mkdir(parents=True, exist_ok=True)
    # Pillow creates crisp mipmapped ICO frames when downscaling from high-res base image
    base = img.resize(sizes[0], Image.Resampling.LANCZOS)
    base.save(ico_path, format="ICO", sizes=list(sizes))
    return ico_path


def _is_forbidden_artifact_name(name: str) -> bool:
    """Case-insensitive check for secrets, databases, backups, and temp artifacts."""
    lower = name.lower()
    if lower in _FORBIDDEN_EXACT_NAMES_LOWER:
        return True
    if lower.startswith(".env.") and lower != ".env.example":
        return True
    if lower.endswith(".egg-info") or ".bak." in lower:
        return True
    return any(lower.endswith(sfx) for sfx in _FORBIDDEN_FILE_SUFFIXES)


def validate_portable_purity(staging_dir: Path) -> list[str]:
    """Verify portable release directory contains zero dev caches, venvs, tests, or DB files."""
    violations: list[str] = []
    if not staging_dir.is_dir():
        return [f"Missing staging directory: {staging_dir}"]

    site_pkg_root = staging_dir / "runtime" / "python-embed" / "Lib" / "site-packages"
    for item in staging_dir.rglob("*"):
        rel = item.relative_to(staging_dir)
        parts_lower = {p.lower() for p in rel.parts}
        name_lower = rel.name.lower()
        rel_posix = rel.as_posix().lower()
        if parts_lower & _FORBIDDEN_DIR_NAMES or name_lower.endswith(".egg-info"):
            violations.append(f"Forbidden directory/file path: {rel}")
            continue
        if any(rel_posix.startswith(pfx) for pfx in _FORBIDDEN_DATA_SUBDIRS_LOWER):
            violations.append(f"Forbidden local config/data artifact: {rel}")
            continue
        if item.parent == site_pkg_root and any(
            item.name.lower().startswith(pfx)
            for pfx in ("torch", "tensorflow", "nvidia", "cuda")
        ):
            violations.append(f"Forbidden heavy ML/CUDA package inside site-packages: {rel}")
            continue
        if item.is_file() and _is_forbidden_artifact_name(item.name):
            violations.append(f"Forbidden artifact file: {rel}")
            continue
        models_dir = staging_dir / "data" / "models"
        if item.is_file() and models_dir in item.parents:
            allowed_posix = "data/models/custom/example_momentum_plugin.py.template"
            if rel_posix != allowed_posix:
                violations.append(f"Forbidden preloaded model/data file inside data/models: {rel}")
    return violations


def _ignore_dev_files(src_dir: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    rel_src = Path(src_dir).name.lower()
    for name in names:
        lower = name.lower()
        if lower in _FORBIDDEN_DIR_NAMES or _is_forbidden_artifact_name(name):
            ignored.add(name)
        elif rel_src == "models" and lower == "weights":
            # Avoid accidentally shipping large dev weight artifacts inside src/
            ignored.add(name)
    return ignored


def _copy_clean_tree(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=_ignore_dev_files)


def _should_skip_site_pkg(name: str) -> bool:
    lower = name.lower()
    if lower in _FORBIDDEN_DIR_NAMES:
        return True
    for prefix in _DEV_ONLY_SITE_PACKAGES_PREFIXES:
        p = prefix.lower()
        if lower == p or lower.startswith(f"{p}-") or lower.startswith(f"{p}."):
            return True
    return False


def assemble_embedded_python(
    embed_zip: Path,
    embed_target: Path,
    repo_root: Path = REPO_ROOT,
) -> Path:
    """
    Extract official Windows embeddable Python ZIP into `runtime/python-embed/`,
    rewrite `python<XY>._pth` to load external `APP_ROOT` & `APP_ROOT/src`, and
    populate runtime packages from `.cache/.venv/Lib/site-packages`.
    """
    embed_version = _infer_embed_version(embed_zip, PYTHON_EMBED_VERSION)
    py_tag = python_embed_tag(embed_version)

    if embed_target.exists():
        shutil.rmtree(embed_target)
    embed_target.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(embed_zip, "r") as zf:
        root_resolved = embed_target.resolve()
        for info in zf.infolist():
            member_path = (embed_target / info.filename).resolve()
            if member_path != root_resolved and root_resolved not in member_path.parents:
                raise RuntimeError(f"Unsafe path in embeddable ZIP archive: {info.filename}")
        zf.extractall(embed_target)

    # Configure python<XY>._pth so embeddable Python resolves external APP_ROOT & APP_ROOT/src
    pth_files = sorted(embed_target.glob("python*._pth"))
    pth_path = pth_files[0] if pth_files else (embed_target / f"python{py_tag}._pth")
    std_zip_name = f"python{py_tag}.zip"
    if not (embed_target / std_zip_name).is_file():
        matched_zips = sorted(embed_target.glob("python*.zip"))
        if matched_zips:
            std_zip_name = matched_zips[0].name
    pth_path.write_text(
        f"{std_zip_name}\n.\nLib\\site-packages\n..\\..\n..\\..\\src\nimport site\n",
        encoding="utf-8",
    )

    venv_site = repo_root / ".cache" / ".venv" / "Lib" / "site-packages"
    target_site = embed_target / "Lib" / "site-packages"
    if venv_site.is_dir():
        target_site.mkdir(parents=True, exist_ok=True)
        for entry in venv_site.iterdir():
            if _should_skip_site_pkg(entry.name):
                continue
            dst_entry = target_site / entry.name
            if entry.is_dir():
                shutil.copytree(entry, dst_entry, ignore=_ignore_dev_files)
            elif entry.is_file() and not entry.name.endswith((".pth", ".egg-link")):
                shutil.copy2(entry, dst_entry)
    return pth_path


def build_thin_launcher_exe(
    ico_path: Path,
    output_dir: Path,
    *,
    repo_root: Path = REPO_ROOT,
) -> Path:
    """Compile `desktop/launcher_stub.py` into a minimal windowed `MIE_Launcher.exe`."""
    cache_build = repo_root / ".cache" / "build"
    work_path = cache_build / "pyi_work"
    spec_path = cache_build / "pyi_spec"
    cache_build.mkdir(parents=True, exist_ok=True)

    stub_script = repo_root / "desktop" / "launcher_stub.py"
    excludes = [
        "src",
        "desktop",
        "config",
        "api",
        "storage",
        "analysis",
        "models",
        "quality",
        "acquisition",
        "core",
        "webview",
        "fastapi",
        "uvicorn",
        "starlette",
        "pydantic",
        "pydantic_settings",
        "aiosqlite",
        "numpy",
        "pandas",
        "polars",
        "pyarrow",
        "duckdb",
        "lightgbm",
        "scipy",
        "sklearn",
        "akshare",
        "httpx",
        "rich",
        "PIL",
    ]

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onefile",
        "--noconsole",
        "--clean",
        "--noconfirm",
        "--name",
        "MIE_Launcher",
        "--icon",
        str(ico_path),
        "--distpath",
        str(output_dir),
        "--workpath",
        str(work_path),
        "--specpath",
        str(spec_path),
    ]
    for mod in excludes:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(stub_script))

    proc = subprocess.run(cmd, cwd=str(repo_root), check=False, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"PyInstaller build failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
        )

    exe_path = output_dir / ("MIE_Launcher.exe" if sys.platform == "win32" else "MIE_Launcher")
    if not exe_path.is_file():
        raise FileNotFoundError(f"Expected built launcher binary missing: {exe_path}")
    return exe_path


def _resolve_embed_zip(
    *,
    explicit_path: Path | None,
    skip_download: bool,
    dry_run: bool,
    cache_build: Path,
    allow_unverified_embed: bool = False,
) -> Path | None:
    if explicit_path is not None:
        resolved = explicit_path.expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Provided --python-embed-zip not found: {resolved}")
        inferred = _infer_embed_version(resolved, PYTHON_EMBED_VERSION)
        if not dry_run:
            verify_embed_zip_sha256(
                resolved, inferred, require_pinned=not allow_unverified_embed
            )
        return resolved

    cached = cache_build / f"python-{PYTHON_EMBED_VERSION}-embed-amd64.zip"
    if cached.is_file():
        if not dry_run:
            verify_embed_zip_sha256(cached, PYTHON_EMBED_VERSION, require_pinned=True)
        return cached

    if skip_download or dry_run:
        return None

    if PYTHON_EMBED_VERSION not in PYTHON_EMBED_SHA256:
        raise RuntimeError(
            f"No pinned SHA-256 digest registered for Python {PYTHON_EMBED_VERSION}; "
            "cannot download unverified embeddable archive."
        )

    cache_build.mkdir(parents=True, exist_ok=True)
    tmp_dl = cached.with_suffix(".zip.part")
    try:
        req = urllib.request.Request(
            PYTHON_EMBED_URL,
            headers={"User-Agent": f"MIE-Builder/{APP_VERSION}"},
        )
        with urllib.request.urlopen(req, timeout=45.0) as resp, tmp_dl.open("wb") as fh:
            shutil.copyfileobj(resp, fh)
        verify_embed_zip_sha256(tmp_dl, PYTHON_EMBED_VERSION, require_pinned=True)
        tmp_dl.replace(cached)
        return cached
    except RuntimeError:
        if tmp_dl.exists():
            tmp_dl.unlink()
        raise
    except Exception as exc:
        if tmp_dl.exists():
            tmp_dl.unlink()
        print(f"[WARN] Could not download embeddable Python ({PYTHON_EMBED_URL}): {exc}")
        return None


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            total += item.stat().st_size
    return total


def _create_zip_and_sha256(staging_dir: Path, zip_path: Path, sha_path: Path) -> None:
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for item in sorted(staging_dir.rglob("*")):
            arcname = f"{staging_dir.name}/{item.relative_to(staging_dir).as_posix()}"
            if item.is_dir():
                if not any(item.iterdir()):
                    zf.writestr(f"{arcname}/", "")
            else:
                zf.write(item, arcname=arcname)

    digest = hashlib.sha256()
    with zip_path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    sha_hex = digest.hexdigest()
    sha_path.write_text(f"{sha_hex}  {zip_path.name}\n", encoding="utf-8")


def run_build(
    *,
    skip_frontend_build: bool = False,
    skip_embed_download: bool = False,
    python_embed_zip: Path | None = None,
    allow_unverified_embed: bool = False,
    dry_run: bool = False,
    output_dir: Path | None = None,
    install_root_launcher: bool = True,
    launcher_only: bool = False,
    repo_root: Path = REPO_ROOT,
) -> BuildPlan:
    """Execute portable release validation, root `.exe` build, or full assembly."""
    out_root = (output_dir or (repo_root / "dist_release")).expanduser().resolve()
    staging_dir = out_root / "Market_Insight_Engine"
    zip_name = f"Market_Insight_Engine_v{APP_VERSION}_win64_portable.zip"
    zip_path = out_root / zip_name
    sha_path = out_root / f"{zip_name}.sha256"
    cache_build = repo_root / ".cache" / "build"
    desktop_icon = repo_root / "desktop" / "assets" / "mie_icon.ico"
    ico_path = desktop_icon if desktop_icon.parent.is_dir() else (cache_build / "mie_icon.ico")

    # 1. Verify mandatory source directories & convert favicon SVG verbatim -> ICO
    for req_dir in (repo_root / "src", repo_root / "desktop", repo_root / "config"):
        if not req_dir.is_dir():
            raise FileNotFoundError(f"Required source directory missing: {req_dir}")
    if not (repo_root / "config" / "custom_theme.css").is_file():
        raise FileNotFoundError("Missing config/custom_theme.css external theme template.")

    if not dry_run:
        _ensure_build_tools_installed(require_pyinstaller=True, require_pillow=True)

    svg_text, svg_src = resolve_favicon_svg_text(repo_root)
    if dry_run:
        # Strict zero-write dry run: parse SVG only; never overwrite icons or create dirs.
        ET.fromstring(svg_text.strip())
        print(
            f"[ICON] Dry-run validated {svg_src.relative_to(repo_root)} "
            f"(no files written; target={ico_path.name})"
        )
    else:
        convert_svg_to_ico(svg_text, ico_path)
        if ico_path != cache_build / "mie_icon.ico":
            cache_build.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ico_path, cache_build / "mie_icon.ico")
        print(f"[ICON] Converted verbatim {svg_src.relative_to(repo_root)} -> {ico_path}")

    embed_zip = _resolve_embed_zip(
        explicit_path=python_embed_zip,
        skip_download=skip_embed_download,
        dry_run=dry_run,
        cache_build=cache_build,
        allow_unverified_embed=allow_unverified_embed,
    )

    plan = BuildPlan(
        version=APP_VERSION,
        staging_dir=staging_dir,
        output_dir=out_root,
        zip_path=zip_path,
        sha256_path=sha_path,
        ico_path=ico_path,
        embed_zip=embed_zip,
        embed_present=embed_zip is not None,
        excluded_patterns=tuple(sorted(_FORBIDDEN_DIR_NAMES | _FORBIDDEN_FILE_SUFFIXES)),
    )

    if dry_run:
        if not (repo_root / "web" / "dist" / "index.html").is_file():
            raise FileNotFoundError("web/dist/index.html missing during --dry-run check.")
        print(
            f"DRY_RUN_OK version={APP_VERSION} staging={staging_dir} "
            f"icon={ico_path.name} embed_cached={plan.embed_present}"
        )
        return plan

    if launcher_only:
        # Builds `MIE_Launcher.exe` strictly in project root (never touches OS Desktop)
        root_exe = build_thin_launcher_exe(ico_path, repo_root, repo_root=repo_root)
        exe_mb = root_exe.stat().st_size / (1024.0 * 1024.0)
        print(f"LAUNCHER_ONLY_OK exe={root_exe} ({exe_mb:.2f} MB)")
        return plan

    # 2. Frontend build unless skipped
    if not skip_frontend_build:
        npm_exe = shutil.which("npm.cmd") or shutil.which("npm")
        if not npm_exe:
            raise RuntimeError("`npm` executable not found; pass --skip-frontend-build.")
        res = subprocess.run(
            [npm_exe, "run", "build"],
            cwd=str(repo_root / "web"),
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Frontend build failed with exit code {res.returncode}")

    web_dist = repo_root / "web" / "dist"
    if not (web_dist / "index.html").is_file():
        raise FileNotFoundError(f"Missing compiled frontend dist: {web_dist / 'index.html'}")

    # 3. Clean & assemble staging_dir
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    exe_path = build_thin_launcher_exe(ico_path, staging_dir, repo_root=repo_root)
    root_upgrade_md = repo_root / "UPGRADE.md"
    if root_upgrade_md.is_file():
        shutil.copy2(root_upgrade_md, staging_dir / "UPGRADE.md")
    else:
        (staging_dir / "UPGRADE.md").write_text(
            UPGRADE_MD_TEMPLATE.format(version=APP_VERSION),
            encoding="utf-8",
        )
    for doc_name in ("README.md", "README_CN.md", "CHANGELOG.md", "LICENSE", ".env.example"):
        doc_src = repo_root / doc_name
        if doc_src.is_file():
            shutil.copy2(doc_src, staging_dir / doc_name)

    for doc_rel in ("docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md", "docs/UX_CHANGES_0.9.x.md"):
        doc_src = repo_root / doc_rel
        if doc_src.is_file():
            dst_doc = staging_dir / doc_rel
            dst_doc.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(doc_src, dst_doc)

    readme_assets_src = repo_root / "docs" / "assets" / "readme"
    if readme_assets_src.is_dir():
        _copy_clean_tree(readme_assets_src, staging_dir / "docs" / "assets" / "readme")

    _copy_clean_tree(repo_root / "src", staging_dir / "src")
    _copy_clean_tree(repo_root / "desktop", staging_dir / "desktop")
    _copy_clean_tree(repo_root / "config", staging_dir / "config")
    _copy_clean_tree(web_dist, staging_dir / "web" / "dist")
    custom_models_stage = staging_dir / "data" / "models" / "custom"
    custom_models_stage.mkdir(parents=True, exist_ok=True)
    tpl_src = repo_root / "src" / "models" / "templates" / "example_momentum_plugin.py.template"
    if tpl_src.is_file():
        shutil.copy2(tpl_src, custom_models_stage / tpl_src.name)
    (staging_dir / "logs").mkdir(parents=True, exist_ok=True)

    embed_dir = staging_dir / "runtime" / "python-embed"
    if embed_zip is not None:
        assemble_embedded_python(embed_zip, embed_dir, repo_root=repo_root)
        print(f"[EMBED] Assembled python-embed runtime from {embed_zip.name}")
    else:
        py_tag = python_embed_tag(PYTHON_EMBED_VERSION)
        embed_dir.mkdir(parents=True, exist_ok=True)
        (embed_dir / f"python{py_tag}._pth.template").write_text(
            f"python{py_tag}.zip\n.\nLib\\site-packages\n..\\..\n..\\..\\src\nimport site\n",
            encoding="utf-8",
        )
        (embed_dir / "README_EMBED.txt").write_text(
            "Windows embeddable Python ZIP was skipped or unavailable offline.\n"
            f"Download {PYTHON_EMBED_URL} and re-run with --python-embed-zip <path>.\n",
            encoding="utf-8",
        )

    violations = validate_portable_purity(staging_dir)
    if violations:
        raise RuntimeError("Portable bundle purity check failed:\n" + "\n".join(violations))

    _create_zip_and_sha256(staging_dir, zip_path, sha_path)
    if install_root_launcher:
        shutil.copy2(exe_path, repo_root / exe_path.name)
    exe_mb = exe_path.stat().st_size / (1024.0 * 1024.0)
    dir_mb = _dir_size_bytes(staging_dir) / (1024.0 * 1024.0)
    zip_mb = zip_path.stat().st_size / (1024.0 * 1024.0)
    print(
        f"PORTABLE_BUILD_OK exe={exe_path.name} ({exe_mb:.2f} MB) "
        f"dir={dir_mb:.2f} MB zip={zip_path.name} ({zip_mb:.2f} MB)"
    )
    return plan


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build Market Insight Engine portable Windows release."
    )
    parser.add_argument("--skip-frontend-build", action="store_true")
    parser.add_argument("--skip-embed-download", action="store_true")
    parser.add_argument("--python-embed-zip", type=Path, default=None)
    parser.add_argument("--allow-unverified-embed", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--launcher-only", action="store_true")
    parser.add_argument("--no-root-launcher", action="store_true")
    parser.add_argument("--output-dir", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    run_build(
        skip_frontend_build=bool(args.skip_frontend_build),
        skip_embed_download=bool(args.skip_embed_download),
        python_embed_zip=args.python_embed_zip,
        allow_unverified_embed=bool(args.allow_unverified_embed),
        dry_run=bool(args.dry_run),
        install_root_launcher=not bool(args.no_root_launcher),
        launcher_only=bool(args.launcher_only),
        output_dir=args.output_dir,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
