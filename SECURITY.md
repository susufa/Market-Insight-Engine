# Security Policy

## Supported Versions

Only the current release line receives security fixes:

| Version | Supported |
| :--- | :--- |
| `0.3.x` | Yes |
| `< 0.3.0` (`beta*`) | No (upgrade to `0.3.0+`) |

## Reporting a Vulnerability

**Please do NOT disclose unpatched security vulnerabilities in public GitHub Issues or Pull Requests.**

To report a security issue privately:

1. Use **GitHub Security Advisories** (`Security` tab -> `Report a vulnerability`) on the repository.
2. Or contact the maintainer security inbox (`security@market-insight-engine.local` — replace with maintainer email on public fork/org hosting) with steps to reproduce, affected files, and impact assessment.

### Response SLA

- **Acknowledgement**: Within **72 hours** of report receipt.
- **Triage & Initial Assessment**: Within **7 business days**.
- **Patch & Coordinated Disclosure**: Security fixes are released as prioritized patch versions with CVE/advisory notes once verified.

## Security Architecture & Defensive Boundaries

Market Insight Engine (`0.3.0`) enforces defense-in-depth across local execution and containerized deployments:

1. **Local-First Binding & Bearer Authentication**:
   - Defaults to loopback binding (`MIE_HOST=127.0.0.1`) with constant-time Bearer token validation (`MIE_API_TOKEN` or ephemeral `.cache/runtime/api_token` created with owner-only `0600` / Windows owner ACLs).
   - `production` and `unknown` environments fail closed: read endpoints require authentication (`MIE_AUTH_REQUIRE_FOR_READS` effectively `true`) and synthetic/mock providers are permanently blocked (`403 Forbidden`).
2. **Zero-Pickle Safe Model Artifacts**:
   - Only registered safe serialization formats (`json_params_v1`, `lgbm_text_v1`, etc.) are allowed; dangerous deserializers (`pickle`, `joblib`, `marshal`, `dill`, `eval`, `exec`, `yaml`) are blocked and artifact loading requires full SHA-256 manifest verification.
3. **DuckDB & Path Containment Sandboxing**:
   - File paths are canonicalized against configured roots rejecting path traversal and symlink escapes.
   - DuckDB runs with native directory sandboxing (`allowed_directories` / restricted external access) and parameterized queries.
4. **Network, Proxy & Rate-Limiting Hardening**:
   - Upstream provider configuration validates external HTTPS URLs and blocks private/loopback SSRF targets.
   - Right-most `X-Forwarded-For` parsing honors only explicitly configured `MIE_TRUSTED_PROXIES`, protecting sliding-window rate limits and auth-failure lockouts against header spoofing.
   - Frontend stores tokens exclusively in `sessionStorage` (never `localStorage`), sanitizes exported CSV cells against formula injection, and builds with strict CSP (zero inline `<script>`).
