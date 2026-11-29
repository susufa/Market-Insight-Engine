## Summary

<!-- Describe what this PR changes and why. -->

## Change Type

- [ ] Bug fix (`fix`)
- [ ] New feature / enhancement (`feat`)
- [ ] Security hardening (`security`)
- [ ] Documentation / DevOps (`docs` / `chore`)
- [ ] Refactor / Tests (`refactor` / `test`)

## Verification Checklist

- [ ] `ruff check src tests config scripts` passed with 0 errors
- [ ] `mypy src` passed with 0 errors
- [ ] `pytest tests/ -m "not live" --no-cov` passed 100%
- [ ] Frontend checks passed (`cd web && npx tsc --noEmit && npm run test && npm run build`)
- [ ] CSP check verified (no inline `<script>` in `web/dist/index.html`)

## Security & Cache Boundary Checklist

- [ ] No `pickle`, `joblib`, `eval`, `exec`, or unsanitized deserializers introduced
- [ ] No hardcoded API tokens, credentials, or local machine absolute paths
- [ ] All rebuildable caches/outputs respect `.cache/` and do not pollute `data/` or git history
