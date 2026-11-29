# Contributing to Market Insight Engine (MIE)

Thank you for your interest in contributing to **Market Insight Engine**! Please review these guidelines before opening an issue or pull request.

## 1. Local Development Environment

- **Python**: `3.11+` (`>=3.11` required)
- **Node.js / npm**: `20.19+` or `22+` LTS (tested with Node 24 / npm 11 as well)

### Setup

```powershell
# Windows PowerShell
python -m venv .cache\venv
.\.cache\venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env
```

```bash
# Linux / macOS
python3 -m venv .cache/venv
source .cache/venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Install frontend dependencies and build static UI assets:

```bash
cd web
npm install
npm ci
npm run build
cd ..
```

## 2. Unified `.cache/` Cache Convention

All rebuildable virtual environments, tool caches, logs, and runtime files are strictly consolidated inside `.cache/`:

- Python venv: `.cache/venv/`
- Tool caches: `.cache/pytest/`, `.cache/ruff/`, `.cache/mypy/`, `.cache/coverage/`, `.cache/vite/`, `.cache/ts/`
- Logs & ephemeral runtime tokens: `.cache/logs/`, `.cache/runtime/`

Use `python scripts/clean_cache.py --dry-run` (and without `--dry-run`) to safely clear rebuildable caches. Persistent user datasets under `data/` and `web/node_modules/` are explicitly protected by `clean_cache.py`.

## 3. Mandatory Pre-Commit Quality Gates

Every PR must pass all offline backend and frontend checks with zero errors:

```powershell
# Backend lint, typecheck & offline tests
.\.cache\venv\Scripts\ruff.exe check src tests config scripts
.\.cache\venv\Scripts\mypy.exe src
.\.cache\venv\Scripts\pytest.exe tests/ -m "not live" --no-cov

# Frontend typecheck, Vitest unit tests, production build & CSP validation
cd web
npx tsc --noEmit
npm run test
npm run build
```

Rules:
- Never introduce `pickle`, `joblib`, `eval`, `exec`, or unsanitized `yaml.load`.
- Never place inline `<script>` tags inside `web/dist/index.html` (preserve strict CSP).
- Never commit `.env`, API tokens, `data/`, `.cache/`, or real market datasets.
- Never run `@pytest.mark.live` tests in offline CI.

## 4. Branching, Commits & Model Extensions

- **Branches**: Use descriptive prefixes (`feat/...`, `fix/...`, `docs/...`, `chore/...`).
- **Commits**: Follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `test:`, `chore:`, `security:`).
- **Custom Quantitative Predictors**: See [`docs/CUSTOM_MODEL_GUIDE.md`](docs/CUSTOM_MODEL_GUIDE.md) for implementing `BasePredictor` plugins via `mie.predictors` entry points without modifying core registry internals.
