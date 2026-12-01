# FastDeploy Deployment Guide

This document explains how FastDeploy itself is deployed and how services are registered with it.

## FastDeploy Self-Deployment

FastDeploy is deployed using the ops-control infrastructure automation system with the `fastdeploy_deploy` role from ops-library.

### Deployment Methods

FastDeploy supports two deployment methods:

#### Development Deployment (rsync)
Uses local working directory for rapid development:

```bash
# Deploy from local development directory
just deploy-one fastdeploy
```

This method:
- Syncs code from `/Users/jochen/projects/fastdeploy` via rsync
- Ideal for testing changes before committing
- Preserves file permissions and symlinks
- Allows rapid iteration without git commits

#### Production Deployment (git)
Uses git repository for production deployment:

```bash
# Register FastDeploy for self-deployment
just register-one fastdeploy-self

# Then deploy via FastDeploy web UI
```

This method:
- Clones from GitHub repository
- Ensures reproducible deployments
- Supports tagged releases
- Used for production environments

#### Mac mini Playbook

On the Mac mini, changes from source synchronization or rendering `.env` queue
a FastDeploy service restart even when the systemd unit is unchanged. Ansible
runs the restart handler once after the play succeeds, including the frontend
build and service synchronization. With all three inputs unchanged, the play
does not restart the service.

Source synchronization excludes checkout-local `.vault_password` files. When
`vault_password` is defined, a dedicated template writes
`ansible/.vault_password` on the target with mode `0600`.

### Deployment Process

The `fastdeploy_deploy` role handles:

1. **Database Setup**
   - PostgreSQL database creation
   - Database migrations
   - Initial user creation

2. **Python Environment**
   - Virtual environment creation with uv
   - Dependency installation from `uv.lock`

3. **Frontend Build**
   - Node.js/npm dependency installation
   - Production build with Vite
   - Static file serving configuration

4. **Service Configuration**
   - Systemd service setup
   - Environment file creation
   - Log rotation configuration

5. **Initialization**
   - Admin user creation
   - Service synchronization from filesystem

### Configuration

Key configuration variables:

```yaml
# Database
fastdeploy_postgres_host: localhost
fastdeploy_postgres_database: fastdeploy
fastdeploy_postgres_user: fastdeploy

# FastDeploy settings
fastdeploy_site_path: /home/fastdeploy/site
fastdeploy_user: fastdeploy
fastdeploy_service_name: fastdeploy

# Deployment method
fastdeploy_deploy_method: rsync  # or git
fastdeploy_source_path: /Users/jochen/projects/fastdeploy  # for rsync
fastdeploy_git_repo: https://github.com/ephes/fastdeploy.git  # for git
```

FastDeploy also supports `DEPLOYMENT_ORPHAN_RECONCILE_DELAY_SECONDS` (default: `300`) in its `.env`. A deployment is only treated as orphaned once neither its start nor any step activity happened within this delay. This prevents brand-new deployments from being auto-finished before their steps are created, and deployments whose deploy task is still retrying to finish them from being finished early.

Deployments are single-flight per service: starting a deployment while the same service still has an active one returns `409 Conflict`. Other unfinished deployments that have reached the deployment token lifetime (`DEPLOYMENT_ACCESS_TOKEN_EXPIRE_MINUTES`, default `480`) allow a new start.

A start rechecks up to 50 orphan candidates and finishes eligible orphans on success. If it finds a 51st candidate, it refuses admission without changes. Open deployment history or call `GET /deployments/` with a user token to reconcile the backlog in batches, then retry. See [deployment admission](endpoints.md#post-deployments).

Private deployment configs are read from the validated descriptor with a 1 MiB
UTF-8 byte limit (including growth after opening). The JSON root and `context`
must be objects; `context.env`, when present, must be an object. The required
`deployment_id`, `access_token`, `deploy_script`, `steps_url`,
`deployment_finish_url` and `path_for_deploy` fields must be strings, as must
optional `ssh_auth_sock`. Size, decoding, JSON and shape failures return
`Invalid deployment configuration` without including config values in diagnostics.
The writer enforces the same serialized byte limit before creating a file or
starting a child, so oversized generated configs are recorded as launch failures.
When `DEPLOY_CONFIG_FILE` is set, any read failure stops task startup; only an
unset variable permits the legacy environment fallback.

The launcher supervises its detached child with a cleanup thread. If that thread
cannot start, it sends TERM then, if needed, KILL only to the new child's owned
process group, reaps the leader, and removes its credential config before reporting
launch failure. This exceptional synchronous path allows 100 ms for TERM,
100 ms for KILL and 100 ms for reaping (300 ms total), limiting API-loop delay.
Unconfirmed cleanup is reported with category-only diagnostics. The original startup error is retained as the launch error's cause.
The API records one failed launch and releases the service for a later attempt.

The deploy task starts the deploy script as `sudo -u <SUDO_USER> <script> --config <config file>`. This is an
argument list executed without a shell: `deploy_script` from the service's `config.json` (an absolute path, or a path
below the services directory) is one argument, the path of the script. It is not split into words and shell syntax in
it or in `SUDO_USER` is not interpreted, so a `deploy_script` cannot carry extra arguments or commands. sudo sees the
same command as before, so existing sudoers rules keep matching.

`DEPLOYMENT_MAX_RUNTIME_SECONDS` limits stdout draining, step reporting/retry waits and
process exit from the moment the task owns the created subprocess. Startup precedes
the deadline so cancellation cannot lose the process-group handle. The default is 1800 seconds
(30 minutes); configure a finite value greater than zero and at most 86400 seconds in
the API environment or `.env`. The launcher passes it to the detached task. The elapsed
deadline applies to silent and continuously producing scripts alike. On expiry, the
owned process group is stopped, its secure config is removed and failure is reported
before finishing. Cleanup and final failure/finish reports have their own bounded waits
outside this deadline; it is separate from orphan reconciliation.

At startup, `DEPLOYMENT_ACCESS_TOKEN_EXPIRE_MINUTES * 60` must be at least
`DEPLOYMENT_MAX_RUNTIME_SECONDS + 2731`. The allowance covers three 10-second
process teardown waits, two final API retry sequences (each at most eight
10-second attempts plus 1,270 seconds of backoff), and one second for integer JWT
expiry rounding. The default runtime therefore requires at least a 76-minute
deployment token; the default token remains 480 minutes. Shorter combinations
refuse startup. Open-step deployments retain their single-flight protection
through runtime and this finalization allowance, including admission and deletion
checks. This bound covers the runner's permitted waits, not launch latency (API
launch, interpreter start, sudo), unbounded OS scheduling or an external process it
lacks permission to signal; leave some headroom above the minimum. The API passes
`DEPLOYMENT_ACCESS_TOKEN_EXPIRE_MINUTES` to the runner process along with the runtime,
so the runner admits the same combination when it imports its settings.

The deploy task owns the deploy script it starts. The script runs in its own process group, and the task waits for
it on every path. Protocol records require strict UTF-8: damaged bytes in a line opening a JSON object
with a member name invalidate the run, without reporting a changed identity. Later output is still drained;
the task logs only a fixed UTF-8 protocol category, without the record. Ordinary non-JSON console bytes
remain skippable. A line longer than 10 MiB is skipped as a whole, up to its newline, with one message
on the task's stderr. On every exit path, including a successful leader exit, the task
checks its owned group. Remaining descendants receive `SIGTERM`, with up to 10 seconds to exit, then `SIGKILL`
with another 10-second wait. Reaping the leader has a separate 10-second limit. A foreground script whose group
has already exited receives no termination signal. Services must start through a service manager or deliberately
detach into a separate session; background processes left in the script's group are owned by the runner even
when they close stdout. Signals go only to the script's own process group id. After the leader is reaped, that
id stays reserved only while group members exist, so in the tiny window between the last member exiting and
a signal, a reused id could in theory reach an unrelated new group.

One shielded cleanup task owns this sequence through repeated cancellation. The config is retired only after
cleanup settles, then the original error or cancellation is propagated. Only confirmed group exit and leader
reaping permit a successful outcome. Permission errors, an unconfirmed group exit or a reap timeout are logged;
on an otherwise successful run they cause failure. The config is still retired after this bounded, unconfirmed
outcome. Limit: the `fastdeploy` user can only signal processes it has permission to signal, including scripts
started through `sudo -u deploy`. An unconfirmed cleanup is not proof that those processes stopped; operators
must investigate the runner's stderr diagnostics before recovery.

The deploy task (the detached `python -m deploy.tasks` process that runs the deploy script) reports each step to
`POST /steps/` and finally calls `PUT /deployments/finish/`. Scripts report a step with the state
`running` when it starts (optional) and with `success` or `failure` when it ends. The task forwards
only admitted named JSON lines as reports: `name` must be a string of at most 255 characters
(the API/storage limit) that is encodable as UTF-8 (no `\ud800`-style lone surrogate escapes), and `state` must be `running`, `success` or `failure`. Empty names remain
compatible with the API. A present but null/non-string/oversized name, or a missing/invalid state,
is rejected locally before HTTP or value-bearing diagnostics. Only the fixed `invalid step identity`
protocol category is logged; the rejected name/state is never logged. Later output is still drained,
but the run cannot finish successfully even if the script exits zero (see below).
Scripts must therefore not print other JSON objects with a `name` member.
A JSON object without `name` is not reported and is logged on stderr as `step result not posted`
with its size and key names (never its values). The one exception is the terminal record of the
Echoport backup runners, `{"event": "finish", "status": "success"|"failure", "message": "..."}`
(`message` optional, no other members): its outcome is already reported as the named `result` step,
so the task accepts it silently.
JSON members must be unique at every depth. Records may contain at most 64 nested object/array levels;
nonfinite numbers and integers beyond the interpreter's digit limit are refused. Duplicate members, excessive
nesting, numeric/resource decoder errors and malformed lines that open a JSON object with a member name
(`{"`, optionally with whitespace) are invalid protocol evidence, logged without their values. The runner drains later lines and preserves a nonzero script exit as
the primary failure, but even an exit-zero script cannot succeed after invalid protocol evidence. Ordinary
non-JSON console lines remain skippable, including bracket-prefixed output such as Ansible's `[WARNING]: ...`
on the merged stderr, a bare `{` or `[` of pretty-printed JSON, and valid non-object JSON.
Each report/finish attempt streams at most 4096 response wire bytes and has a
10-second elapsed budget covering headers, body and closure. Success bodies are discarded without
decoding or logging them. Error statuses are checked immediately without reading bodies and
still determine retries if closing the response fails. A `2xx` response with a complete body
within the byte limit still acknowledges the report if closing fails. The runner logs the close
failure on a best-effort basis. If writing to stderr fails, the acknowledgement or HTTP error still
governs the result and retry policy. External cancellation still propagates. Oversized bodies and
timeouts before a verdict count as transport failures and follow
the same retries.
Connection errors and `5xx` responses are retried with
exponential backoff (4 attempts per step, 6 for finishing the deployment, starting at 3 seconds), so a short API
restart, for example while fastdeploy deploys itself, does not leave the deployment active.
`DeployTask` retry configuration (`attempts`, `finish_attempts`, `sleep_on_fail`, or
`ATTEMPTS`, `FINISH_ATTEMPTS`, `SLEEP_ON_FAIL` when invoking the task directly)
is validated before the deployment script starts, and on assignment. Attempts must
be integers from 1 through 8, and the initial backoff must be finite from 0 through
10 seconds. Booleans are refused. The request helper also validates its attempt
override and backoff before any client call; invalid inputs raise a validation error
instead of silently succeeding or sleeping. The largest accepted retry sequence
has seven waits totalling 1270 seconds, plus the bounded response attempts; the
deployment runtime deadline still caps reporting while its script runs. A retried step report
that the API had already processed (only the response was lost) is recognized by its name and started timestamp and
changes nothing. `4xx` responses are not
retried. A step that still cannot be reported is logged to the task's stderr (the fastdeploy service
journal), and the task keeps reading the deploy script output. Any unacknowledged report, including a local
report-construction failure, makes the run incomplete even if the script exits zero: it must report an accepted
`failed step` before calling finish. A later accepted ordinary step does not erase earlier report loss.
Lines that are not a JSON object with a `name` member are
skipped. A JSON object without a `name` is logged to the task's stderr with its size and up to 10 shortened keys,
never its values. When the deploy fails, a "failed step" is reported with the same number of attempts as finishing.
If the exception message cannot be formatted, the failed step records the exception type instead. Diagnostics on stderr
are best effort and failure reporting preserves the original deployment error. Cancellation during failure reporting
leaves the report unacknowledged, and the runner logs the interruption. The original error also
takes precedence if finishing fails or is cancelled after a failed deploy. The runner logs interrupted finalization
in that case. After a successful deploy, cancellation during finalization propagates to the caller.
Without an acknowledged failed step, the deployment stays open and stops blocking new deployments once it is older
than `DEPLOYMENT_ACCESS_TOKEN_EXPIRE_MINUTES`.
If such a deployment has no running or pending steps left (every step was already reported as successful before the
script failed), it is orphaned: once `DEPLOYMENT_ORPHAN_RECONCILE_DELAY_SECONDS` passed without activity, the orphan
reconciliation finishes it as failed with a `deployment orphaned` failure step that records the reason (see
[Orphaned deployments](endpoints.md#orphaned-deployments)). The fastdeploy journal ("not finishing the deployment")
has the deploy task's side of it.

## Service Registration

Services are registered with FastDeploy using the `fastdeploy_register_service` role.

### Registration Process

1. **Create Registration Playbook**

Create `playbooks/register-<service>.yml` in ops-control:

```yaml
---
- name: Register service with FastDeploy
  hosts: macmini
  become: true
  tasks:
    - name: Register service
      include_role:
        name: local.ops_library.fastdeploy_register_service
      vars:
        fd_service_name: "myservice"
        fd_service_description: "My service description"
        fd_fastdeploy_root: "/home/fastdeploy/site"
        fd_runner_content: |
          #!/usr/bin/env python3
          # Custom deployment script here
```

2. **Register the Service**

```bash
just register-one myservice
```

### Registration Components

The registration process creates:

#### Service Directory Structure
```
/home/fastdeploy/site/services/myservice/
├── config.json          # Service metadata for FastDeploy UI
└── deploy.py            # Deployment script (FastDeploy calls this)

/home/deploy/runners/myservice/
└── deploy.py            # Source deployment script
```

#### Security Configuration
- Deploy user creation with restricted permissions
- Sudoers rules for cross-user execution (`fastdeploy` → `deploy`)
- SOPS age keys for secrets decryption
- Proper file permissions and ownership

#### Service Configuration
Service definitions are admitted before any synchronization writes or events.
JSON configs and YAML playbooks reject repeated mapping keys at any depth and more
than one `<<` merge key per mapping; diagnostics do not include configuration
values. Merges follow the YAML merge rules: an explicit key overrides a merged one
and earlier merge sources win over later ones. Ordinary aliases remain supported
within the existing depth/node budget. A separate 50,000-pair budget meters YAML
merge materialization before allocation, so repeated merge aliases cannot expand
unchecked. JSON rejects nonstandard constants (`NaN`, `Infinity`, `-Infinity`) and
nonfinite overflowed floats at every nesting level; finite application settings
are preserved.

One complete source preparation admits at most 1,000 services, 4,096 scanned root
entries (including non-service files), 16 MiB of actual source bytes and 500,000
work units. Directory scanning streams entries and refuses excess before collecting
the whole tree. Each config is read and decoded once, and its admitted object is
reused for validation after all referenced playbook generations have been captured.
Each shared playbook is read and parsed once per inventory for the same approved
source path. Each service receives its own planned step list and
objects. Each visited JSON/YAML value, YAML parse event, materialized mapping/merge
pair and per-service playbook step consumes work.
Reads stop after the remaining byte allowance plus one refusal byte. Exact-limit
inventories are supported. Exhaustion refuses the entire authoritative sync before
updates, deletions or events, also with `--force`; there is no partial inventory.

The config reader owns its file descriptor through stream setup and releases it
on failure. Each descriptor read compares device/inode, mode, size and nanosecond
mtime/ctime before and after reading. Service sync records the selected root/directories/configs
and referenced playbooks, then revalidates path generations after preparing the
complete set, before any database updates or deletions. Same-inode rewrites,
replacements and added/removed service directories refuse the whole sync with the
existing value-free configuration error (HTTP 422 / CLI exit 1). Retry after the
source tree is stable; `--force` does not bypass this check. Atomic replacements
completed before selection are supported; a concurrent replacement may require
retry. This is metadata change detection, not a filesystem transaction or lock on
operator writes after final validation.

An optional `deploy_script` must be a nonblank string without NULs, naming one
executable. Optional `steps` must be a list of objects, each with a nonblank string
`name` of at most 255 characters without NULs. Missing fields retain the default script/placeholder behavior;
unknown service and step extension fields are preserved. Runtime-owned fields
`id`, `deployment_id`, `state`, `started`, `finished` and `message` are refused in
configured steps. Planning copies only names, including from stored legacy configs
and successful history: every new step has a fresh ID, empty message, pending
state and no execution timestamps or deployment association until preparation.
Historical rows keep their original results. Explicit steps must be valid even
when `ansible_playbook` replaces them with playbook-derived steps. Any invalid
service refuses the entire sync, including when `--force` is used.

The `config.json` contains:

```json
{
  "name": "myservice",
  "description": "Service description",
  "deploy_script": "deploy.py",
  "steps": [
    {"name": "prepare"},
    {"name": "bootstrap"},
    {"name": "ansible"},
    {"name": "verify"}
  ]
}
```

### Deployment Script Requirements

Registered services must provide a deployment script that:

1. **Accepts Configuration**
   ```python
   parser = argparse.ArgumentParser()
   parser.add_argument('--config', help='Configuration file path')
   args = parser.parse_args()
   ```

2. **Handles FastDeploy Config Structure**
   ```python
   config = json.load(open(args.config))
   deployment_id = config.get('deployment_id')  # id of this deployment as a string, e.g. "42"
   service_name = config.get('deploy_script', '').split('/')[0]
   ```

3. **Outputs JSON Status**
   ```python
   def emit_step(name, state, message=""):
       step_data = {"name": name, "state": state}
       if message:
           step_data["message"] = message
       print(json.dumps(step_data), flush=True)

   # States: "running", "success", "failure"
   emit_step("Install packages", "running", "Installing dependencies...")
   emit_step("Install packages", "success", "All packages installed")
   ```

4. **Returns Exit Code**
   - Return `0` for success
   - Return non-zero for failure
   - Handle exceptions gracefully

### Retained Ansible JSON callback

Runners selecting `ansible/callback_plugins/json_cb.py` receive one JSON line per
terminal callback. Each line has a zero-based `position`, UTC `start`/`end`
timestamps (the next observation starts at the preceding end), task `name`,
`state`, `outcome`, `ignore_errors`, `error_message` and `misc` result data.
The states remain compatible with the server:

| Callback | State | Outcome |
| --- | --- | --- |
| OK | `success` | `ok` |
| Failed, including ignored failures | `failure` | `failed` |
| Skipped | `success` | `skipped` |
| Unreachable | `failure` | `unreachable` |

Skipped means no work was required; `outcome` distinguishes it from executed work.
Ignored failures retain `failure` with `ignore_errors: true`; ignoring an Ansible
error does not report that step as successful. Unreachable hosts always fail.
Timing measures the interval between observations, not per-host execution time.

Task `no_log` or result `_ansible_no_log` censors the entire payload before message
extraction/serialization. The name becomes `censored task`, `error_message` is
empty and `misc` contains only a `censored` marker; status, position and timing
remain available. Otherwise Ansible's callback serializer supplies `misc`, omitting
internal and verbosity-controlled fields. Install the updated callback with the
retained runner before its next use; this change does not deploy it.

Run the callback regressions with `uv run pytest tests/unit/json_callback_test.py`.
They use synthetic tasks/results and the development `ansible-core` dependency;
no playbooks or host connections are involved.

## Security Model

FastDeploy uses a multi-user security model:

```
Web Request → FastDeploy (fastdeploy user)
    ↓
    Creates secure config in /var/tmp/
    ↓
    sudo → deploy.py (deploy user)
    ↓
    - Clones ops-control
    - Runs ansible-playbook
    - Has access to SOPS keys
```

Key security features:
- **User isolation**: FastDeploy runs as `fastdeploy`, deployments as `deploy`
- **Sudo restrictions**: Specific sudoers rules per service
- **Config security**: [Temporary config ownership and descriptor validation](#temporary-configuration-ownership)
- **Secrets management**: SOPS-encrypted secrets, keys only readable by deploy user
- **No network privileges**: Deploy user cannot make outbound connections

### Temporary configuration ownership

FastDeploy creates mode-0640 regular files owned by its service user in `/var/tmp`.
The deployment user must belong to the file's group to read them; the group has
no write permission. Readers also accept mode 0600 when running as the owner.
The kernel checks access on open, and FastDeploy validates type and mode on that
same descriptor. Symlinks and nonregular files are rejected.

If staging cannot open a write stream, FastDeploy closes the duplicate write
descriptor and runs its normal cleanup on the staged file.

Cleanup only accepts files created by the current process. It retains a descriptor
until cleanup to preserve the file's identity, refuses replacement paths and hard
links, and overwrites the validated descriptor before unlinking. Exit cleanup uses
the same checks and continues with the other files if a retained descriptor fails
to close. Retirement logs a fixed warning and does not retry the close. The launcher cleans its config when the detached task exits, or
if launch fails, releasing the retained descriptor. A refused cleanup returns false and logs an error; the replacement
is left intact. Overwriting is best effort and does not guarantee erasure on SSDs
or copy-on-write filesystems.

Keep the config directory and its ancestors under trusted ownership. A custom
directory must not be writable by untrusted users; the default `/var/tmp` must be
root-owned with the sticky bit. Processes with the service user's UID and root
are trusted: POSIX does not offer an atomic inode-conditional unlink, so they must
not rename paths concurrently between the final identity check and unlink.


## Troubleshooting

### Common Issues

1. **Service not appearing in UI**
   - Check `config.json` exists in `/home/fastdeploy/site/services/`
   - Run `python commands.py syncservices` to refresh
   - Verify API token is valid

2. **Deployment fails with permission denied**
   - Check sudoers rule exists in `/etc/sudoers.d/fastdeploy_<service>`
   - Verify deploy user exists and has correct permissions
   - Check config file permissions (should be 0o640)

3. **"deployments succeed but no steps execute"**
   - Often caused by systemd hardening features
   - Check `NoNewPrivileges=false` and `PrivateTmp=false` in service
   - See [systemd-hardening.md](systemd-hardening.md) for details

4. **Script errors with 'service_name' KeyError**
   - Extract service name from `deploy_script` field, not `service_name`
   - Use: `service_name = config.get('deploy_script', '').split('/')[0]`

### Debugging Steps

1. Check FastDeploy logs: `journalctl -u fastdeploy -f`
2. Test deployment script manually:
   ```bash
   sudo -u deploy /home/deploy/runners/<service>/deploy.py --config /path/to/config.json
   ```
3. Verify database state: Check deployments and steps tables
4. Test service registration: `python commands.py syncservices`

## Development Workflow

1. **Test locally**: Use `just deploy-one fastdeploy` for development
2. **Register service**: Create registration playbook and run `just register-one <service>`
3. **Test deployment**: Use FastDeploy web UI or test script
4. **Iterate**: Make changes and re-deploy as needed
5. **Production**: Register FastDeploy for self-deployment when ready

This workflow allows rapid development while maintaining production deployment capabilities.

### Concurrent service sync and private runner configuration

Service sync holds a database transaction advisory lock before reading either
filesystem definitions or database services, through commit/rollback. Concurrent
syncs wait and then read current inputs; no stale source snapshot is retried.

Manual service deletion takes the same advisory lock before taking the
per-service row lock. This lets a sync commit or roll back its inventory
changes before a waiting manual deletion proceeds.

Source-only directory discovery, pinned reads, parsing and generation validation
run through Starlette's public thread helper and its shared bounded AnyIO worker
capacity. Both service-name discovery and complete config preparation leave the
event loop free. Model construction and all DB/UoW work stay on the calling async
context. Cancellation (including repeated cancellation) waits for the worker to
finish before propagating and rolling back the sync transaction, retaining its
advisory lock and worker capacity throughout. A cancelled preparation discards its
result, even if it completed successfully; it cannot publish a partial inventory.
This can delay cancellation while a filesystem read settles.
Per-service deletion locks and active-deployment/deletion-count safeguards still apply.

Private runner JSON refuses duplicate object members at every depth, including
credentials, executable paths and nested environment values. Invalid inputs produce
`Invalid deployment configuration` without exposing member names or values.
Generated configurations and descriptor-bound cleanup follow the same existing contract.

### Frontend reconnect snapshots

After a replacement websocket authenticates, the client refreshes services,
available names, the deployment history (the pages already loaded, or the first
page of the last history filter when none was loaded) and previously hydrated
deployment steps, whether or not a view showing them is mounted. Repeated
authentication on one socket coalesces into one refresh. History refresh is
bounded by the number of pages already visible; it does not drain older history.
If a history refresh loses ownership (another socket replacement or logout) after
it cleared the page, the history shows the retry message instead of an empty list.
A deployment started while a history request is in flight is kept even when that
older page does not list it yet. Complete step snapshots remove absent rows from both maps
and the running-step scroll index. Live events received during a request retain
ownership of their ids. Logout, socket replacement and newer requests fence late results.

Service-name requests are awaited and latest-request owned. A failed request keeps
confirmed names and shows a generic retry message on Services; retry clears it.
Session reset clears names, loading and errors. No raw server error enters this feedback.

### API interruption before launch

The plan and its initial running/pending steps commit before child launch. If the
API process dies in that gap, restart does not relaunch the plan. Open steps keep
it active beyond the orphan reconciliation grace period until the deployment-token
lifetime expires. It then counts as stale and permits a subsequent start, but
remains unfinished: ordinary orphan reconciliation applies only to plans without
open steps. Automatically finishing such expired open-step plans requires a
separate recovery-policy change; the grace period alone cannot prove no worker exists.
