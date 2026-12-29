Unreleased
==========

### Breaking
Upgrading an installation from `0378583` (installed before every change below except the
`GET /steps/` paging): run the checks in
[Upgrading from 0378583](docs/deployment.md#upgrading-from-0378583) before the deploy.

- `SECRET_KEY` must be at least 32 bytes (UTF-8). A shorter key stops startup with an error that
  does not include the value; rotate a short key before upgrading (all issued tokens become invalid).
- `GET /deployed-services/` and the `config` token type are removed. No component ever issued
  config tokens; a validly signed one is now refused everywhere (401) and the old path answers 404.
- `DELETE /services/{id}` and `POST /services/sync` require an administrator
  (`SERVICE_TOKEN_ADMIN_USERS`), like service-token issuance; other users get 403. The web
  interface disables its deploy, delete and sync buttons for other users (see Added).
- Neutral defaults: `SUDO_USER` defaults to `deploy` (was a personal user name) and `ADMIN_EMAIL`
  to `admin@example.invalid`. Installations relying on the old `SUDO_USER` default must set it;
  the ops-control deployment already sets it explicitly.
- `PASSWORD_HASH_ALGORITHM` accepts only `bcrypt` (its default). New `PASSWORD_HASH_ROUNDS`
  (default 12, 4–31) sets the bcrypt cost of new hashes.
- CORS is off by default: `ORIGINS` now defaults to an empty list instead of
  `http://localhost`, `http://localhost:5173` and the old staging origin. The web interface
  served by FastDeploy itself is same-origin and unaffected. Local development with the Vite
  server needs `ORIGINS='["http://localhost:5173"]'` in `.env`; a separately hosted frontend
  needs its origin configured before the upgrade. Entries must be exact
  `http(s)://host[:port]` origins; wildcards, paths and trailing slashes stop startup.
- User (interactive) access tokens without an `exp` claim, or with an expiry outside the
  representable range, are now refused on the REST API as on the websocket. Tokens from
  `POST /token` always carry one; clients holding an old unlimited user token must log in
  again. Service token checks are unchanged (their recorded expiry bounds them).
- `GET /steps/` now returns at most 25 steps per request (newest first) instead of the whole
  deployment. API consumers must page with descending `before_id` until a short or empty page.

### Added
- Deployment history can page past 200 runs with the current service filter and return to the newest runs. New deployments leave older windows in place.
- Deployment details list failed steps in timeline order. Selecting a link focuses the step and pauses live scrolling.
- A refused deployment start links to the running deployment or, for an orphan backlog, to the affected service’s history.
- The Services page can filter loaded services by name and shows the number of matches.
- Web interface: the deployment page of a running deployment has a "Follow the running step"
  checkbox (on by default). Unchecked, step progress no longer scrolls the page, so the output of
  an earlier step stays where you read it; checking it again scrolls to the current step (between two
  steps of a short deployment, when none is running, the page stays put) without moving the
  keyboard focus. Opening another deployment follows again. With reduced motion the
  page jumps instead of scrolling smoothly. One page-level watcher now does all step scrolling,
  so steps rendered together cause at most one jump.
- Service-token inventory filters (`--service`, `--active`, `--expiring-within`) and JSON output
  support rotation checks. Text rows identify expired tokens and show days remaining for active tokens.
- `GET /deployments/` returns `result` per row: `running`, `succeeded`, `failed` or
  `incomplete`, counted in the page query itself (one statement, no query per deployment;
  rule: `model.deployment_result`; a failed step wins also while running). The web interface shows it in a new "Result" column
  of the history list; list and deployment page share one badge helper, so they agree. When a
  WebSocket finish event closes a row the list knew as running, the row is reloaded; until then
  (or if that fails) it shows "Finished" unless its result is already known. The deployment page
  now says "Incomplete" instead of "Finished" for a finished deployment whose complete step
  list has no failure but is not all successful (for example no steps at all).
- `commands.py checkpasswordhashes` lists the ids of users whose stored password hash FastDeploy
  cannot use (no names or hashes), and `commands.py setpassword --user-id <id>` gives such a user
  a new password, asked for on the terminal without echo. The upgrade guide uses both.
- `GET /users/me` also returns `is_admin`: whether the user is in `SERVICE_TOKEN_ADMIN_USERS`.
  The web interface reads it after login; for non-administrators the services list disables
  the deploy, delete and sync buttons and says why. It is only a hint, the admin-only endpoints
  still check on their own; while it is unknown (older server, failed request) every button
  stays usable. A refused delete or sync (403) now says that it needs an administrator instead
  of "Could not confirm deletion" or the raw server message.
- `GET /livez` (and `HEAD`) is a liveness probe that answers `200` without login,
  database access or configuration values. `/docs` keeps working for the existing health
  checks; the switch order for consumers is in `docs/deployment.md`.
- Web interface: a "Log out" button in the header ends the session and closes the websocket.
  When the server ends the session (the websocket closes at token expiry and the reconnect is
  refused), the login page says "Your session has expired. Please log in again." instead of
  appearing without explanation.
- Web interface: two minutes before the session expires, a bar below the header shows the
  remaining time and a password field. "Stay signed in" logs in again and continues the session
  in place: the page, its data and the live updates stay, the websocket switches to the new token
  on its open connection (or reconnects with it if the server already closed at the old expiry).
  A wrong password and a throttled login (429) each get their own message and change nothing;
  without a renewal the session ends as before. No refresh token, nothing in web storage.
- Web interface: when navigation inside the interface reaches a page without a session, and
  for the page open when the session expired, the login page keeps that page as `redirect`
  parameter; logging in returns there. Only internal paths the router knows are followed;
  external, protocol-relative or backslash targets and unknown paths lead to the start page.
- Web interface: every page has its own address below `/static/` (for example
  `/static/deployments/5` or `/static/deployments?serviceId=7`), and reloading, bookmarking or
  sharing it opens the same page, also as the login `redirect` target. The router runs on the
  build base `/static/`, and the backend answers a missing path below `/static/` whose last
  segment has no file extension with `index.html`. Existing files are served as before, a missing
  file with an extension stays `404`, API routes are unchanged. `/` now redirects to `/static/`;
  old bookmarks of `/static/index.html` lead to the start page. A deployment page opened without
  its row in the store loads that one row through the history endpoint `GET /deployments/`
  (`limit=1`, starting at that id; the detail endpoint needs a service token); live events received meanwhile win, and a failed load
  says so instead of "not found".

### Changed
- A production build of the web interface without `VITE_API_BASE_PROD` and `VITE_WEBSOCKET_URL_PROD` talks
  to the server it was loaded from. The checked-in `frontend/.env.production` with the project's own staging
  server is removed: a build made by following the README sent login data there. Installations through
  ops-control set both variables and are unaffected; other checkouts have to build the interface again.
- Update dependencies.
- Python 3.15 readiness (production moves to CPython 3.15.3): the lock takes releases with
  CPython 3.15 wheels of asyncpg (0.32.0), greenlet (3.5.6), httptools (0.9.0), MarkupSafe (3.0.4),
  pydantic (2.14.4 with pydantic-core 2.50.5), PyYAML (6.0.4), uvloop (0.24.0) and
  watchfiles (1.3.0), and for local development backrefs, cffi and rpds-py.
- Playbook YAML merges keep the YAML merge rules with PyYAML 6.0.4: in `<<: [a, b]` the earlier
  source wins again. PyYAML 6.0.4 lets the later one override it; the service loader now flattens
  merges itself, as PyYAML 6.0.3 did (step names of such playbooks would otherwise change).
  ansible-core (dev group only, not installed in production) runs with PyYAML 6.0.4's order.

- The mypy pre-commit hook runs `just typecheck` with the locked project dependencies.
  The imperatively mapped ORM no longer requires the SQLAlchemy mypy plugin.
- Removed the obsolete `single_cast_hosting`, `remove_single_cast_hosting` and
  `dummy_context` jobs from `services_development/`.
- Web interface: debug `console.log` output (router guard, deployment getter, websocket
  status and connection, step scrolling) is removed; warnings stay.
- Password hashing calls `bcrypt` directly instead of the unmaintained passlib. Existing
  `$2a$`/`$2b$`/`$2y$` hashes keep verifying, also with padding bits set by other bcrypt
  implementations, which are ignored as passlib did; the old `$2$` variant no longer verifies.
  Passwords still count up to 72 bytes, and NUL characters or more than 4096 characters are
  still refused. A malformed stored hash is refused
  like a wrong password instead of reaching bcrypt.
- The failed-login limit counts IPv6 clients by their /64 prefix, so one host cannot spread
  attempts over the addresses of its prefix. IPv4 (also IPv4-mapped) clients stay single addresses.
- Notebook outputs are cleared, a JWT and hard-coded secrets in notebook code cells are replaced by
  placeholders, and a test refuses notebooks with outputs or JWT-like strings. Git history is
  unchanged.
- The rule for choosing the last successful deployment as the plan for the next one is a
  domain predicate (`Deployment.succeeded_with`, `Deployment.plan_rank`) used by the in-memory
  repository; one shared case table holds it, the in-memory repository, SQLite and PostgreSQL
  to the same choice. The SQL query is unchanged and no cached success column is added
  (rationale in `docs/database.md`, issue #30).
- Point the operator guides to the ops-control recipe for installing FastDeploy and
  document how its pyinfra service initializes users and configures legacy token expiry.
  Clarify how registered jobs can continue to run Ansible playbooks.
- Remove the unused Ansible self-deployment: everything under `ansible/` except
  the runner callback `ansible/callback_plugins/json_cb.py`, the
  `deploy-staging`/`deploy-production`/`deploy-macmini` recipes, the
  `commands.py deploy-staging`/`deploy-production` commands,
  `deploy-systemd-hardening.md`, the self-deploy example service
  `services_development/fastdeploy/` and the playbook test
  `tests/unit/macmini_playbook_test.py`; `docs/systemd-hardening.md` points at
  ops-deploy for the live unit. FastDeploy is deployed by ops-control
  (`just deploy-one fastdeploy`); `docs/deployment.md` says so.
- Redesign the web interface with its own plain CSS (no UI framework, no new dependency): a
  left-aligned layout that follows the system light or dark setting and folds its tables into
  stacked rows on phones, a primary deploy button per service with delete set apart as a quiet
  red action, a progress bar for running deployments in the services list, readable start times
  and durations in the deployment history, and a deployment page with a state badge, one progress
  segment per step and a step timeline that shows failure output in place.

### Fixed
- A deploy script that exits with 0 after starting a step (`running`) without reporting its result no longer
  counts as a success: the deployment fails, and its failed step names the steps left open. They were removed
  silently before. A runner that ends with the finish record `{"event": "finish", "status": "success"}` is
  unaffected: it vouches for the whole run itself, so the registered backup runners keep their results.
- Web interface: a deployment that ends while the page connects right after login no longer stays on "Running".
  Services, history and loaded steps are fetched once more after the first websocket authentication, as they
  already were after a reconnect. An open deployment page also loads its own deployment again then, unless it
  is known to have finished: older deployments outside the loaded history stayed on "Running".
- The Quick Start works when it is copied literally: it writes the complete `.env`, needs no shell comments,
  creates the user and ends with a first deployment of an example service.
- The example services in `services_development/` run with `/bin/sh`. They needed fish in `/usr/local/bin` and
  failed everywhere else.
- `just install` can be run again: an existing `.venv` is kept. `just status` no longer prints `-n` on macOS.
- `just pre-commit` passes on a clean checkout: its ruff hooks check the same directories as `just lint`.
- Web interface: the Services page shows running and last deployments right after login. It only knew what live
  events or a visit to the Deployments page had delivered, so a service in the middle of a deployment looked idle.
  Progress counts against the whole step list; until that is loaded the row shows no number instead of a wrong one.
- Web interface: fields without their own size rules look right again. The "Follow the running step" checkbox was
  stretched like a text field and squeezed its label onto three lines, and the bar shown before the session ends
  displayed the user name field meant only for password managers, which left little room for the password on a phone.
- Web interface: buttons and links reached backwards with the keyboard no longer hide below the sticky header.
- Web interface: the service token page disables its button for non-administrators and says why, as the Services
  page already announced. The form could be filled in and was then refused.
- Web interface: a deployment that cannot start because the server is unreachable no longer blames only permissions
  and inputs; the message names the connection first.
- A step a deploy script reports as `running` no longer counts as finished: `finished` stays null until its
  result arrives. The deployment page showed such a step with "0.0 s" instead of "running" and, like the
  progress on the Services page, counted one finished step too many. A result may now carry the same
  `started` as the progress report of its step (was refused with 409).
- Web interface: live updates come back after a longer connection loss (a laptop waking up, a network change,
  a host reboot). The browser retried only three times, one second apart, and then needed a page refresh, which
  also meant a new login. It now retries for about six minutes with growing waits.
- A successful run is no longer recorded as failed because of one lost database connection or an odd
  character: `POST /steps/` answers unexpected failures with 500 instead of 400, so the deploy task
  repeats the report (400 remains for reports the deployment refuses), and the task replaces NUL
  characters and lone surrogates in step messages. The API rejects NUL characters with 422.
- A deployment whose deploy task was killed blocks its service for the runtime limit plus the
  finalization allowance (about 76 minutes by default) instead of the token lifetime (8 hours).
- A deploy script that exceeds `DEPLOYMENT_MAX_RUNTIME_SECONDS` and cannot be stopped (it runs as
  another user) keeps a reader for its output until it ends, so it no longer dies from a broken pipe
  in the middle of a restore or rollback. The failure message says that it may still be running.
- A restart of FastDeploy during a deployment no longer leaves a config file with the deployment token
  in `/var/tmp`: the deploy task removes the file it was started with as soon as it has read it. Only
  the API process did that before, at the end of the task. The deploy script's own config file is
  handled as before.
- The documentation says that the systemd unit needs `KillMode=process`; without it a restart of
  FastDeploy ends running deploy scripts.
- Service detail pages now identify cached details after a failed refresh and offer **Retry services**, including when opened without cached details.
- Local development startup now explains when `pg_isready` cannot run and stops if the PostgreSQL listener check fails.
- Deployment history flags invalid or repeated service filters and offers **Show all services**.
  Stale rows and paging controls stay hidden until a valid history is selected.
- Web interface: the Services page always offers the **sync** button (administrators). It was
  shown only while the services directory held names not registered yet, so an edited or
  removed definition of a registered service could not be synced from the page. New names are
  still listed separately. An ordinary click never forces the sync: removals the server refuses
  show the deletion proposal with its own **force sync** confirmation, as before. While a sync
  runs the button reads "Syncing…" and stays disabled.
- `createuser` confirms interactive passwords and rejects unusable hashes for new accounts.
  Application and CLI database engines hide statement parameters in diagnostics.
- Token commands report database failures with status 2.
- Developer files: the outdated `commandlines.txt` (old `app.main:app` layout, pip-compile) and
  `.flake8` (the repository uses ruff) are removed; `.vscode/launch.json` starts
  `deploy.entrypoints.fastapi_app:app` with `PYTHONPATH=src` and the Vite port 5173, after a
  task in `.vscode/tasks.json` creates `frontend/dist`, which the app mounts at import.
- `CLAUDE.md` describes the current test and development commands (just, honcho), Vitest instead
  of Jest and service registration through ops-control instead of Ansible playbooks.
- `docs/security-review/` uses repository-relative paths and has an overview page in the
  documentation navigation that names a status only where a commit records it.
- Resolve three frontend development dependency audit findings by updating glob to
  14.0.9, minimatch to 11.0.12 and ws to 8.23.1.
- Serialize manual service deletion with inventory sync to keep concurrent deletion from rolling back sync updates.
- Check deployment activity after locking each service considered for removal during sync.
- Apply service sync updates and list them in the receipt in stable service name order.
- Plan all service sync updates before mutating existing services, so a later copy failure leaves them untouched.
- Preserve the accepted configuration in synced services and their update events when source data changes in memory.
- Reject duplicate source service names before applying any service sync changes, including forced syncs.
- Preserve startup, request and lifespan failures when logging a database cleanup error also fails.
- Preserve the first database resource cleanup error or cancellation and retain later failures as category notes.
- Report the service sync receipt and inventory refresh outcome separately so a failed read can be retried on its own.
- Reject a step inventory before publication if a live event claimed a staged step ID for another deployment.
- Use the configured service token lifetime cap in the dashboard and validate whole days before issuance.
- Check development web ports for TCP listeners and reuse preexisting PostgreSQL when launching Honcho.
- Copy only the schema into the local test database in one transaction and propagate database setup errors.
- Verify the final step inventory when an open deployment finishes and retry history at the failed page.
- Index retained deployments once for the service list and show the last run by completion time.
- Preserve HTTP refusal status when the frontend discards an oversized body, so service deletion still shows the appropriate feedback.
- Show generic refusal feedback for a deployment start HTTP 409 whose reason is unavailable, instead of claiming a deployment is running.
- Report services removed by a concurrent request as skipped during sync and avoid duplicate deletion events and token revocation.
- Treat HTTP 404 as a successful service deletion when a WebSocket event already confirmed the removal.
- Ask for a new service selection before starting a deployment if the loaded service changes during token issuance.
- Apply one 30-second deadline to a detail step refresh across joins and retries while letting independent WebSocket resyncs finish.
- Let an active deployment detail refresh fetch steps itself after a joined WebSocket resync fails.
- Let REST deployment history restore evicted rows and reconcile finished deployments when a stale live event is refused.
- Keep finished deployments finished when an in-flight history page returns them still running.
- Stop a deployment detail refresh from retrying or joining a resync after its session ends.
- Stop retired login setup from replacing clients or fetching service inventories for a later session.
- Reject invalid UTF-8 in dashboard JSON responses and keep the last good snapshot; HTTP error responses keep their status.
- Accept the terminal `{"event": "finish", ...}` record of Echoport backup runners without logging
  `step result not posted` on every backup run; other nameless JSON objects are still logged.
- Bound deployment admission to 50 orphan rechecks and direct larger backlogs to history repair before retrying.
- Complete deployment admission and orphan settlement when orphan warning logging fails.
- Return the generic HTTP 500 response and applicable private cache headers when error logging fails.
- Preserve the WebSocket close code and reason for refused frames when logging fails.
- Send the WebSocket authentication failure and close with code 1008 even when refusal logging fails.
- Bind WebSocket authentication frames to the connection that sent them, even when a client id is reused.
- Offer a retry while keeping the last visible service list when reconnect interrupts a refresh.
- Offer a separate retry and retain the last available service names when a reconnect refresh is interrupted.
- Cancel pending step inventory requests when changing or leaving a deployment detail route,
  without dropping a WebSocket resync of the same deployment.
- Keep loaded deployment steps and live updates visible while refreshing and when a refresh fails.
- Preserve runner report acknowledgements and HTTP retry decisions when both response closure and stderr logging fail.
- Preserve reverse-proxy prefixes and normalize trailing slashes in API bases for runner callbacks and service sync.
  Invalid settings are rejected without echoing the rejected value.
- Treat a service deletion confirmed by WebSocket as successful if its HTTP response is lost.
- Prevent overlapping service sync submissions from the browser and preserve the confirmed receipt.
- Keep the original runner failure when deployment finalization is cancelled after an acknowledged failed step.
- Preserve the runner failure and report its exception type when its message cannot be formatted.
- Reuse historical deployment steps in ID order so the first planned step starts as running.
- Exclude deployments with a missing legacy step state when choosing a successful historical plan.
- Keep the requested deployment history depth through interrupted WebSocket reconnects.
- Show the service sync receipt and refresh the service list over REST even when the WebSocket is offline.
- Bind browser force-sync confirmation to the proposed services and ask again if the deletion candidates change.
- Keep the original deployment error and leave the deployment open when failure reporting is cancelled.
- Preserve runner report HTTP rejections and complete acknowledgements when response closure fails.
- Reject WebSocket tokens that expire during verification before registering the connection as authenticated.
- Keep server WebSocket close warnings visible through reconnect attempts until a replacement authenticates.
- Return 404 for service-token revocation IDs that exceed 64 characters or contain NUL.
- Return 404 for service deletion IDs outside PostgreSQL's positive integer range.
- Show a dashboard recovery alert when WebSocket reconnect attempts are exhausted.
- Close refused or unavailable WebSockets even when diagnostic logging fails.
- Recheck deployment activity under lock so expired deployments with newly visible steps allow a new start.
- Commit deployment launch failures and return the deployment ID even when diagnostic logging fails.
- Recheck orphaned deployment age against the current time after acquiring both cleanup locks.
- Preserve orphaned deployment settlement and history reads when writing a cleanup warning fails.
- Redact exception messages and tracebacks from unexpected step-report failure logs.
- Return 404 for deployment detail IDs outside PostgreSQL's positive integer range.
- Continue delivering browser WebSocket events when a store throws and show a refresh alert for potentially stale state.
- Retire browser WebSockets that fail to open within 15 seconds and retry within the normal connection budget.
- Recover from browser WebSocket credential send errors with a fixed diagnostic and bounded retries.
- Retry stalled browser WebSocket authentication after a 15-second deadline and cancel the deadline when the socket or session ends.
- Require a JSON integer for `POST /service-token` lifetimes, keeping the one-day default when omitted.
- Count failed logins for a full throttle window after the failure is recorded.
- Issue an already expired access token when its requested lifetime is zero or negative.
- Use the verified numeric expiry for WebSocket access tokens, including legacy integer strings.
- Honor development frontend endpoint overrides in custom nonproduction Vite modes.
- Reject invalid production API and WebSocket URLs before creating the frontend app.
- Stop auto-scrolling to running steps when a REST history refresh reports deployment completion.
- Let an in-flight step inventory repair a row after the browser refuses a stale WebSocket update.
- Read unfinished deployment activity in bounded batches for deployment starts and service deletion.
- Stop service deletion and sync scans at the first active deployment.
- Reject year zero in browser REST and WebSocket timestamps.
- Interpret legacy deployment and step timestamps without offsets as UTC in REST and WebSocket updates.
- Read each step page and its deployment in one database snapshot so a concurrent deletion cannot produce a false empty page.
- Reject deployment and step page identifiers outside PostgreSQL's positive integer range with HTTP 422.
- Keep foreign deployment details indistinguishable from missing deployments when diagnostics fail.
- Preserve step-report 409 and 400 responses when diagnostic logging fails.
- Show an offline error when the browser refuses to construct a WebSocket, including during reconnect.
- Apply browser WebSocket domain updates only after the current connection authenticates.
- Preserve the original request error or cancellation when logging a database close failure also fails.
- Read and decode each service config once during sync preflight while retaining source generation checks.
- Preserve the initiating operation error when logging a transaction cleanup failure also fails.
- Continue deployment command dispatch, event handling and WebSocket publication when logging fails.
- Evict cached steps when a history page removes their deployment, while preserving the open detail.
- Retire the frontend login session when its WebSocket URL changes.
- Reject conflicting wire types when constructing domain events.
- Reject deployment, step and service REST snapshots with mismatched row types.
- Continue exit cleanup of deployment configs after a retained descriptor fails to close.
- Close the duplicate deployment config descriptor when write-stream setup fails.
- Preserve message-bus handler outcomes when error logging fails.
- Retire SQLAlchemy unit-of-work resources once per connection lifecycle, even when cleanup fails.
- Sign service tokens before saving their records or purging stale records, and return them after commit.
- Start service token validity and measure the retention cutoff after locked service revalidation.
- Read and parse shared playbooks once per service sync inventory, with independent planned steps per service.
- Close the service configuration descriptor when stream setup fails.
- Batch deployment history membership updates when reconciling a page.
- Scope deployment service tokens to the start request so reused clients keep their original credentials.
- Clear pending and displayed service tokens when the selected service is removed or replaced.
- Keep service deletion pending across list remounts to prevent duplicate requests.
- Bound frontend REST buffering by response bytes even when the stream arrives in tiny fragments.
- Retire the session and close its websocket on auth-store reset, and ignore pending login results.
- Match SQLAlchemy missing-step lookups in memory and keep step cursor IDs stable across deletions and re-adds.
- Keep in-memory service IDs unique across deletions and replace services by stored ID.
- Exclude checkout-local vault password files from the Mac mini source sync.
- Restart the Mac mini FastDeploy service after successful source or environment changes.
- Keep the deployment history window and load-more capacity scoped to the selected service.
- Honor a WebSocket deletion received before the deployment start response arrives.
- Ignore step deletions that conflict with the cached deployment owner of the step.
- Keep a published step inventory complete while its replacement is pending or fails.
- Order the deployed-service inventory by descending deployed-service ID.
- Clear the message bus queue when dispatch ends, releasing queued follow-ups
  after failure or cancellation.
- Release process-wide login capacity even when cleanup of a pending reservation
  fails, preserving the original dependency error in the exception chain.
- Select the highest deployment ID when successful deployment start times tie,
  including legacy records without a start time.
- Read only the service ID before orphan cleanup takes its locks. Load steps once
  the deployment is locked and ready for an eligibility recheck.
- Index step cursor pages by deployment and ID, and deployment cursor pages by
  service and ID. Existing databases can install both indexes with
  `uv run python commands.py upgrade-history-indexes`.
- Offer force sync only for a valid deletion-count refusal.
- Discard superseded service deletion errors and clear them on confirmed removal.
- Cancel HTTP response bodies that arrive after their session or API destination retires.
- Keep one API destination watcher per auth store across reset and recreation.
- Limit reconnect step inventory refreshes to four at a time and retire queued
  work on logout or socket replacement.
- Track step events only in pending snapshots of their own deployment.
- Require explicit API and WebSocket endpoints before starting the production frontend.
- Reject step pages above 25 rows before validating or projecting individual rows.
- Skip events without registered subscribers so later events still dispatch and
  the caller receives the original command result.
- Remove each deployment start request's temporary receipt listener after command
  dispatch, including on rejection and cancellation.
- Drain large message-bus queues in linear time while preserving FIFO delivery
  and the initial command's result.
- Reuse the authorized deployment detail and steps for orphan detection. Recheck
  under locks before reconciliation and refresh the response after a successful update.
- Refuse impossible browser wire calendar dates and time components before date
  conversion, including February 30, April 31 and 24:00. Retain leap days, fractions,
  supported offsets and legacy naive timestamps. Requires a frontend rebuild.
- Bound authoritative service sync to 1,000 services, 4,096 root entries, 16 MiB
  of actual source reads and 500,000 structural work units across discovery and
  preparation. Refuse the whole sync on exhaustion, including force mode.
- Collect unbuffered source reads until EOF or the read bound and refuse a sync
  whose read length differs from the file size, so short reads cannot truncate
  a config or playbook.
- Refuse `GET /services/names/` with 422 instead of a 500 when the services
  directory is unavailable or exceeds the source admission limits.
- Move source discovery/preparation off the event loop using the framework's
  bounded thread pool; retain worker capacity and sync ownership until cancelled
  work retires, discarding its result before any writes.
- Reject runtime-owned fields in configured steps before sync admission; construct
  planned steps from names only, including legacy stored definitions.
- Clear old result messages and deployment associations when replanning successful
  steps, preserving historical rows and attaching only at preparation.
- Prune login histories incrementally and evict completed-only keys through an
  ordered queue, bounding saturated churn work without dropping pending owners.
- Admit login throttle and capacity before database acquisition; hold the slot
  through password work and UoW cleanup, releasing it on dependency failure too.
- Give each user, service, deployment and config credential refusal its own
  exception and headers, avoiding retained tracebacks from earlier requests.
- Bind browser user tokens and pending responses to the login API base and session.
  A destination change clears credentials/stores and disposes the socket; log in
  again at the new destination. Requires a frontend rebuild.
- Admit runner step names and states before HTTP/report diagnostics using the shared
  255-character API/storage name bound, UTF-8 encodability (lone surrogate escapes are
  refused) and existing reported states. Invalid identities
  log only a fixed category and prevent successful completion while output drains.
  Requires a runner package update.
- Require strict UTF-8 for runner JSON records before reporting identities. Damaged records
  fail the run while later output drains; ordinary binary console noise remains tolerated.
  Diagnostics contain only a fixed category. Requires a runner package update.
- Admit mutation bodies before framework parsing/authentication: 1 MiB actual
  bytes and a single 10-second receive deadline, including chunked JSON/forms.
  Oversize/slow requests return 413/408 before route work.
- Revalidate issuing deployment tokens after the mutation row-lock wait for
  step/finish commands; expired or mismatched authority returns 401 without changes.
- Bound browser history windows to 200 rows and retain at most 100 extra inactive
  histories; evict related step indexes and lifecycle markers together. Pin active
  and displayed deployments and fence late events after eviction; live deployments keep
  admitting new steps. Prune with incremental counts, once per inventory publish.
  Requires frontend rebuild.
- Count progress directly from the unsorted step index without copying/sorting detail rows.
- Bound complete browser step traversals to 1,000 rows, 8 MiB of received response
  bytes and 30 seconds;
  retain last-good rows with retry feedback on refusal. Requires frontend rebuild.
- Apply private no-store and Authorization variation to all deployment/step
  responses, including authentication and internal errors.
- Validate service-token success responses before display or launch: require a bearer
  token string of at most 16 KiB using printable ASCII without spaces. Malformed
  responses fail with fixed feedback; no response body or credential enters errors.
  Rebuild the frontend to apply these service action fixes.
- Let only the latest service sync in the current login session report success,
  refusal or failure, so a delayed ordinary sync cannot overwrite a forced retry.
- Always attempt SQLAlchemy UoW rollback after expunge failure, preserving initiating errors and cleanup ownership.
- Page step inventories with at most 25 SQL rows per request; stage complete client traversals while preserving live events.
  API consumers must iterate descending `before_id` pages; a short/empty page completes the inventory.
- Bound running-step scroll metadata to five recent candidates and retire it on deployment completion/deletion.
- Reject terminal step regressions and retain deleted-step tombstones with their bounded histories; reruns use fresh ids.
- Validate complete deployment history pages before mutation, including service ownership,
  unique descending ids/cursors, row fields and dates; retain last-good state with retry.
- Bind admitted deployment start results to the requested service before installation or
  navigation; invalid successes require a history refresh before retrying. A start for a
  service whose identity is not loaded is refused before any token or launch request.
- Cap frontend success/error response bodies at 1 MiB before JSON decoding and cancel
  overflow, preserving request deadlines, cancellation and authentication.
- Preserve terminal deployment state when a delayed start websocket event arrives.
  These frontend fixes require rebuilding the frontend.
- Reject nonfinite service JSON numbers and meter YAML merge expansion before materialization
  (each mapping once, so shared merge anchors are not double-counted).
- Detect same-inode rewrites during config/playbook reads; revalidate selected service-tree
  generations before sync mutations, refusing changed sources for a stable retry. A missing
  config.json or playbook keeps the "unavailable or invalid" error instead of asking to retry.
- Revalidate service JWTs under launch admission locks, including revocation,
  record/JWT expiry, issuer existence and legacy cutoff, before creating a run.
- Refuse malformed JWT identity claims before repository access with 401.
- Admit timezone-aware step start times with a five-minute future-skew bound;
  normalize starts to UTC while preserving server finish times and retry identity.
- Share the API database engine for one lifespan, with isolated request sessions
  and explicit CLI schema setup instead of per-request table creation. The shared
  engine uses no connection pool (NullPool): each request or websocket still opens
  its own connection, so long-lived websockets cannot exhaust a shared pool.
- Remove raw exception messages and tracebacks from message-bus failure logs,
  preserving bounded categories, IDs and command/event outcomes.
- Keep pending login reservations through window expiry and key pruning until
  verification settles, including cancellation waiting for hash work.
- Upgrade soupsieve 2.9 to 4.1 for CVE-2026-126190 and related selector denial-of-service
  advisories, with beautifulsoup4 4.14.2 to 4.15.0. Require Python 3.11.5+ to support
  soupsieve's regular-expression implementation; refresh the frozen uv lock.
- Admit complete step REST snapshots before reconciling any indexes. Reject malformed,
  duplicate or wrong-deployment rows and project declared fields while preserving live
  event/session fences and last-good state. Requires a frontend rebuild.
- Validate service rows and available-name lists before publication; retain last-good
  state with bounded request-local feedback for invalid responses. Requires a frontend rebuild.
- Reject non-boolean `deleted` flags in step/service REST snapshots, matching websocket
  admission; both paths share one set of wire predicates. Requires a frontend rebuild.
- Keep websocket activity visible for a full second after the latest message with
  one owned timer; cancel activity expiry on store/session reset. Requires a frontend rebuild.
- Bound frontend HTTP calls, including response decoding, to 30 seconds. Compose
  caller cancellation, retire request timers/listeners and release loading/event
  fences on timeout without retrying ambiguous mutations. Requires a frontend rebuild.
- Refuse ambiguous, excessively nested or invalid numeric runner JSON records while
  continuing stdout draining. Only malformed lines opening a JSON object with a member
  name count as protocol records; other console output such as Ansible `[WARNING]:`
  lines stays ignored. Named JSON lines that are not valid step reports fail the run. Prevent exit-zero scripts with invalid protocol or
  unacknowledged step reports from finishing successfully; require an accepted
  failure report or leave the deployment unfinished. Requires a runner package update.
- Settle remaining owned descendants after successful script exit as well as failure.
  Keep one bounded process cleanup task alive through repeated cancellation, retire
  credentials afterwards and preserve the original cancellation. Unconfirmed cleanup
  prevents success; service-manager sessions remain outside runner ownership.
  Requires a runner package update.
- Refresh authoritative frontend snapshots after authenticated websocket reconnect;
  remove absent steps/history rows while preserving intervening live events and
  deployments started during the request; a history refresh that loses ownership
  shows the retry message instead of an empty list.
- Fence service-name requests by generation and session, retain confirmed names on
  failure and show a retry action. Requires a frontend rebuild.
- Serialize service sync source reads and database decisions through commit using a
  transaction advisory lock; refuse duplicate private runner JSON members at every depth.
  Requires an API/CLI and runner package update.
- Reject startup when the deployment token cannot cover the configured runtime
  plus bounded teardown/final reporting (2731 seconds). The default runtime
  requires at least 76 token minutes; defaults are unchanged. The runner process
  receives the token lifetime so it validates the same combination. Requires an API restart.
- Reject duplicate JSON/YAML mapping keys (and repeated `<<` merge keys) and malformed
  deploy_script/steps before service sync changes records or emits events. Preserve
  extension fields, bounded ordinary YAML aliases and standard merge overrides.
  Requires an API/CLI update.
- Track event-bearing objects independently of mutable entity hashes and transient ids.
- Revoke service tokens transactionally on service deletion/sync deletion; serialize
  issuance with deletion so name reuse does not restore recorded token authority.
- Bound service config/playbook reads, validate shapes and refuse aliases or traversal
  outside approved roots before sync writes. Add explicit SERVICE_PLAYBOOK_ROOTS approval.
- Reject malformed JWT numeric dates as invalid credentials, including overflow.
- Give browser login submissions latest-attempt ownership and private request options.
- Validate service-token origins against storage limits before issuance or cleanup.
- Recheck current credentials after password verification before issuing a login token.
- Fence browser WebSocket callbacks and reconnect waits to the current socket.
  Validate domain/control envelopes and allowlist converted fields before dispatch; invalid frames close the
  connection with a payload-free diagnostic and require a refresh. Requires a frontend build.
- Serialize per-connection WebSocket sends, including the lock wait in the send
  deadline; discard stale queued frames on disconnect. Drain manager-owned sockets,
  expiry timers and close tasks during FastAPI lifespan shutdown. Requires a backend restart.
- Stop/reap the owned detached process group and remove its config when the
  launcher supervisor cannot start, with a 300 ms total cleanup budget. Preserve
  the startup error as the failure cause.
- Bound private config reads/writes to 1 MiB and validate UTF-8/JSON and required field
  shapes. Configured invalid files fail closed before task startup with value-free
  diagnostics. Unset config paths retain environment fallback. Requires a task-runner update.
- Limit history reconciliation to 50 oldest eligible deployments per request,
  selecting ids with a single bulk activity query before locked rechecks.
- Refuse overlapping/reentrant calls on one message bus before replacing its
  active queue; release ownership after success, failure or cancellation.
- Preserve handler/commit failures and cancellation when UOW rollback also fails;
  record a bounded cleanup category and retain request resource teardown.
- Load the deployment launch definition under the service lock and retain it
  through planning and admission, avoiding stale scripts after concurrent sync.
- Censor task names and result payloads in the retained Ansible JSON callback when
  task `no_log` or result `_ansible_no_log` is set. Add skipped/unreachable
  observations using supported states, explicit outcomes and ignored-failure
  metadata. Requires installing the updated callback with retained runners.
- Reconcile service refreshes authoritatively, retaining intervening websocket
  mutations and confirmed deletions; ignore superseded fetch results/errors.
- Preserve newer step updates/deletions during hydration and deduplicate running
  scroll history. Retain route/session guards and retry cleanup.
- Retire launch navigation when the originating view/route changes; retain a
  confirmed deployment without redirecting from a newer page or retrying it.
  These UI fixes require a frontend build; no deploy is performed here.
- Confirm named service/history deletion, await its result, retain rows on failure
  and show retryable row errors; prevent duplicate pending deletion/launch actions.
- Show contextual launch failures and navigate only on current-session success.
- Roundtrip service history filters through deployment URL queries, resetting
  paging on navigation and rejecting obsolete responses. Requires a frontend build.
- Use a labeled native login form with credential autocomplete, announced errors
  and duplicate-submit protection; add a Chromium keyboard regression to CI.
- Keep service/deployment details reactive to route and store changes, with explicit
  loading, missing and retry states. Fence token results and step fetches so late
  responses cannot replace the current identity/result. Requires a frontend build.
- Preserve generic 500 responses for unexpected service-delete and deployment
  start/finish failures; only established missing/conflict/validation cases are 4xx.
- Close partially initialized bootstrap resources on startup failures, preserving
  the primary exception if cleanup also fails. Requires an API/tool update.
- Authentication backend failures now return a safe 500 with category-only diagnostics,
  preserving the failed-password allowance. Invalid credentials still return 401.
- Bound process-wide login work with `LOGIN_MAX_CONCURRENT` (default 4, 1–64).
  Saturation returns 429/Retry-After without queuing work; cancellation retains the
  slot until a running password check exits. Requires an API restart.
- Validate task retry counts (1–8) and finite initial backoff (0–10 seconds) before
  deployment-script startup, on assignment and at the request helper boundary.
  Defaults and exponential retry delays are unchanged; invalid inputs no longer
  silently skip API calls. Requires a task-runner update.
- Forget and close websocket connections after ordinary broadcast send errors,
  cancelling expiry timers while preserving healthy peers and replacements.
  Requires updating/restarting the backend.
- Bound deployment output/reporting and process exit with `DEPLOYMENT_MAX_RUNTIME_SECONDS`
  (default 1800, finite >0 and <=86400). Expiry uses owned-group termination,
  secure-config cleanup and failure reporting. Requires a task-runner update.
- Stream report/finish responses with 4096-byte wire and 10-second elapsed limits per
  attempt, closing responses and retrying budget failures as transport errors.
- `createuser` exits with status 1 when creation fails, allowing automation to
  detect the failure. An existing username exits with status 0 without changing
  its password, preserving repeated bootstrap in the bundled Ansible tasks.
  Other automation that relied on creation errors returning success must handle
  the nonzero status. Successful creation still exits with status 0.
- Deployment list hydration preserves websocket updates and deletions received while a
  request is in flight; ordinary refreshes and logout guards are retained.

### Documentation
- The quick start names the steps it was missing (activating the environment, required settings, first
  web interface build, starting PostgreSQL). Corrected: scripts get no `SSH_AUTH_SOCK`, report through JSON lines on stdout, the websocket
  token is the first message, a step report without a timezone is refused, and the hardening checklist no
  longer asks for the two settings that stop every deployment.

### Tests
- The Python tests take about a third of the time and no longer depend on how busy the machine is:
  the test tables are created once per run and emptied for each test, timeouts inside the event loop
  expire on a virtual clock, lock tests ask PostgreSQL whether a command is waiting instead of
  sleeping, and test scripts are links to one launcher, because macOS checks every new executable.
  See [Running Tests](docs/cli.md#running-tests).
- Inject mid-sync save/delete faults in real transactions to protect atomic service
  additions, edits, history cascades and post-commit service events.
- Cover both database lock orders for finishing versus the final step report,
  and admission rollback on flush, planned-step insertion and deferred commit faults.
- Race identical and conflicting step reports on independent PostgreSQL connections;
  assert actual row-lock blocking, one persisted result and one processed event.
- Synthetic message-bus regressions for FIFO follow-ups, initial command results,
  event-handler recovery, command failure and cancellation during handler awaits.
  Protects existing dispatch behavior; no runtime change or deployment required.
- Add database-free CLI regression coverage for service-token inventory,
  revocation, purge retention/validation and resource cleanup, plus initial-user
  environment and interactive credentials without exposing passwords or hashes.

### Security
- Update the development-only `vite` 7.3.7 → 7.3.8 (GHSA-p4f5-76q4-ffq7, critical: reachable development
  server) and `semver` 7.7.3 → 7.8.6 (GHSA-rfgr-cjwv-66j6). The built web interface is unaffected.
- Frozen installs now omit the unused orjson package. API responses and WebSocket step messages keep their existing JSON formats.
- Update the development-only filelock 4.2.10 → 4.4.1 (GHSA-22wc-j8c9-7gxg and related) and
  nbconvert 7.17.1 → 7.17.2 (GHSA-pjvx-prjx-h659); uv constraints keep these floors.
- Update the development-only `mistune` dependency (via `nbconvert`) from 3.3.3 to 3.4.0 to
  resolve CVE-2026-97698 and CVE-2026-97699. No runtime change or deployment required.
- Admit websocket client frames before JSON decoding: only text frames of at most 8 KiB
  holding one JSON object without duplicate member names are decoded, and an `access_token`
  must be a nonempty string of at most 4,096 characters. Other frames close the connection
  with `1008` (`1009` when too large) before any credential work, before and after
  authentication. Previously an unauthenticated client could make the server build the full
  JSON object tree of any frame the transport accepts (Uvicorn's default `--ws-max-size` is
  16 MiB). The transport still receives a whole frame before this check; lower
  `--ws-max-size` to bound that, too.
- Cap websocket connections per process: at most `WEBSOCKET_MAX_CONNECTIONS` (default 256)
  connections, of which at most `WEBSOCKET_MAX_UNAUTHENTICATED_CONNECTIONS` (default 32)
  have not authenticated yet, and at most `WEBSOCKET_MAX_UNAUTHENTICATED_PER_ADDRESS`
  (default 4) of those from one client address. Further handshakes are rejected before they
  are accepted (HTTP 403 from the server); capacity returns when a connection authenticates
  or ends. Every client passes through an unauthenticated slot, so peers on many addresses
  can still fill the process-wide slots for as long as they keep reconnecting.
- Require Python 3.11 or later and refresh dnspython 2.9.2, filelock 4.2.10, Tornado 6.6.1,
  virtualenv 21.15.6 and setuptools 84.2.1 (with distlib 0.4.4 and packaging 26.3, which
  virtualenv needs). This clears CVE-2026-114605 (dnspython, runtime through FastAPI's email
  validation), 13 filelock, 3 Tornado and 11 virtualenv CVEs and GHSA-xmj3-9gf7-h52w
  (setuptools). The fixed dnspython, filelock and Tornado releases need Python 3.11+, and
  Python 3.10 is end of life; nothing deploys or tests FastDeploy on 3.10 (production uses
  3.14, CI 3.13). Dropping 3.10 also clears the 3.10-only ansible-core 2.17.14 advisory
  PYSEC-2026-3458. Requires a dependency sync on deploy.
- Add independent frozen Python 3.11/3.14 and full npm lock audits on push and a weekly
  schedule, with fatal export failures and synthetic gate regressions.
- Refresh Vitest/UI and happy-dom and scope patched glob/minimatch overrides to
  js-beautify, clearing all eight affected frontend development dependency nodes.
  Verify glob/EditorConfig compatibility with synthetic CLI fixtures; no deploy needed.
- Bound websocket authentication/expiry control sends to 5 seconds and close handshakes
  waits (including endpoint cleanup) to 1 second, preserving connection and timer cleanup.
  Let the server finish transport teardown under its own deadline after that wait.
- Mark token issuance and full service/configuration responses private/no-store and vary
  by Authorization while preserving CORS variation. Credential roles are unchanged.
  These API and websocket protections take effect after updating/restarting the backend.
- Restrict HTTP service-token revocation to `SERVICE_TOKEN_ADMIN_USERS`, before looking
  up the token id. Administrator revocation remains idempotent; CLI revocation is unchanged.
- Apply CLI service-token issuance validation to the HTTP API: unknown services/users and
  blank origins return 422 without recording a token, after the administrator check.
- Update the locked certifi CA bundle to 2026.10.19 for the eMudhra/emSign CA compromise
  ([GHSA-6q48-6c7w-9gw2](https://github.com/certifi/python-certifi/security/advisories/GHSA-6q48-6c7w-9gw2)).
  Lock-only change. Re-sync deployed environments and restart long-running processes so they load
  the new bundle.
- Restrict `POST /service-token` to existing users named in `SERVICE_TOKEN_ADMIN_USERS`
  (default `[]`, non-admins receive 403). Existing tokens and server-local administrative
  issuance remain supported. The UI can start runs only for configured administrators; it shows
  issuance refusals without sending a deployment request with a missing token.
- Validate Echoport restore bucket and archive key against `RESTORE_POLICIES`, keyed by the
  authenticated service name. Missing policy, wrong bucket, traversal, absolute paths and URL
  keys receive 422 before any run starts. A policy lists `prefixes`, so a runner shared by several
  targets, or a renamed target with older archives, can allow each prefix. All run types continue to select only the token's
  registered service. Unset, both settings fail closed (API issuance and UI-started runs get 403,
  restores get 422); existing tokens, backups and CLI issuance keep working. Configure the admin
  list and restore policies before restart; no migration or token rotation is needed. See [authentication docs](docs/auth.md#restore-input-policy).
- INFO logs in the service-layer and websocket publishers include only event class and identifiers,
  excluding context and configuration; the websocket publisher no longer prints events to stdout.
  Authorized websocket payloads are unchanged.
- Message-bus DEBUG and handler failure logs include only the message class and identifiers,
  retaining failure tracebacks without logging message or handler reprs. Deployed-service insertion
  emits no stdout output.
- A websocket connection that has not authenticated within `WEBSOCKET_AUTH_TIMEOUT_SECONDS` (default 10)
  after it was accepted is closed with code `1008` and the reason `authentication timeout`. The time
  covers waiting for the token and verifying it. Before, a client could keep any number of connections
  open without ever sending a token. Clients that send their token right after connecting (the web UI
  does) are not affected.
- Validate temporary configuration type and permissions on an open no-follow descriptor.
  Cleanup and exit cleanup refuse symlinks, hard links, untracked files and replaced
  paths, preserving the identity of configs created by this process. The launcher
  cleans its config after the detached task exits or fails to start. See the
  owner/group and trusted-directory contract in [deployment docs](docs/deployment.md).

### Breaking
- Lifecycle configuration now rejects nonfinite websocket timeouts and durations outside
  the [README ranges](README.md#configuration) at startup. Check existing environment values
  before upgrading; previously accepted zero, negative or oversized values may need adjustment.
  Defaults are unchanged.
- `GET /deployments/` returns the newest 50 rows by default (at most 200 with `limit`),
  ordered by descending id. Use exclusive `before_id` cursors to traverse history and
  optional `service_id` filtering. The JSON array shape is unchanged; consumers must
  request older pages explicitly. The UI provides Load more and resets paging on
  service navigation or logout. Orphan scans no longer load completed history.
- Step reports (`POST /steps/`) accept only the states `running`, `success` and `failure`; any other
  state (`pending`, an unknown or misspelled one) returns 422 without mutation, and domain processing
  rejects it as well. Before, `state` was any string of up to 20 characters. Deploy scripts that report
  `running` when a step starts and its result when it ends keep working unchanged; a line with another
  or an omitted state (the task defaults it to `pending`) receives a non-retried 422 and a dropped-step
  stderr diagnostic. This corrects the note of the first version of this change, which accepted only
  `success` and `failure` and asked for scripts to stop reporting `running`: that dropped the progress
  reports of every existing deploy script (each got a 422), while results were still recorded.
- A `running` report of a step that is already running no longer moves the next planned step to
  `running`; only a `success` result does. A `running` report never changes a step that has a result.
- `deploy_script` in a service's `config.json` is the path of one executable and no longer a shell
  command line. A value with spaces is now one path: `"deploy.sh --flag"` used to run `deploy.sh` with
  the argument `--flag` and now fails, because no file of that name exists. The same holds for shell
  syntax (`;`, `&&`, `$VAR`, quotes, globs), which is passed on literally. Values that are a plain
  relative or absolute path (all shipped and documented configs) behave as before. A script that needs
  fixed arguments has to be wrapped in a script of its own.

### Security
- Web UI: a logout ends the whole login session, not just the stored access token. Before, it cleared
  only the token: the services, deployments and steps stores kept their data and their HTTP clients with
  the old `Authorization` header, the websocket client was not kept anywhere and reconnected with the
  old token when its connection closed, and a response still in flight was written into the stores
  afterwards. Now the websocket client is disposed (handlers detached, connection closed, no reconnect,
  no message delivered, the old token is not sent on a connection that opens late), the stores and the
  websocket status are reset and get clients without `Authorization` header, the password is cleared
  (also from the login request options, and already after a successful login), and responses of
  requests started in an earlier session are dropped. A request for a deployment whose service token
  arrives after the logout is not sent, and a start response that arrives after the session ended no
  longer navigates the UI (possibly already the next user's) to that deployment. A client created while logged out no longer carries
  `Authorization: Bearer null`. The logout happens, as before, when the server rejects the websocket
  authentication; the next login starts with empty stores and a websocket of its own. Frontend assets
  only, no API change. See [docs/architecture.md](docs/architecture.md#login-session).
- `POST /steps/` rejects a `name` longer than 255 and a `message` longer than
  4096 characters with `422` (before: a database error answered as `400` on PostgreSQL, no limit
  elsewhere). `POST /deployments/` rejects a context whose JSON encoding is larger than
  `DEPLOYMENT_CONTEXT_MAX_BYTES` (default 65536) with `413` and starts nothing; before, a context of any
  size was stored and sent to every websocket client. The deploy task already cuts step messages to
  4096 characters. See [docs/endpoints.md](docs/endpoints.md).
- The deploy task starts the deploy script as an argument list (`sudo -u <SUDO_USER> <script> --config
  <file>`) instead of a shell command line, so shell syntax in a service's `deploy_script` or in
  `SUDO_USER` is no longer interpreted. sudo gets the same command as before; existing service configs
  and sudoers rules work unchanged.
- `POST /token` limits failed logins: after `LOGIN_FAILURE_LIMIT` (default 10) failed attempts for one
  user name from one client address, or `LOGIN_ADDRESS_FAILURE_LIMIT` (default 50) from one client address
  for any user names, inside `LOGIN_FAILURE_WINDOW_SECONDS` (default 900), it answers `429` with a
  `Retry-After` header and does not check the password. Before, passwords could be guessed without
  limit. The password hash check now runs in a worker thread instead of blocking the event loop (a
  stream of login attempts could stall step reports of running deployments), and it is also spent on
  unknown user names, so the response time no longer tells whether a user exists. Valid logins and
  issued tokens are unchanged; the web UI shows a message for `429`. See [docs/auth.md](docs/auth.md).
- Replace python-jose and its ecdsa dependency with PyJWT for all JWT issuance and verification.
  Preserve existing signed tokens, expiry handling, revocation and the legacy service-token grace
  window; restrict configuration to the supported HMAC algorithms.
- Upgrade dependencies with known advisories to fixed versions. Runtime: starlette 1.3.1 (with
  FastAPI 0.141.1), python-multipart 0.0.31, anyio 4.14.2, urllib3 2.8.0, orjson 3.11.6, idna 3.15,
  pygments 2.20.0 and python-dotenv 1.2.2; ujson is no longer installed. Development and docs:
  jupyterlab 4.6.4, notebook 7.6.3, jupyter-server 2.21.0, tornado 6.5.9, mistune 3.3.3, nbconvert
  7.17.1, bleach 6.4.0, pytest 9.0.3, mkdocs-material 9.7.7, pymdown-extensions 11.0.1, requests
  2.33.0, setuptools 83.0.0, soupsieve 2.9, filelock 3.32.7 and virtualenv 21.7.13. `pip-audit`
  reports no known advisories for the locked runtime and development sets afterwards. FastAPI stays
  below 0.142, which would add OpenTelemetry packages to the runtime install.

### Features
- `python commands.py issueservicetoken --service S --user U --days N [--origin O]` issues a recorded,
  revocable service token (with `jti`) from the command line, so playbooks and operators can replace
  legacy tokens without a web login. `--days` is capped by `SERVICE_TOKEN_MAX_EXPIRE_DAYS`; the user
  and the service must exist. Only the token is printed on stdout (its `jti` and expiry go to stderr);
  a refusal exits with status 1. See the legacy token cutover in [docs/auth.md](docs/auth.md).
- Single-flight deployments per service: `POST /deployments/` returns `409 Conflict` with the running
  deployment id while the service already has an active deployment, instead of spawning a second
  concurrent deploy. Check and insert are serialized by a database row lock on the service, orphaned
  deployments of the service do not block (they are finished as failed as part of a successful start), and deployments older than the deployment token
  lifetime no longer block. Addresses the per-service limit from security review #07.

### Bug Fixes
- Deploy scripts get the id of their deployment as `deployment_id` in the config file passed with
  `--config` (as a string, e.g. `"42"`), as the deployment docs promise. Before, it was always
  `"deploy_subprocess"`. The auth docs now state the deployment token lifetime of 480 minutes
  (`DEPLOYMENT_ACCESS_TOKEN_EXPIRE_MINUTES`) and that the token is passed in the config file, not in an
  environment variable.
- The steps planned for a new deployment come from the last successful deployment of the service again.
  A deployment counted as successful as long as it had at most one failed step, so a deployment that
  failed in one step (or was finished as orphaned) became the plan for the next one, including its
  failure step and without the steps that never ran. Now a deployment with any failed step is not
  successful in either repository, and the plan comes from the last deployment whose steps all succeeded,
  or from the service config.
- Deploy task: a JSON object without a `name` on the deploy script's output is no longer printed as a
  whole to stdout. It is logged to the task's stderr like every other skipped or dropped result, with
  its size and up to 10 shortened keys and never its values, which may hold secrets.
- Web UI: a deployment started with the deploy button shows up under its service at once. The response of
  `POST /deployments/` was stored as received (`service_id`, dates as strings) while the store is read
  by `serviceId`, so the new row was missing from the service's deployments and its progress display
  until a websocket message for it arrived. The response is now converted like fetched and websocket
  deployments. It also no longer replaces a row the websocket already delivered: a deployment that
  finished before the start response arrived stays finished instead of showing as running again.
- `DELETE /services/{service_id}` no longer deletes a service whose deployment is still running. Deleting it removed
  the deployment and its steps while the detached deploy task kept running untracked. The delete now takes the same
  service lock as a deployment start, applies the same "active deployment" rule as the services sync, and answers
  `409 Conflict` with the running deployment id; nothing changes. Services without a running deployment are deleted
  as before.
- The deploy task no longer abandons a running deploy script. Output that was not valid UTF-8, an output line over
  10 MiB or a cancelled task ended the task before it waited for the script, which kept running while the deployment
  was already reported as failed. Invalid bytes are now replaced with U+FFFD (a step result containing them is still
  reported, other such lines are skipped), an over-limit line is skipped as a whole, the script runs in its own
  process group, and when the task stops reading early it terminates that group (`SIGTERM`, then `SIGKILL` for
  members still alive after 10 seconds, including descendants that outlive the script) and reaps the script before
  removing the config file. A script running as another user through `sudo` may refuse the signal; see
  [docs/deployment.md](docs/deployment.md).
- One slow websocket client can no longer hold back deployment events for everybody else. A broadcast sent to the
  clients one after another without a time limit, so a client that stopped reading blocked all later clients and the
  request that published the event. Sends now run concurrently with a 5 second budget each; a client that exceeds it
  is closed with code `1013` and removed, and has to reconnect.
- A services sync (`POST /services/sync`, `commands.py syncservices`) no longer wipes the
  deployment history when the services directory is empty or mis-pointed: it is refused (409 /
  exit status 1, nothing changed) when no services are found while the database has some, or when
  more than half of the services would be deleted, unless `force` (`?force=true` / `--force`) is
  given. Services with a running deployment are never deleted and are reported as skipped. The
  response and CLI output list the updated, deleted and skipped services. Deploy note: the Ansible
  deploy runs `syncservices`, so a deploy with an empty or mostly removed services directory now
  fails at that task instead of deleting the services.
- The web frontend shows a refused services sync (409) instead of only logging it: the refusal
  message and the services that would be deleted are displayed, with a "force sync" button that
  retries with `force=true` after confirmation. Other sync failures are shown as well.
- The deploy task no longer leaves a deployment "active" (blocking new deploys of the service until the deployment
  token expires) after a network error while reporting: posting a step retries connection errors and `5xx` with
  exponential backoff and never aborts reading the deploy script output, a step that cannot be reported is logged to
  stderr instead of being dropped silently, output lines that are not a JSON object are skipped, finishing the
  deployment has its own retries, and a failure there no longer replaces the original deploy error. A failed deploy
  whose failure step cannot be reported is not finished as an apparent success. A non-string `error_message` (for example an Ansible `msg` list) is
  converted to text instead of being rejected with 422.
- Repeated step reports are idempotent. When the response to a processed `POST /steps/` was lost and the deploy
  task sent the report again, the already finished step was treated as unknown and stored a second time (or the
  retry consumed a later planned step of the same name). A report is now identified by its step name and started
  timestamp: the same result again changes nothing and is answered like the first report; a different state or
  message for it is rejected with `409 Conflict`. Steps sharing a name with different started timestamps stay
  separate steps.
- Starting a deployment stores the deployment and its planned steps in one transaction before the detached deploy
  task is launched. Previously the task was launched first, so a fast task could report its first step before the
  planned steps existed and that step was stored twice. If the deploy task cannot be started, the deployment is now
  finished as failed immediately (a `deployment launch failed` step records the error type, details are logged) and
  `POST /deployments/` answers `500` with the deployment id, instead of `400` with an unfinished deployment that
  blocked the service until the orphan cleanup.
- Orphaned deployments are no longer recorded as successful. A deploy whose script failed after every step was
  already reported as successful, while the API was unreachable for the failure step, used to be finished by the
  orphan cleanup and then looked successful. The orphan cleanup (on `GET /deployments/`,
  `GET /deployments/{deployment_id}` and a successful start of the same service) now finishes such deployments as
  failed: it adds a `deployment orphaned` step with state `failure` whose message records the reason. The step is
  returned by the API with the other steps, broadcast over the websocket and shown as a failed step in the web
  frontend; a late finish from the deploy task does not change it, and it is not copied into the step list of the
  next deployment. `DEPLOYMENT_ORPHAN_RECONCILE_DELAY_SECONDS` now counts from the latest activity (deployment start
  or last step start/finish) instead of only the start, so a long deployment whose task is still retrying to finish
  it is not finished early; until then it keeps blocking new deploys of the service and services sync keeps the
  service. The cleanup re-checks a deployment under the service lock and a row lock on the deployment before
  finishing it; finishing a deployment and processing a step take the same deployment row lock, so a deploy task
  finishing concurrently is never marked as orphaned.

### Security
- Frontend dependencies refreshed to clear all 20 `npm audit` advisories (2 critical, 15 high,
  3 moderate) without major upgrades: `npm audit fix` updates `vue` to 3.5.43, `vite` to 7.3.7 and
  their transitive packages (`rollup`, `postcss`, `nanoid`, `uuid`, `happy-dom` and others), and the
  `vitest`/`@vitest/ui` floors move to `^4.1.11`, since `npm audit fix` cannot move that pair on its
  own (`@vitest/ui` pins its exact `vitest` version). `npm audit` now reports 0 vulnerabilities.
- `GET /deployments/{deployment_id}` checks that the deployment belongs to the token's service before
  reconciling an orphaned deployment, so a service token can no longer finish another service's
  deployment by reading it. A deployment of another service now returns the same `404 Deployment not
  found` as an unknown id (was `403 Wrong service token`), so the endpoint no longer reveals which ids
  exist. `GET /steps/?deployment_id=` returns 404 instead of 500 for an unknown deployment.
- Websocket authentication hardening (`/deployments/ws/{client_id}`): any failed authentication
  (including a valid service, deployment or config token, or a token for a deleted user) now sends
  an authentication failure and closes the connection (code `1008`) instead of leaving it
  registered. Connection cleanup runs on every exit path, so rejected or server-closed sockets no
  longer accumulate in memory.
- A client id that is still connected can no longer be taken over: a second connection with the
  same id is refused, the id is bound to the authenticated user for the connection's lifetime
  (re-authenticating as another user closes the connection), and the "client left" broadcast no
  longer includes the client id. Only authenticated connections receive or trigger broadcasts.
- Service tokens can be revoked. Every issued service token carries a `jti` claim and is recorded
  in the new `service_token` table (service, origin, user, issue/expiry time, revocation time).
  Unknown or revoked token ids and tokens of deleted users are rejected with 401. Revoke via
  `DELETE /service-token/{jti}` or `python commands.py revokeservicetoken <jti>`; list with
  `python commands.py listservicetokens`. `POST /service-token` now also returns `jti` and
  `expires_at`. The maximum lifetime is lowered from 180 to 90 days (`SERVICE_TOKEN_MAX_EXPIRE_DAYS`)
  and the web frontend now suggests 7 instead of 30 days.
- Deploy note: legacy service tokens without `jti` (all tokens issued before this release, e.g. in
  CI secrets) are rejected unless `LEGACY_SERVICE_TOKENS_ACCEPTED_UNTIL` is set (ISO 8601) to give
  a time-limited transition window. The `service_token` table is created automatically on startup
  (`create_all`), no manual migration is needed.
- Each connection has at most one session expiry timer; re-authentication replaces it and
  disconnecting cancels it, so stale timers no longer close re-authenticated sessions or a newer
  connection reusing the id.
- Service token records no longer accumulate: records of tokens that expired or were revoked more
  than `SERVICE_TOKEN_RETENTION_DAYS` (default 30) days ago are deleted whenever a service token is
  issued, and on demand with `python commands.py purgeservicetokens [--older-than-days N]`.


### Development
- GitHub Actions CI (`.github/workflows/ci.yml`) runs `just lint`, `just typecheck` and the
  pytest suite against a `postgres:17` service container, plus the frontend Vitest suite and
  build, on every branch push and on pull requests. Actions are pinned by commit SHA, permissions
  are read-only and no secrets are used.
- The stale, manual-only `deploy.yml` workflow is removed. It posted to the staging deploy API
  with an unpinned third-party action and echoed the response through a shell line (a script
  injection pattern); deploys go through the Ansible playbooks.
- The test configuration only sets `DATABASE_URL` as a default, so it can be overridden from the
  environment (CI uses this to reach its service container).
- The Python test suite runs on a clean checkout without a frontend build: the test setup creates
  the git-ignored `frontend/dist` directory that the app mounts at import time.
- `just lint` / `just lint-fix` run the pinned ruff 0.14.0 via `uvx` (same version as the
  pre-commit hook) instead of expecting ruff in the virtualenv, and the code base is lint- and
  format-clean. FastAPI `Depends`/`Query` defaults are whitelisted for bugbear's B008. Domain
  models no longer share mutable default arguments (`context`, `steps`, `data`, `config`) between
  instances, and the service cascade test now actually asserts that deployments are deleted.

0.2.0 - 2025-09-01
==================

### Major Changes
- **Python Packaging**: Migrated to hybrid src layout with UV build backend
  - Backend code moved to `src/deploy/` following Python best practices
  - Frontend remains at root level to maintain JavaScript conventions
  - Package imports remain unchanged (`from deploy import ...`)
- **Frontend Testing**: Migrated from Jest to Vitest for better Vite integration
- **Python 3.13 Support**: Full compatibility with Python 3.13
- **Developer Experience**: Added comprehensive justfile for task automation
- **Code Quality**: Migrated from black/isort/flake8 to ruff for faster, unified linting

### Features
- Add justfile with comprehensive development commands
- Add support for Python 3.12 and 3.13
- Switch to UV for dependency management and lockfile handling
- Add deployment convenience commands to CLI
- Add CLAUDE.md for AI assistant instructions
- Frontend dependencies updated to latest versions (Vite 7.1, Vue 3.5, TypeScript 5.9)

### Refactoring
- Migrate to Pydantic v2 patterns (ConfigDict, model_dump, etc.)
- Migrate to hybrid src layout for better Python packaging
- Replace black/isort/flake8 with ruff
- Update all datetime.utcnow() to datetime.now(datetime.UTC)
- Modernize test fixtures for pytest-asyncio 1.1.0+

### Bug Fixes
- Fix httpx 0.28+ compatibility in e2e tests
- Fix pytest-asyncio 1.1.0 compatibility issues
- Fix UV build backend configuration for package name mismatch
- Fix pydantic URL validation from Starlette
- Update all Jest references to Vitest

### Documentation
- Comprehensive README update with current setup instructions
- Add project structure documentation
- Update MkDocs documentation for current project state
- Add CLI documentation for new commands
- Document trunk-based development workflow

### Dependencies Updates
- **Backend**: FastAPI 0.115+, SQLAlchemy 2.0+, Pydantic 2.0+, httpx 0.27+
- **Frontend**: Vite 7.1, Vue 3.5, TypeScript 5.9, Pinia 3.0
- **Testing**: pytest-asyncio 0.24+, Vitest (replacing Jest)
- **Build**: UV 0.8.14+ with uv_build backend

### Development Infrastructure
- Pre-commit hooks configuration with ruff and mypy
- Support for UV package management
- Improved Docker and deployment configurations
- Environment variable handling for tests

0.1.2 - 2022-03-21
===================

### Features
- use mixin to raise events after uow context manager exits
    - #9 issue by @ephes

### Refactoring
- increase coverage for adapters/filesystem.py
    - #22 issue by @ephes
- refactor command handlers
    - #18 issue by @ephes
- improve message bus dependency
    - #13 issue by @ephes
- use the same `get_user_by_name` function everywhere
    - #10 issue by @ephes
- use own message bus to sync services during deployment
    - #8 issue by @ephes
- fix repository method names
    - #6 issue by @ephes

### Fixes
- exception in `run_task` on long output
    - #24 issue by @ephes
- delete deployments and steps from frontend after service deleted event
    - #11 issue by @ephes

0.1.1 - 2022-02-29
==================

### Features
- add CHANGELOG.md
    - #3 - add CHANGELOG.md by @ephes

### Fixes
