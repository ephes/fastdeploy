# Authentication & Authorization

fastDeploy uses JWT-based authentication with three distinct token types (user, service and deployment), each providing specific authorization scopes. All tokens are signed using HMAC-SHA256 (HS256) and include automatic expiration checking.

Credential refusals keep the fixed 401 message and Bearer challenge. Each refusal
creates a new exception and header mapping so traceback state is request-local.

## Token Types

### User Token (Access Token)

**Purpose**: Authenticate human users for API and UI access

**Obtaining**: POST `username` and `password` to `/token` endpoint

**Payload Structure**:
```json
{"type": "user", "user": "<username>", "exp": "<expiration>"}
```

**Default Expiration**: 30 minutes

HTTP and WebSocket authentication both accept signed user tokens with an
integer expiry, including legacy strings containing an integer Unix timestamp.
Both require the expiry: a user token without `exp`, or with one that cannot be
represented as a UTC datetime, is refused on every interactive path (HTTP 401,
WebSocket close 1008), so every user session is time limited. HTTP accepts a
token through the second of its `exp` and refuses it from the next one; a
WebSocket admits it only before the `exp` instant; an authenticated socket is
closed five seconds (`EXPIRY_GRACE_SECONDS`) after that instant unless it
re-authenticates with a newer token.

The web interface uses that re-authentication to extend a session: two minutes
before the token's `exp` it shows the remaining time and a password field ("Stay
signed in"). The password goes to `POST /token` like a login; the new token
replaces the old one in memory and is sent as an authentication frame on the open
WebSocket, so page and live updates continue. There is no refresh token and
nothing is kept in web storage: extending a session always needs the password.
The interface reads `exp` from the token without checking the signature and
compares it with the browser clock; a clock that is off moves the notice.

When server code calls `create_access_token()`, omitting `expires_delta` uses a
15-minute default. An explicit `timedelta(0)` or any negative lifetime issues a
token that is already expired. The login endpoint supplies its configured lifetime explicitly.

The browser binds a user token to the API base used for login. Changing that base
ends the session immediately, clears credentials and cached stores, and disposes
the websocket. Log in again at the new destination. Pending login and REST results
from the previous destination are discarded, even if settings are changed back;
cached authenticated clients cannot issue requests after their session ends.

Login throttle and process-wide capacity admission run before acquiring a
DB-backed bus/UoW. A refused request acquires no database connection. Admitted
requests hold their capacity slot through password work and database cleanup;
cancellation waits for owned hash work, and dependency acquisition failures return
the slot without counting a password failure.

**Failed login limit**: `POST /token` answers `429` with a `Retry-After` header once a user name had
`LOGIN_FAILURE_LIMIT` (default 10) failed attempts from one client address, or one client address had
`LOGIN_ADDRESS_FAILURE_LIMIT` (default 50) failed attempts for any user names, inside
`LOGIN_FAILURE_WINDOW_SECONDS` (default 900). An IPv4 client is counted by its address, an IPv6 client by
its /64 prefix (one host usually controls the whole prefix); IPv4-mapped IPv6 addresses count as the
IPv4 address. Pending password checks count while they run. A failed
attempt counts for a full window from the time its outcome is recorded. A successful login clears the
count for that user name and address; `LOGIN_FAILURE_LIMIT=0` turns the limit off. The counts are kept
in memory by the API process (a restart clears them; with several worker processes each one counts on
its own). The client address is the one the ASGI server reports: behind a reverse proxy, uvicorn must
trust the proxy's forwarded headers
(its default for a proxy on `127.0.0.1`, see `--forwarded-allow-ips`), otherwise every client shares the
proxy's address and the per-address limit applies to all of them together. The password hash check runs
in a worker thread and is also spent on unknown user names, so a login attempt does not block the API,
and a failed login takes about as long for an unknown user name as for an existing one. The match is
approximate: the first dummy check of a process also creates the hash it checks against, and it
holds only while the stored hashes have the cost `PASSWORD_HASH_ROUNDS` sets (default 12, the cost
passlib used).

**Password hashes** are bcrypt (`$2b$`, cost `PASSWORD_HASH_ROUNDS`, default 12), made and checked
with the `bcrypt` package directly. Hashes made by earlier releases through passlib (`$2a$`, `$2b$`,
`$2y$`) keep verifying unchanged; like passlib, only the first 72 bytes of a password count, and
passwords containing a NUL character or longer than 4096 characters are refused.
`PASSWORD_HASH_ALGORITHM` accepts only `bcrypt`.

**Permitted Operations**:
- View and manage services
- View deployment history
- Generate and revoke service tokens, delete services and synchronize services from the
  filesystem only if listed in `SERVICE_TOKEN_ADMIN_USERS` (otherwise 403)

### Service Token

**Purpose**: Authenticate services for initiating deployments

**Obtaining**: POST to `/service-token` with an administrator user token, or on the server with
`python commands.py issueservicetoken --service S --user U --days N [--origin O]` (prints only the token).

The API and CLI both require an existing service and user, a nonblank origin and a lifetime
from 1 to `SERVICE_TOKEN_MAX_EXPIRE_DAYS`. In the API, `expiration_in_days` must be a JSON integer
when supplied. Booleans, strings and floating-point numbers return **422** before issuance.
With a valid request body, the API checks administrator membership (**403**) before applying the
issuance rules (**422** if refused). A refused request creates no token record.

FastDeploy has no stored admin/staff role. `SERVICE_TOKEN_ADMIN_USERS` is an explicit JSON list of
existing user names (for example `SERVICE_TOKEN_ADMIN_USERS='["operator"]'`). It defaults to `[]`:
all logged-in users receive 403 on issuance, service deletion and service sync until an operator
configures an administrator.
The check uses the authenticated database user, not claims supplied by the client. The web UI
obtains a service token when starting a run, so non-admin users can still log in and view history
but cannot start new runs through the UI. The services list shows the issuance error and sends
no deployment request when issuance is refused. Existing service tokens keep their expiry, revocation
and legacy-grace behavior; removing an issuer from the list does not revoke their tokens.
The server-local CLI remains an out-of-band administrative operation; `--user` attributes the
token to an existing user and does not grant that user API issuance rights.

**Payload Structure**:
```json
{"type": "service", "service": "<service_name>", "origin": "<origin>", "user": "<creator>", "jti": "<token id>", "exp": "<expiration>"}
```

**Expiration Range**: 1 day by default in the API, at most `SERVICE_TOKEN_MAX_EXPIRE_DAYS` (default 90).
The dashboard starts at seven days or the configured cap, whichever is lower.
The token form accepts whole numbers within the server's range and supports
submission with Enter.

**Revocation**: Every issued service token is recorded in the `service_token` table with its id
(`jti`), service, origin, user and expiry. A service token is only accepted while its record exists,
is not revoked and the user who obtained it still exists. Revoke a token with
`DELETE /service-token/{jti}` (an authenticated user listed in `SERVICE_TOKEN_ADMIN_USERS`) or `python commands.py revokeservicetoken <jti>`;
`python commands.py listservicetokens` lists the issued tokens. The `jti` is returned when the token
is issued and is also readable from the token payload. Revocation does not affect deployments that
are already running (they use their own deployment token). API revocation returns 403 for
non-admin users before looking up the id, whether it exists or not. Administrators may
revoke any service token; repeating a revocation preserves its original revocation time.

**Cleanup**: Every issued token adds a record (the web frontend issues a 1-day token per deployment).
Records of tokens that expired or were revoked more than `SERVICE_TOKEN_RETENTION_DAYS` (default 30)
days ago are deleted whenever a new service token is issued. To clean up explicitly (for example from
a cron job), run `python commands.py purgeservicetokens [--older-than-days N]`. A deleted record's
token is rejected as unknown, just like an expired or revoked one.

**Legacy tokens**: Service tokens issued before revocation support have no `jti` and cannot be
revoked. They are rejected unless `LEGACY_SERVICE_TOKENS_ACCEPTED_UNTIL` is set to a point in time
(ISO 8601, for example `2026-11-01T00:00:00+00:00`; without a timezone UTC is assumed). Until then
they are still accepted if the user who obtained them exists.

**October 2026 cutover.** The migration procedure was to issue replacements with
`commands.py issueservicetoken` or `POST /service-token`, update each consumer
(including Echoport), and verify that it could start its registered job. The
controller's grace period for tokens without a `jti` ended on 2026-10-31 at 00:00 UTC.

For current configuration, ops-control supplies `FastdeployConfig` to the ops-deploy
pyinfra service. Its optional `legacy_service_tokens_accepted_until` field renders
`LEGACY_SERVICE_TOKENS_ACCEPTED_UNTIL` in the managed environment. An empty field
omits the setting. Both an omitted setting and an elapsed deadline reject tokens
without a `jti`. See the [FastDeploy deployment guide](deployment.md#installing-fastdeploy).

**Permitted Operations**:
- Start deployments for the specified service
- View deployment details for the service

**Example Workflow**:
1. Administrator logs into web interface with user token
2. Generates service token for specific service
3. Stores service token in CI/CD system (e.g., GitHub Secrets)
4. CI/CD uses service token to trigger deployments after successful builds

### Deployment Token

**Purpose**: Authenticate deployment processes for status reporting

**Generation**: Automatically created when deployment starts

**Payload Structure**:
```json
{"type": "deployment", "deployment": "<deployment_id>", "exp": "<expiration>"}
```

**Default Expiration**: 480 minutes (`DEPLOYMENT_ACCESS_TOKEN_EXPIRE_MINUTES`). How long an unfinished
deployment blocks the next start does not depend on it, see [deployment admission](endpoints.md#post-deployments).

**Permitted Operations**:
- Report step progress for the specific deployment
- Mark deployment as finished

**Usage**: Written as `access_token` to the deployment's config file (mode `0640`), which the deploy
task reads and passes to the deploy script with `--config`; it is not passed in an environment variable

### Config tokens (removed)

Earlier releases accepted signed tokens of type `config` for `GET /deployed-services/`. Nothing
ever issued them, and the endpoint is gone: such a token is refused (401) everywhere, and the old
path answers 404.

## Security Considerations

- All API endpoints except `/token`, `/livez`, `/frontend-config` and the API docs (`/docs`,
  `/openapi.json`) require authentication; the static web interface is public too
- `SECRET_KEY` signs every token and must be at least 32 bytes (UTF-8); a shorter key stops
  startup with an error that does not include the value
- Invalid or expired tokens result in HTTP 401 Unauthorized
- Token validation includes signature verification and expiration checking
- Tokens should be transmitted over HTTPS in production
- Service registration requires out-of-band administrative access (cannot be done via API)

JWT signing and verification use PyJWT with an explicit HMAC algorithm (`HS256` by default;
`TOKEN_SIGN_ALGORITHM` also accepts `HS384` and `HS512`). Existing python-jose tokens remain
valid with the same secret and algorithm. No asymmetric signing dependency is needed.
Expiry retains the previous whole-second boundary. The shared decoder still reads tokens
without `exp`, and every issuance path adds `exp`; user tokens without it are refused (see
above). Service tokens are bounded by their recorded expiry; their revocation and the
legacy grace deadline remain unchanged.

## Response privacy

`POST /token`, `POST /service-token` and `GET /services/`
return `Cache-Control: private, no-store` and `Vary: Authorization`, including authentication
and validation errors. Existing `Vary` values (such as CORS `Origin`) are preserved. Browsers
and proxies must not store these credential/configuration responses; fetch them again with
current authorization. This does not change credential roles: service reads require a user
token, and service-token issuance requires an allowlisted user. Service and deployment tokens
cannot read the service list.

## Restore input policy

All deploy, backup and restore runs use the single `POST /deployments/` endpoint. The verified
service token selects the service and its registered executable. Body or query service identifiers
cannot select another service. Recorded tokens must also match the service and user in their record.

Echoport backup runners read `context.env.ECHOPORT_ACTION`
(`restore` selects restore; some variants strip whitespace and lowercase it), `ECHOPORT_BUCKET`
and `ECHOPORT_KEY`. FastDeploy uses the normalized action to detect restores. FastDeploy checks these inputs
before storing a deployment, publishing events or launching a runner. A restore, or any supplied
`ECHOPORT_KEY`, requires an explicit policy keyed by the **authenticated service name**:

```shell
RESTORE_POLICIES='{"echoport-backup":{"bucket":"backups","prefixes":["archive/","work_app/"]}}'
```

Use the actual registered service name and the object prefixes of every Echoport target that runs
through it; they need not have the same name. A shared runner (such as `echoport-backup`, which
serves several targets) lists each target's prefix, and a renamed target lists its old prefix too
while restorable archives remain there. `prefixes` must be a nonempty list. Prefixes end in `/` and
consist of ASCII letters, digits, `_`, `-` and `/` between nonempty components. The request must
explicitly supply the configured bucket and a key below one of those prefixes.
Keys allow ASCII letters, digits, `_`, `-`, `.`, and `/` between nonempty components; `..` anywhere,
`.` components, absolute paths, URL schemes, percent encoding, backslashes and control characters
are rejected. Missing policy, missing/wrong bucket or invalid/missing key returns 422 with a clear
error and starts nothing. Defaults deny restores; ordinary deploys and backups without an archive
key need no policy. This policy does not validate archive contents or replace runner-side checksum,
extraction and destination checks. Other runner-specific context remains subject to the registered
runner's own validation.

### Upgrading

Unset, both settings fail closed: no user can issue tokens through the API or start runs from the
web UI (403), and every Echoport restore is refused with 422 before anything starts. Already issued
service tokens keep working, scheduled backups are unaffected (they send `ECHOPORT_KEY_PREFIX`,
not `ECHOPORT_KEY`), and the server-local `issueservicetoken` command that provisioning uses is
unchanged.

To keep the web UI and restores available, set `SERVICE_TOKEN_ADMIN_USERS` and a
`RESTORE_POLICIES` entry for every runner service that should support restores in the managed
application environment before restarting FastDeploy. Both values are JSON. No database migration
or token rotation is required. Existing tokens are subject to the restore input policy on their
next restore request. In ops-control's FastDeploy configuration, set
`service_token_admin_users` (or `service_token_admin_initial_user` for the initial
account) and `restore_policies`. The pyinfra service renders these values on deployment.

### Authentication failures and capacity

Invalid credentials retain the existing 401 response. Database and other unexpected
backend failures return a generic 500, with an exception category in the API log
(`request_failed category=...`), never passwords, tokens, SQL or exception text.
Backend failure does not consume the failed-password allowance or erase earlier failures.

`LOGIN_MAX_CONCURRENT` (default 4, range 1–64) limits complete authentication
operations per API process, independently of address/username throttling. Saturation
returns 429 with `Retry-After: 1` immediately, without queuing a hash or recording a
password failure. Cancellation holds capacity until any running hash thread exits.
Cancelled attempts remain counted under the existing failed-login policy.
After dependency cleanup the process-wide slot is released even if discarding a
pending login reservation raises. Any original dependency error remains in the
cleanup error's exception chain.
With multiple API processes each process has its own capacity and attempt counters.

Login rechecks the persisted user id and password hash after password verification.
A concurrent password rotation, deletion or replacement refuses the old login.
Password hashing runs outside database locks.
Service token origins must be nonblank strings of at most 255 Unicode characters,
without NUL; HTTP and CLI reject invalid origins before issuance or retention cleanup.

JWT `iat`/`exp` claims accept finite integral numbers and legacy integer strings;
booleans, fractional dates and nonfinite numbers are invalid credentials.
Future `iat` and whole-second expiry comparison remain supported; `exp` is optional only
for non-user tokens.
Each browser login submission owns its result, superseding earlier submissions
(including when the new form is incomplete). Logout also invalidates pending attempts.
Form-encoded password bodies live only in per-request options, never shared client defaults.

Deleting a service, including a forced filesystem sync deletion, revokes its recorded
service tokens in the same transaction. A later service with the same name requires
new tokens. Failed deletions roll back token retirement. Issuance and deletion use
the service row lock: a racing issuance is either committed before deletion and
revoked, or refused when its service identity has changed. The requested lifetime
and stale-record retention cutoff use the time after locked service revalidation.
Issuance signs the JWT before adding its record or pruning stale records, and
returns it only after the transaction commits. Legacy tokens without `jti` cannot
be retired individually. Keep their optional migration grace disabled when reusing
service names.


### Launch-time service authority and identity claims

`POST /deployments/` carries its service JWT into admission and checks it again
after acquiring the service lock. In the same transaction it locks the token
record, then the issuing user, and checks revocation, record/JWT expiry, current
user existence and selected service identity. Deletion/sync take service then
token locks; individual revocation takes only the token lock. The shared user
lock prevents deletion until admission commits. Changed authority during a wait
returns 401 without creating deployments, steps or runners. The legacy cutoff
is rechecked too. Trusted internal StartDeployment callers may omit the JWT;
the HTTP route always supplies it.

User/service names must be nonblank strings of at most 255 characters without
NUL. A present `jti` must be a nonblank string of at most 64 characters without
NUL; explicit null is invalid. A missing `jti` follows the legacy policy. Legacy
origins may be empty, otherwise obeying the 255-character string/NUL boundary.
Deployment IDs are JSON integers in 1–2147483647; booleans, floats, numeric
strings, arrays and objects are invalid. Malformed signed identity claims return
401 before repository access. Numeric-date compatibility is unchanged.

Pending password work remains counted against its pair/address allowances even
beyond `LOGIN_FAILURE_WINDOW_SECONDS` or completed-key eviction. Ownership lasts
until verification settles, including cancellation waiting for the hash thread.
Completed failures expire according to the original attempt start time. Success
and discard remove their own reservation; success also clears completed failures
for its pair, preserving other pending owners. A pending-only limit returns
`Retry-After: 1` because completion time is unknown. Global admission bounds live
owners; key storage retains its 20,000-key cap, exempting pending keys until settlement.
Each admission prunes at most four queued histories, plus its own pair/address.
At key pressure it evicts at most two completed-only keys in eligibility order;
settlement also restores the cap without evicting pending owners. Idle expired
keys retire incrementally as logins arrive. Each key has at most one queue entry,
so churn creates neither a global scan/sort nor stale eviction metadata.

Authenticated deployment and step routes (including detail, history, and errors)
carry `Cache-Control: private, no-store` and `Vary: Authorization`. Public static
assets keep their normal cache policy.

Deployment credentials for `POST /steps/` and `PUT /deployments/finish/` are checked
again after acquiring the deployment row lock. Expiry or a changed/mismatched
signed identity during the wait returns 401 with `WWW-Authenticate: Bearer`,
without committing a step, finish or event. Unexpired retries keep the existing
idempotent behavior. Trusted internal commands may omit the credential; HTTP
always forwards the issuing token. This recheck opens no nested transaction.
