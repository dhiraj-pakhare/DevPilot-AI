# Security Audit & Threat Model (Phase 11)

## Threat Model & Implemented Controls

| Threat | Control |
| --- | --- |
| Malicious repository contents / prompt injection | All source code, comments, diffs, stdout, and stderr are wrapped inside `<repository_data>` / `<diff_data>` / `<test_output>` tags and marked as untrusted data. |
| Path traversal & symlink escapes | `resolve_safe_task_path()` rejects absolutes, backslashes, null bytes, `..`, and symlinks anywhere along the path; verifies final path stays inside `WORKSPACE_DIR/_tasks/<execution_id>/`. |
| Protected-file modification | `.git`, `.env`, `.env.*` (except templates), `*.pem`, `*.key`, `.ssh`, `id_rsa*`, `credentials.json`, and `service-account*.json` are blocked in indexing, patching, and Git commits. |
| Secret exposure | `redact_secrets()` scrubs configured API keys, `AIza...` keys, `Bearer` tokens, and `api_key=...` patterns from LLM errors, test logs, Git errors, and structured JSON logs. |
| Arbitrary command execution | No `shell=True` anywhere. Docker test execution uses an explicit allowlist of commands (`python_pytest`, `python_unittest`, `node_npm_test`, `go_test`, `java_maven_test`, `java_gradle_test`). |
| Approval bypass / stale diff | `APPROVAL_API_TOKEN` checked via `hmac.compare_digest` (disabled if unset). Token stays server-side in Next.js Route Handlers. Decisions bind to exact `diff_sha256` and auto-invalidate on diff changes. Critical review findings override `approved` to `rejected`. |
| SSRF / unsafe remotes | `parse_github_url()` requires `https://github.com/<owner>/<repo>` with exact hostname match, no credentials, no custom ports, no traversal. PR service verifies `origin` matches connected URL. |
| Cross-task workspace access | `create_task_workspace()` rejects unsafe `execution_id` values and enforces `_tasks` containment. |
| Resource exhaustion | Single-clone lock, single-index lock, single-Docker-container lock, 50 MB repo limit, 5,000 tracked files, 1 MB file limit, 1 GB container memory, 1 CPU, 64 PIDs, 120s timeout, 64 KB output truncation. |

## Residual Risks

- **Docker isolation:** Containers share the Linux VM kernel (on macOS, Docker Desktop's VM). Docker is defense-in-depth, **not** a perfect boundary for actively hostile code.
- **Single-operator auth:** `APPROVAL_API_TOKEN` protects single-operator deployments; multi-user RBAC/OIDC is out of scope for Phase 11.
- **Prompt injection:** Delimiters reduce risk but cannot eliminate LLM misbehavior alone; deterministic backend policy checks enforce the actual security boundaries.
