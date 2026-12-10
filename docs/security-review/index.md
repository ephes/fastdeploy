# Security review (September 2025)

These nine documents analyse findings of an external design review from September 2025
against the code of that time (`4a8fa33`; they were added together with the first fix in
`f305710`). Their file references, line numbers and code excerpts show the code as it was then,
with the user name in home paths replaced by `<user>`; they are kept as analysis, not as a
description of the current implementation.

The status column only names a change where a commit records it. "No recorded change" means
that no commit says it addressed the finding; it does not mean the finding is still valid
in full.

| Review | Topic | Status recorded in commits |
|---|---|---|
| [01](01-secrets-environment-variables.md) | Secrets in environment variables and `sudo --preserve-env` | `f305710`: deployment data goes to a temporary config file instead of environment variables, `--preserve-env` and `SETENV` are removed; `98e68a9` changes the file mode to `0640` and moves the files to `/var/tmp`. |
| [02](02-process-isolation-systemd.md) | Process isolation and systemd sandboxing | `2be87ef` and `98e68a9`: progressive systemd hardening, see [systemd hardening](../systemd-hardening.md). The unit files named there were removed in `796999d`; the live unit comes from ops-deploy. No transient `systemd-run` unit per deployment. |
| [03](03-jwt-token-security.md) | JWT algorithm and key management | Tokens are still signed with the one symmetric `SECRET_KEY` (HS256 by default). `7bb5628` replaces python-jose with PyJWT; `02af72b` refuses user tokens without a representable `exp`; `7cb0ab9` requires a `SECRET_KEY` of at least 32 bytes and removes the config token type. |
| [04](04-remote-deployment-keys.md) | Key strategy for remote deployments | No recorded change. |
| [05](05-api-design-issues.md) | Non-RESTful routes and inconsistent authentication | `7cb0ab9` removes `GET /deployed-services/` and restricts `DELETE /services/{id}` and `POST /services/sync` to administrators. The route layout is unchanged. |
| [06](06-websocket-token-expiry.md) | WebSocket token expiry and re-authentication | Partially addressed, see the status section of the document: `1ada0d6` (one expiry timer per connection, replaced on re-authentication), `840eb2a` (send and close deadlines), `4568e1f` (session-expired notice) and `fc0ec67` (expiry bar and in-place renewal in the web interface). |
| [07](07-concurrency-queuing-strategy.md) | Concurrency limits and queuing | Partially mitigated: `197b35c` enforces one active deployment per service (`409`), `ba524e7` finishes orphaned deployments as failed. No global pool, rate limit or queue. |
| [08](08-ansible-integration.md) | ansible-runner and ARA | No recorded change. |
| [09](09-observability-monitoring.md) | OpenTelemetry and structured logging | No recorded change. |
