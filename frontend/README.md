# Vue 3 + Typescript + Vite

This template should help get you started developing with Vue 3 and Typescript in Vite. The template uses Vue 3 `<script setup>` SFCs, check out the [script setup docs](https://v3.vuejs.org/api/sfc-script-setup.html#sfc-script-setup) to learn more.

## Recommended IDE Setup

- [VSCode](https://code.visualstudio.com/) + [Volar](https://marketplace.visualstudio.com/items?itemName=johnsoncodehk.volar)

## Type Support For `.vue` Imports in TS

Since TypeScript cannot handle type information for `.vue` imports, they are shimmed to be a generic Vue component type by default. In most cases this is fine if you don't really care about component prop types outside of templates. However, if you wish to get actual prop types in `.vue` imports (for example to get props validation when using manual `h(...)` calls), you can enable Volar's `.vue` type support plugin by running `Volar: Switch TS Plugin on/off` from VSCode command palette.

## Endpoint configuration

A production build talks to the server it was loaded from, which fits the interface
FastDeploy serves itself. For another server, or a FastDeploy behind a path prefix,
set both `VITE_API_BASE_PROD` and `VITE_WEBSOCKET_URL_PROD` at build time, using
Vite's environment files or build variables; this also applies to builds with a custom
Vite mode such as staging. If only one of them is set, startup stops before creating
the app and names the missing variable in the error. The API
base requires an absolute HTTP or HTTPS URL, and the WebSocket destination requires
an absolute WS or WSS URL. Both support base paths and exclude embedded credentials,
query strings and fragments. Startup names invalid settings in the error.
Vite’s production flag selects the endpoint pair independently of the mode label.
Development defaults to `http://localhost:8000` and
`ws://localhost:8000/deployments/ws`, with `VITE_API_BASE_DEV` and
`VITE_WEBSOCKET_URL_DEV` available as overrides in any nonproduction Vite mode.

## Addresses, reloads and bookmarks

FastDeploy serves the interface below `/static/`: the production build uses
`vite build --base=/static/` and the router's history runs on that base
(`import.meta.env.BASE_URL`; the development server keeps `/`). Every page has its
own address, for example `/static/deployments/5`, `/static/services/3` or
`/static/deployments?serviceId=7`, and reloading, bookmarking or sharing it opens
the same page. The backend answers a missing path below `/static/` whose last segment
has no file extension with `index.html` and the router shows the page; existing files
are served as before, and a missing file with an extension (such as an old asset)
stays `404`. API routes such as `/deployments` are outside `/static/` and unchanged.
`/` redirects to `/static/`, and old bookmarks of `/static/index.html` lead to the
start page. A deployment page opened without its row in the store (after a reload or
from a bookmark) loads that one row through the history endpoint `GET /deployments/`
(`limit=1` with `before_id` just above the id, no cursor for the largest storable id),
because the detail endpoint `GET /deployments/{id}` needs a service token. Live events
received meanwhile win over the loaded row; it is not added to the history list. A
deployment the server does not know shows "Deployment not found in loaded history.", a
failed request "Could not load this deployment's details."

## Deployment results

The history list has a "Result" column. Its badge and the badge of the deployment page
come from one helper (`src/deploymentResult.ts`) that applies the backend rule
(`model.deployment_result`): **Failed** as soon as a step failed (also while running),
**Running** while unfinished, **Succeeded** when finished with only successful steps,
**Incomplete** when finished otherwise, and **Finished** as the fallback for a finished
deployment whose result is not known (yet), never a guessed success. The list uses the
`result` of `GET /deployments/` and, for rows without a lasting result, failed steps
reported by live events; the deployment page also uses its own step inventory, which counts
only when loaded completely after the deployment had finished.

WebSocket events carry no result. When a finish event closes a row of the history list that
the store knew as running, that row is reloaded once through the history endpoint (the same
one-row request as for a bookmarked page). A lasting result (`failed`, or any result of a
finished deployment) is kept whatever copy of the row arrives later: a delayed start, a
repeated finish or an older REST response.

## Login and detail pages

The login session belongs to the configured API base and WebSocket URL. Changing
either effective destination clears the session, password, stores and socket.
Sign in again to use the new configuration. In-flight login/REST results and
cached authenticated clients from the old session are retired, including when
switching away and back before completion.
Initial client setup and service inventory requests belong to the admitted login
session. If logout or another login replaces it during setup, the retired task
stops before taking the next step.

Two minutes before the access token expires (its `exp` claim, against the browser
clock) a bar below the header shows the remaining time and a password field. "Stay
signed in" logs in again at `POST /token` and continues the session with the new
token: the page, the stores and the websocket connection stay, the websocket gets
the new token as an authentication frame on its open connection and every later
reconnect uses it. A wrong password or a throttled login (429) shows its own message
and leaves the session as it is. No refresh token and no web storage are involved.

The header's "Log out" button ends the session (token, password, stores) and
closes the websocket. When the server refuses the session's token on the websocket
(it closes the socket at token expiry; the reconnect is refused), the client logs
out, the login page shows "Your session has expired. Please log in again." and
the page the user was on becomes the login page's `redirect` parameter. The router
guard does the same when a matched page is reached without a session, also when it
was opened directly from a bookmark or link (an unknown path keeps no target). After login the client
follows `redirect` only to an internal path the router matches (no scheme or host,
no `//`, backslashes or control characters, not the login page itself); anything
else leads to the start page.

Login uses labeled username/password fields with credential autocomplete. Enter in
either field submits the form; one request runs at a time and failures are announced
without clearing the inputs. Service details follow the current route and show
the last known details with a warning if a service refresh fails. Choose
**Retry services** on that page to reload the inventory. This also works when
the page has no cached service. If the retry fails again, keyboard focus returns
to the button unless it moved to another control during the retry. A successful refresh shows the current details
or “Service not found.” if the service is absent. Changing services clears
token results and errors from the previous service. Fixed validation feedback stays on the current detail page, without leaking
alerts back to the service list.
Token success responses require `token_type: "bearer"` and a nonempty token string
of at most 16 KiB using printable ASCII without spaces before display or deployment.
Malformed responses return no token. Diagnostics never include response body or
exception text; administrator/service-missing errors use fixed status-based messages.
Deployment details refetch steps on navigation, show loading/error/retry states,
and never display a former deployment's steps. Metadata absent from loaded history
is identified explicitly. Older responses for the same deployment cannot overwrite
a newer fetch. Step hydration also preserves updates/deletions received by
websocket while that request is pending; repeated hydration keeps each running
step only once in scroll history.
Under “Failed steps”, Tab to a step name and press Enter to focus it in the timeline.
An unnamed step appears as “Step” followed by its ID. If it has output, press Tab again to read or scroll the output. Selecting a failure
pauses automatic scrolling for that deployment.
While a deployment runs, its page scrolls along with the steps. Uncheck "Follow the
running step" (below the progress bar; Tab to it and press Space) to read an earlier
step's output without being moved by later progress. Checking it again scrolls to the
current step (between two steps of a short deployment, when none is running, the page
stays put); the keyboard focus stays on the checkbox. Opening another deployment
follows again. With `prefers-reduced-motion: reduce` the page jumps without animation.

Run `npm test` and `npm run build`. The native browser regression uses only intercepted
synthetic API/WebSocket fixtures: run `npx playwright install chromium` then
`npm run test:browser`. CI installs Chromium and runs the same keyboard check on Linux.

## Service actions and history

Each delete action names its service and asks for confirmation that its deployment
history will also be deleted. While deletion is pending, the same action cannot
be repeated. A refusal or transport failure stays visible in the row, which is
removed only after a successful response or a confirmed deletion event. Refresh
before retrying an uncertain deletion. Refresh replaces the service snapshot,
removing absent rows while preserving add/update/delete events received during
the request. Only the latest refresh owns its result and loading/error state.

Deploy buttons run one launch request at a time per service and show contextual
feedback for token, active-deployment and transport failures. If a launch is refused
because a deployment is running, its row offers a link to that deployment when the
server supplies a valid ID. An orphan backlog links to the service’s deployment
history so you can reconcile it before retrying. The link opens on click and
clears when you start another launch, the service changes, or the session ends.
Check history before
retrying an uncertain start; the UI never retries launches automatically. Navigation
requires a confirmed result belonging to the current login session and the
view/route where the launch began. Leaving the view (including navigating away
and back or changing its query) retires that navigation intent. A late confirmed
deployment remains in the store without redirecting or retrying the launch.

The **Activity** column shows each running deployment with its finished and total steps, otherwise
the service's last deployment if the loaded history holds one. The page loads the newest 50
deployments whenever it opens and the step list of each running one once; live events keep
both current. If the deployments cannot be loaded, the page says so and offers **Retry history**.

On the Services page, type part of a name in **Filter by service name** to narrow the list.
Matching ignores case. Use **History**, **deploy** or **delete** on the matching row.
The match count indicates when a hidden service has a pending action or an error.
Use **Clear filter** to see its status in the full list.

For users the server reports as non-administrators, the token page disables its button and says why.

The **sync** button on the Services page reads the service definitions again: new
directories, edited definitions of registered services and removed ones. It is always
offered (disabled for non-administrators); names not registered yet are listed above it
separately. A click sends an ordinary sync and never forces one. If the server refuses
because the sync would delete services, the page shows the services it would delete and
offers **force sync**, which asks for confirmation first. While a sync runs the button
reads "Syncing…" and stays disabled, so a double click starts one request.

Service history links use `/static/deployments?serviceId=7`. Reloading, sharing and browser
back/forward retain the filter. Omit `serviceId` for all services, or supply one ID
from 1 through 2147483647 in decimal digits for a single service. An empty, malformed or repeated
parameter shows “Invalid service filter” and suspends history loading. Select **Show all
services** to clear the filter. Opening a valid history starts at the newest page; rows and
the paging cursor of the previous filter disappear at once, even if the new page fails to load.

## Dependency security

Use Node 24 and `npm ci`, then `npm audit --include=dev --package-lock-only` to audit the
complete lock (including development dependencies). The November refresh uses
Vitest/UI 4.1.12 and happy-dom 21.0.4. Their mock server and DOM execution
advisories affect developer/CI tooling, not the shipped Vue bundle.

The December audit found one moderate and two high findings in development dependencies.
The scoped overrides under `js-beautify` now require `glob` ^14.0.9 and
`minimatch` ^11.0.12 under `editorconfig`. The updated `glob` also uses that
locked `minimatch`. Remove the overrides when upstream accepts patched ranges.
`tests/toolchain.spec.ts` exercises glob expansion and EditorConfig matching through
the public CLI. The lock also updates `ws` to 8.23.1 within the range already
accepted by `happy-dom`. The updated lock passes the audit.

Before the November refresh the audit reported GHSA-qxg6-89mg-rqv8, GHSA-xp26-3454-mjgp,
GHSA-834v-8h66-3h79, GHSA-c8p4-j97h-3vg8, GHSA-5fpq-26gf-qwcr,
GHSA-3g3m-2fjr-6pw4 and GHSA-g3hv-75wg-m249 (eight affected package nodes).

## WebSocket recovery

Replacing a socket retires its callbacks and pending reconnect waits. Only the
current socket can authenticate or update stores. After every authentication of a new
socket, also the first one after login (events before it are not replayed),
services refresh immediately. An open deployment page reloads its own record unless its finish is
known, since the history window need not contain it. Deployment history restores the visible window. While a service
filter (valid or invalid) is shown, or when a filter interrupts the refresh, recovery of the shared
all-services history stays pending. It completes, to the depth that history had, when global history
opens or the history view is left. Leaving a filtered history also returns the shared window to all
services, so a later reconnect refreshes all services. Retained deployment step inventories
run at most four at a time per WebSocket client. Logout or a socket replacement
retires queued work from the old refresh. In-flight requests keep their slots
until they settle, and retired requests cannot publish results.

The browser retires the socket if it takes more than 15 seconds to open, if
sending credentials throws or if no valid authentication reply arrives within
15 seconds of sending them. It retries for about six minutes with growing waits
(`RECONNECT_DELAYS_MS` in `src/websocket.ts`) and keeps the HTTP login active. Logout cancels the active handshake deadline.

Incoming frames must match the
existing service, deployment, step, user, authentication or control shapes before
conversion/dispatch. Only declared domain fields enter converters; unrelated
extra fields are ignored. Malformed JSON or fields close the connection and show
“Invalid websocket message; refresh to resynchronize.” Refresh the page to fetch
current state and reconnect; malformed frames never trigger logout or automatic
retry. Diagnostics exclude frame contents.

If a store throws while applying an accepted live update, the other stores
still receive it and the session continues. The status shows “A live update
could not be applied. Refresh to resynchronize.” The console logs one fixed
warning without event contents or exception details. The alert persists across
later updates and reconnects until the page is refreshed or the session resets.

The on-demand CI workflow runs the full-lock npm audit independently of the Python
audits; the root README documents the Python audit.

## Deployment admission and transport bounds

History pages contain at most 50 deployments with unique positive safe integer ids
in strictly descending order, below the requested cursor and belonging to the
requested service when filtered. Each row requires string origin/user, a valid
start timestamp and a null or valid finish timestamp. The whole page is validated
and projected before publication; invalid pages retain the last good rows/cursor
and show **Retry history**. Refresh generations and websocket changes still win.

Launch results use the same row validation and must match the service identity
captured when the request began. An invalid success response does not install a
row or navigate: the outcome is uncertain, so refresh history before retrying.
A finished deployment remains finished if a delayed start event arrives. Explicit
deletions still remove rows; reconnect REST snapshots reconcile committed state.

All HTTP success/error bodies are capped at 1 MiB of streamed response bytes before
JSON decoding. Content-Length can reject early but never bypasses counted reads.
Overflow cancels the reader, returns a fixed body-free error, and never retries a
mutation. The existing 30-second deadline includes body reads; auth and caller
cancellation retain their request-local behavior.
