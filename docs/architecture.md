# fastDeploy Architecture

## Overview

fastDeploy is a deployment automation platform built with modern software architecture patterns that enable both technical and non-technical users to deploy web applications reliably and efficiently. The system follows Domain-Driven Design (DDD) principles, implements event-driven architecture patterns, and maintains a clean separation of concerns across all layers.

## System Architecture

### High-Level Design

fastDeploy follows a **Hexagonal Architecture** (Ports and Adapters) pattern, organizing code into distinct layers with clear boundaries and dependencies that flow inward:

```mermaid
graph TB
    subgraph "External Layer"
        WEB[Web UI - Vue.js]
        API[REST API]
        WS[WebSocket]
        CLI[CLI Tools]
    end

    subgraph "Entrypoints"
        FAST[FastAPI App]
        ROUTES[API Routes]
        WSMGR[WebSocket Manager]
    end

    subgraph "Service Layer"
        MB[Message Bus]
        HANDLERS[Command/Event Handlers]
        VIEWS[Query Views]
    end

    subgraph "Domain Layer"
        MODELS[Domain Models]
        EVENTS[Domain Events]
        COMMANDS[Commands]
    end

    subgraph "Adapters"
        REPO[Repositories]
        ORM[SQLAlchemy ORM]
        ANSIBLE[Ansible Runner]
    end

    subgraph "Infrastructure"
        DB[(PostgreSQL)]
        FS[File System]
        SSH[SSH/Ansible]
    end

    WEB --> API
    API --> FAST
    WS --> WSMGR
    CLI --> FAST
    FAST --> ROUTES
    ROUTES --> MB
    ROUTES --> VIEWS
    WSMGR --> MB
    MB --> HANDLERS
    HANDLERS --> MODELS
    HANDLERS --> REPO
    MODELS --> EVENTS
    MODELS --> COMMANDS
    REPO --> ORM
    ORM --> DB
    HANDLERS --> ANSIBLE
    ANSIBLE --> SSH
    VIEWS --> REPO
```

### Technology Stack

#### Backend Stack
- **Framework**: FastAPI - Modern async Python web framework with automatic OpenAPI documentation
- **Database**: PostgreSQL with asyncpg for high-performance async database access
- **ORM**: SQLAlchemy 2.0 with imperative mapping for clean domain model separation
- **Message Bus**: Custom async message bus for command and event handling
- **Service jobs**: Registered scripts can run Ansible playbooks for infrastructure automation
- **Application installation**: [FastDeploy deployment guide](deployment.md#installing-fastdeploy)
- **Testing**: pytest with comprehensive async support and fixtures

#### Frontend Stack
- **Framework**: Vue.js 3 with Composition API for reactive UI components
- **Build Tool**: Vite for fast development and optimized production builds
- **State Management**: Pinia stores for centralized state management
- **Real-time**: WebSocket client for live deployment updates
- **HTTP Client**: Custom client built on mande with authentication interceptors
- **Testing**: Vitest for component and integration testing

#### Infrastructure
- **Process Management**: Justfile for task automation (migrating from Honcho)
- **Code Quality**: Ruff (linting + formatting), mypy (type checking), pre-commit hooks
- **Documentation**: MkDocs with Material theme
- **Packaging**: UV build backend for modern Python packaging

## Core Design Patterns

### Domain-Driven Design (DDD)

fastDeploy implements DDD with rich domain models that encapsulate business logic:

#### Aggregates
The domain layer contains several key aggregates, each maintaining its own consistency boundary:

- **User**: Manages authentication, tokens, and permissions
- **Service**: Defines deployable applications with their configuration
- **Deployment**: Orchestrates the deployment process and tracks state
- **Step**: Represents individual deployment actions within a deployment
- **DeployedService**: Tracks the relationship between services and their deployments

#### Domain Events
All aggregates inherit from `EventsMixin`, providing event recording capabilities:

```python
class EventsMixin:
    def record_event(self, event: Event):
        """Record a domain event for later processing"""
        self.events.append(event)
```

Events capture all significant state changes:
- `UserCreated`, `UserUpdated`, `UserDeleted`
- `ServiceCreated`, `ServiceUpdated`, `ServiceDeleted`
- `DeploymentStarted`, `DeploymentFinished`, `DeploymentFailed`
- `StepProcessed`, `StepUpdated`

### Event-Driven Architecture

#### Command-Query Responsibility Segregation (CQRS)

The system separates read and write operations:

**Commands** (Write Operations):
- `CreateUser`, `UpdateUser`, `DeleteUser`
- `CreateService`, `UpdateService`, `DeleteService`
- `StartDeployment`, `ProcessStep`, `FinishDeployment`

**Queries** (Read Operations):
- Handled through dedicated view functions
- Optimized read models for different use cases
- No side effects on domain state

#### Message Bus Pattern

`MessageBus.handle()` dispatches a command or event and drains the events
collected from the unit of work in FIFO order. Each successful handler appends
new events behind pending work; event handlers run in registration order. The
queue uses a deque with constant-time front removal, so removing all messages
from a large synchronization batch takes linear work. For
example, a command producing `first` and `second`, where handling `first`
produces `nested`, dispatches `first`, `second`, then `nested`, exactly once.

After follow-ups finish, `handle()` returns the initial command handler's result.
Event handler return values do not replace it; an initial event returns `None`.
A bus and its UOW belong to one operation at a time. A reentrant or concurrent
`handle()` call raises `RuntimeError` before touching the active queue or invoking
a handler. Use a separate bus/UOW for an independent concurrent operation.
On success, failure or cancellation, `handle()` clears its queue before releasing
ownership. A subsequent call starts with its own message.

The deployment start endpoint subscribes a temporary `DeploymentStarted` handler
to capture the HTTP response data. It removes that handler when dispatch exits,
including on success, rejection or cancellation. The normal event publisher stays
registered.

Events with no registered subscribers are skipped and the queue continues draining.
After an ordinary event-handler exception, later handlers and events continue.
Commands require a registered handler; missing command handlers raise `KeyError`.
Command-handler exceptions propagate to the caller and abort that dispatch before
collecting its generated events; this does not promise rollback of the unit of
work's pending events.
`asyncio.CancelledError` propagates during either kind of handler await, without
running later handlers. Dispatch and WebSocket publication diagnostics are best
effort. Delivery, command results and handler failure propagation continue when
a diagnostic sink raises an ordinary exception.
Diagnostics include message type and IDs. Error records add a bounded exception
category and omit payloads, exception messages and tracebacks.

`uv run pytest tests/unit/messagebus_dispatch_test.py` protects these existing
contracts with synthetic command/event classes and a fake unit of work. Tests
assert observable call order/results; cancellation uses synchronization events
rather than timing sleeps. The existing `messagebus_logging_test.py` separately
checks metadata diagnostic fields.

Benefits:
- Decoupled components
- Asynchronous processing
- Event cascading support
- Transaction boundary management

### Repository Pattern

Abstract repositories provide a collection-like interface for domain objects:

```python
class AbstractServiceRepository(ABC):
    @abstractmethod
    async def add(self, service: Service) -> None:
        """Add a service to the repository"""

    @abstractmethod
    async def get(self, id: int) -> Service:
        """Retrieve a service by ID"""

    @abstractmethod
    async def get_by_name(self, name: str) -> Service:
        """Retrieve a service by name"""
```

Multiple implementations support different scenarios:
- `SqlAlchemyServiceRepository`: Production persistence
- `InMemoryServiceRepository`: Testing and development
- `TestableServiceRepository`: Controlled testing scenarios

The in-memory service repository assigns increasing IDs across deletions.
Adding a service with an existing ID replaces that row in place and preserves
list order. Adding a service with an unknown explicit ID raises `NoResultFound`.

Both step repositories raise `NoResultFound` for a missing step ID. The
in-memory step repository assigns increasing IDs across deletions and keeps the
row and ID of a stored step that is added again, as step progress reports do, so
descending `before_id` pages continue to visit each retained step once.

### Unit of Work Pattern

The Unit of Work pattern manages transactions and coordinates repositories:

```python
class AbstractUnitOfWork:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.rollback()

    async def commit(self):
        """Commit the transaction"""

    async def rollback(self):
        """Rollback the transaction"""

    def collect_new_events(self):
        """Collect events from all repositories"""
```

Features:
- Atomic operations across multiple repositories
- Automatic event collection
- Transaction lifecycle management
- Consistent error handling

### Dependency Injection

The bootstrap system provides flexible dependency injection:

```python
def bootstrap(
    use_fake_email: bool = False,
    use_in_memory: bool = False,
    use_testable: bool = False,
) -> MessageBus:
    """Configure and wire up the application dependencies"""
```

This enables:
- Environment-specific configurations
- Easy testing with mock implementations
- Clean separation of concerns
- Runtime dependency resolution

## Frontend Architecture

### Component Architecture

Vue.js components are organized by feature:

```
frontend/src/
├── components/           # Reusable UI components
│   ├── ServiceList.vue
│   ├── ServiceDetail.vue
│   ├── DeploymentList.vue
│   ├── DeploymentDetail.vue
│   └── WebsocketStatus.vue
├── stores/              # Pinia state stores
│   ├── auth.js         # Authentication state
│   ├── deployment.js   # Deployment management
│   ├── service.js      # Service management
│   └── websocket.js    # WebSocket connection
└── views/              # Page-level components
    ├── Home.vue
    ├── Login.vue
    └── Dashboard.vue
```

### State Management

Pinia stores provide centralized state management with a clean API:

```javascript
export const useDeploymentStore = defineStore('deployment', {
    state: () => ({
        deployments: [],
        currentDeployment: null,
        loading: false
    }),

    actions: {
        async fetchDeployments() {
            // Fetch deployments from API
        },

        handleWebSocketUpdate(data) {
            // Process real-time updates
        }
    }
})
```

### Real-time Communication

WebSocket integration provides live deployment updates. Concrete event models
enforce their wire `type` at construction (`authentication`, `user`, `service`,
`step` or `deployment`). Related variants share a type, such as service creation,
updates and deletion.

```javascript
class WebSocketClient {
    connect(token) {
        this.ws = new WebSocket(`${WS_URL}/${uuid}`)
        // The token is the first message, never part of the address
        this.ws.onopen = () => this.ws.send(JSON.stringify({ access_token: token }))
        this.ws.onmessage = this.handleMessage
    }

    handleMessage(event) {
        const data = JSON.parse(event.data)
        // Dispatch to appropriate store
    }
}
```

### Frontend transport lifetime

The Pinia auth store watches the effective HTTP API and WebSocket destinations.
A change to either retires the current session and pending logins synchronously.
The existing client still reconnects after a connection drop while its destination
and session remain current. Pinia stops the watcher when disposing the store and
installs a new one on recreation. Each replacement socket starts unauthenticated.
Deployment, step, service and user frames can update the stores only after the
current socket receives an authentication success. Authentication and
informational frames retain their existing handling.
If the browser refuses to create a WebSocket, the UI shows an offline error and
stops retrying that connection. Check the WebSocket URL and refresh to retry.
The HTTP login stays active.
Each new browser socket has 15 seconds to open. If it stays pending, the browser
shows `Websocket connection timed out.` and retires the socket using the normal
reconnect budget. Opening cancels that deadline and starts authentication.
If sending WebSocket credentials throws, the browser retires the socket, shows
`Unable to send websocket credentials.`, and uses the same reconnect
budget as a normal close. Retrying does not wait for a close event from that socket.
The diagnostic contains no credentials or transport exception details.
After successfully sending credentials, each browser socket waits up to 15 seconds
for a valid authentication reply. Close, replacement, protocol error or logout
cancels whichever deadline is active. A valid authentication reply ends the
authentication deadline. If the peer stays silent, the browser
retires the socket and uses the same bounded reconnect path. The HTTP login
stays active on timeout.
After a lost connection the browser retries with growing waits, three times after one second each and
then up to a minute apart, for about six minutes (`RECONNECT_DELAYS_MS` in `frontend/src/websocket.ts`).
That covers a laptop waking up, a network change and a reboot of the host. An authenticated connection restores
the full budget. If every retry fails, the dashboard shows
`Websocket reconnect attempts exhausted. Refresh to try again.` alongside its offline
indicator. Refresh the page to establish a fresh connection and reload current state.
Starting a fresh connection or ending the session clears the alert.

The dashboard shows the latest server close warning from the authenticated socket,
such as `Your session has expired.`, as plain text capped at 256 UTF-16 code units.
The warning remains visible during closure and reconnect attempts. It clears when a
replacement socket authenticates or the session ends.

The websocket activity indicator stays lit for one second after the latest admitted
message. Each status store owns one replaceable expiry timer, including during
bursts. Resetting the store (also on logout) cancels that timer; an old session
cannot expire activity in a later one.

Every frontend HTTP call has a 30-second whole-request deadline, including response
body reading and decoding. Success and error bodies additionally have a 1 MiB
streamed-byte ceiling before JSON decoding. When headers arrive for a retired
session or destination, the client cancels the response body before reading it.
It checks ownership again after decoding. Content-Length only enables early
rejection; every chunk is counted even when the header is absent or incorrect.
Chunks are copied as they arrive into one geometrically growing buffer capped at
1 MiB. The client retains no list of fragments and decodes only the bytes received.
Overflow cancels the reader. An oversized success response raises a fixed,
payload-free error. An oversized HTTP refusal keeps its status and carries no
decoded body, so a service deletion can still show the appropriate 409 or 404 feedback.
Force sync requires a valid confirmation from the refusal body.
A private AbortController forwards caller cancellation to fetch. Both
cancellation and deadline expiry settle the call even if the transport ignores
abort; timers and caller listeners are retired on every outcome.
Expiry is reported as `TimeoutError`, caller cancellation as `AbortError` (or the
caller's supplied reason). Store loading flags and pending event fences are then
released by their existing completion paths. No request is automatically retried.
A timed-out deployment or service sync may already have reached the server: refresh
its state before deciding whether to retry.

A synchronous store failure during delivery of an admitted domain event leaves
the socket and login active, and the remaining stores still receive the event.
The status displays one fixed resynchronization alert and the console logs one
fixed warning, both without event contents or exception details. Later
deliveries and reconnects leave the alert visible.
Reloading the page fetches current state, and resetting the session clears the alert.

### Service view mutations

If the connection drops again during a reconnect refresh, the Services view
keeps the last visible service list and offers `Retry services` once the
interrupted request settles. A newer refresh takes precedence.
If the available-name refresh is interrupted, the view keeps the last available
names and offers a separate `Retry service names` action.

The Services view opens the newest global history page on every visit, so its activity column
also covers deployments from before the login. It requests the steps of unfinished
deployments without a complete inventory one after another, each once per visit, and
shows a step count only for a complete inventory.

The Services view offers the ordinary sync regardless of unregistered names, so
edited and removed definitions of registered services can be synced too; a click
never forces the sync.
The Services view allows one sync action per login session at a time. The sync,
force sync and retry sync controls are disabled while the action is pending,
including the service list refresh after a verified receipt. Signing out or
replacing the session releases the controls for the next session.
The store reports a verified sync separately from its inventory read, which
can succeed, fail, or be superseded by a newer refresh. If the read fails, the
receipt stays visible and `Retry services` repeats only the inventory GET.

A service deletion stays pending in the service store until its request settles.
Remounting the list keeps the delete button disabled for that service. A WebSocket
deletion for the same service removes the row immediately and retires the
request's row and error updates. After that event, the deletion completes
successfully if the current session gets HTTP 404 or loses the HTTP response.
An HTTP 404 without that event still asks the user to refresh the service list.

The service detail clears token feedback and discards outstanding token results
when the route changes or the selected service disappears or changes identity.
Updates to the same service ID and name keep the token form and result.

A deployment start sends its service token in the Authorization header of
`POST /deployments/`. Later requests on the same HTTP client use its original
authentication defaults. After token issuance, the browser checks that the
loaded service name still resolves to the selected ID before sending the POST.
If the service was removed or replaced, the Services view asks the user to select
the service again. This message stays visible even if the original row is gone.

### REST snapshot admission

The dashboard decodes bounded JSON response bodies as strict UTF-8. Invalid
encoding raises a protocol error before snapshot validation, preserving the last
good snapshot and its retry path. An HTTP error response with a malformed body
keeps its status (for example 429 on login) and carries no body. Explicit text
responses still use replacement
characters for malformed bytes, and raw responses preserve the bytes.

Deployment history validates every row before modifying cached data or paging
state. Pages have at most 50 unique positive safe integer ids in strictly descending
order below `before_id`, and every row must belong to `service_id` when requested.
Origin/user are strings, start is a valid ISO timestamp, finish is null or a valid
ISO timestamp, and optional deletion flags must be boolean (history rows cannot be
deleted). An optional `result` must be one of `running`, `succeeded`, `failed` or
`incomplete` and fit the row (`running` only unfinished, `succeeded` and `incomplete`
only finished). Only declared fields are projected. Invalid responses keep last-good
rows/cursor and expose an explicit retry; valid pages preserve intervening events.
Start responses use the same decoder and must match the service identity captured
before the launch request. Invalid success responses are ambiguous outcomes:
no row or navigation is published, and users must refresh history before retrying.
A cached terminal deployment cannot regress to unfinished through a delayed start
event. Deletion events remain effective; reconnect REST remains authoritative.
The first websocket authentication after login refreshes the same state as a reconnect:
the server does not replay events, so a finish published between the first page load and
the subscription would otherwise stay invisible. The deployment page reloads its own row
at the same moment unless its finish is known, because the history window need not contain it.
A reconnect restores the previously visible history depth up to 200 rows. If
another disconnect interrupts paging, the next reconnect retries that depth for
the same filter. Selecting a different service or explicitly reloading the list
starts a fresh first page.

Step pages above the 25-row limit are rejected before any row is read or projected.
Step hydration builds a complete isolated snapshot. Every row needs a positive
safe integer id, the requested deployment id, string name/message, one of
`pending`, `running`, `success`, `failure`, and `started`/`finished` as null or
parseable ISO datetime strings. Duplicate ids and ids already owned by another
cached deployment reject the entire response. Before publishing, the store checks
ownership across all staged pages again, including ownership recorded by live
deletion events. A conflict leaves the previous complete inventory and live events
in place and exposes the existing retry path. Only declared fields are copied;
unknown keys (including object-method names and camel-case aliases) never enter
the case/date converter. Dates are normalized before any deletion or insertion.
A rejected response leaves the step map, deployment map and scroll history intact;
the caller shows the existing retry feedback, and pending event fences are released.
Each step event is recorded in all pending snapshots for its own deployment only,
so overlapping requests preserve newer rows and deletions.

Services likewise require a complete list with unique positive safe integer ids,
string names and object (non-null, non-array) data. Available names require an
array of unique strings. Both responses are checked before publication, keep the
last good state on rejection and use fixed, payload-free request-local error
messages. Valid snapshots still preserve websocket-touched ids, including deletes.

REST rows may omit `type`. When present, it must match the row kind
(`deployment`, `step` or `service`); a mismatch rejects the entire response and
leaves the last good snapshot available.

An optional `deleted` flag on step or service rows must be a boolean, as on the
websocket. REST and websocket admission share the identifier, timestamp, step-state
and deletion predicates in `frontend/src/wireValues.ts`, so both paths keep one
wire contract.

Timestamps require real Gregorian calendar dates in years 0001–9999, including leap-year rules,
hours 00–23, minutes/seconds 00–59 and valid offset components. Impossible dates
and `24:00` are refused before conversion, rather than normalized into another
day. Supported ISO forms retain optional seconds/fractions, `Z` or numeric offsets
(`+05:30` / `-0530`), and legacy timestamps without a timezone. REST and websocket both interpret legacy timestamps as UTC. Explicit offsets
preserve the represented instant, and fractions keep JavaScript's millisecond
conversion. Invalid dates refuse the whole REST snapshot or websocket
message without changing business data.

All admission runs after the existing session/refresh-generation ownership checks;
obsolete responses cannot publish data or failure feedback over a newer request.

Service-token issuance admits only an object with `token_type: "bearer"` and a
nonempty `service_token` string of at most 16,384 printable ASCII characters, without
spaces. Other response fields are ignored; the frontend does not
decode or verify the JWT. Invalid JSON/shapes return no token and fixed retry
feedback. Error feedback uses fixed status-based messages, never body or exception
text, so credentials cannot enter diagnostics. Session retirement is checked before
admission; detail-view request generations still discard results and feedback from
former routes. Concurrent deployment requests retain their request-local callbacks.

### Login Session

Everything the web UI holds for a logged-in user belongs to one login session and ends with it
(`frontend/src/stores/auth.ts`, `endSession`):

- The auth store keeps the websocket client of the session. Ending the session disposes it: its event
  handlers are detached, the connection is closed, and a disposed client never reconnects,
  authenticates or passes a message to a store again, also not from a reconnect timer that was already
  waiting or a connection that opens late.
- The services, deployments and steps stores and the websocket status are reset. Their HTTP clients are
  replaced by clients without `Authorization` header (`getClient()` only sets the header while an access
  token exists).
- The access token and the password are cleared. The password is also cleared after a successful login
  and removed from the login request options when the request has finished.
- The auth store counts sessions (`sessionId`). Every store action that waits for a response remembers
  the session it started in (`rememberSession()` in `frontend/src/stores/session.ts`) and drops the
  response if the session has changed meanwhile, so a late response cannot fill the stores of a
  logged-out UI or of the next user. New store actions that write a response into a store have to do
  the same.

Shortly before the access token expires the session can be extended without ending it
(`renewSession`): the auth store reads `exp` from its token and sets `expiresSoon` 120 s before it
(one timer, replaced by every new token and cleared when the session ends); the bar in `App.vue`
(`SessionRenewal.vue`) then asks for the password. A new token from `POST /token` keeps `sessionId`,
replaces the stores' HTTP clients and goes to the websocket client (`reauthenticate`), which sends it on
an open connection that has already sent its credentials and uses it for every later connection. The
server replaces its expiry timer on that re-authentication; if the old timer closed the connection
first, the reconnect authenticates with the new token. The server answers authentication frames in
order; a refusal of a token that the session has already replaced (a reconnect sent the old token just
before the renewal finished) reconnects with the current token instead of ending the session. The
renewal logs in as `sessionUsername`, the name sent with the session's successful login, never as the
login form's field. Errors (wrong password, 429) leave the session
unchanged; an answer that arrives after the session ended is dropped.

A session ends on logout, which the UI performs when the server rejects the session's current token on
the websocket, on auth-store reset, and before a new session starts on a successful login. Reset also clears the
username, login error and router reference without navigating. Session and login-attempt IDs keep
increasing, so a pending login cannot become current again after reset. A successful login always
begins with empty stores, new clients and a new websocket client.

Starting a deployment (`startDeployment`) converts the response of `POST /deployments/` like every other
deployment (camel case keys, dates) and treats it as the oldest state of that deployment: a row that the
websocket or a list fetch already delivered is kept. It returns `null` when the session ended while it was
waiting; the caller then does nothing (the deploy button does not navigate to the deployment).
A WebSocket deletion received during the POST also takes precedence over its acknowledgement.
The UI keeps the deployment removed and asks the user to check history before retrying.

History hydration uses a per-request set of ids changed by websocket events, including deletions.
Those ids are skipped when the older HTTP page arrives; the sets are discarded on completion.
History pages are requested explicitly (50 rows, descending id cursor, optional service filter).
The store keeps a separate history id list and cursor so new events cannot shift the next page.
Events older than the loaded cursor update the cache without appearing across an unloaded gap;
those rows become visible when their history page is requested.
A refresh or service change increments a generation to invalidate the previous page request;
logout additionally resets paging state and invalidates every response through the session guard.
When replacing a filtered history page, the window retains intervening changes only for
deployments belonging to the requested service, so other services cannot reduce its paging capacity.

## Deployment Architecture

### Service Definition

Services are defined through JSON configuration files:

```json
{
    "name": "my-app",
    "description": "My Application",
    "deploy_script": "deploy.sh",
    "steps": [
        {"name": "prepare", "description": "Prepare environment"},
        {"name": "deploy", "description": "Deploy application"},
        {"name": "verify", "description": "Verify deployment"}
    ]
}
```

### Deployment Flow

```mermaid
sequenceDiagram
    participant User
    participant API
    participant MessageBus
    participant Handler
    participant Ansible
    participant Target
    participant WebSocket

    User->>API: POST /deployments
    API->>MessageBus: StartDeployment command
    MessageBus->>Handler: Handle command
    Handler->>Handler: Create deployment
    Handler->>WebSocket: DeploymentStarted event
    WebSocket->>User: Real-time update

    loop For each step
        Handler->>Ansible: Execute playbook
        Ansible->>Target: Run deployment script
        Target->>Ansible: Step result (JSON)
        Ansible->>Handler: Process result
        Handler->>Handler: Update step status
        Handler->>WebSocket: StepProcessed event
        WebSocket->>User: Step update
    end

    Handler->>Handler: Finalize deployment
    Handler->>WebSocket: DeploymentFinished event
    WebSocket->>User: Deployment complete
```

### Deployment Execution

Deployments are executed through configurable scripts:

1. **Script Configuration**: Services define their deployment script
2. **Step Definition**: Steps can be defined in `config.json` or extracted from Ansible playbooks
3. **Script Execution**: Deploy script runs with deployment context
4. **Progress Reporting**: Scripts print one JSON line per step result to stdout; the deploy task reports it to the API
5. **Status Updates**: Real-time updates sent via WebSocket

## Security Architecture

### Authentication & Authorization

#### Token Types
- **User Tokens**: JWT tokens for user authentication
- **Service Tokens**: Long-lived tokens for service-to-service communication
- **Deployment Tokens**: Short-lived tokens for deployment operations

#### Security Flow
```mermaid
graph LR
    U[User] -->|Login| AUTH[Auth Service]
    AUTH -->|JWT Token| U
    U -->|Bearer Token| API[API]
    API -->|Validate| AUTH
    API -->|Authorized| HANDLER[Handler]

    S[Service] -->|Service Token| API
    API -->|Validate Service| AUTH

    WS[WebSocket] -->|Token in First Message| WSMGR[WS Manager]
    WSMGR -->|Validate| AUTH
```

### Authentication & Deployment Security

- No SSH keys stored in the application
- Deployment scripts receive JWT tokens for API authentication
- No SSH agent is passed on: `SSH_AUTH_SOCK` does not reach the script
- Scripts use the SSH configuration of the user they run as (`SUDO_USER`)

## Testing Strategy

### Backend Testing

#### Test Pyramid
1. **Unit Tests**: Domain logic, pure functions
2. **Integration Tests**: Repository, database interactions
3. **E2E Tests**: API endpoints, full request cycle
4. **System Tests**: Complete deployment workflows

#### Test Infrastructure
```python
@pytest.fixture
async def uow():
    """Provide a test unit of work with in-memory repositories"""
    return InMemoryUnitOfWork()

@pytest.fixture
async def client(app):
    """Provide a test HTTP client"""
    async with AsyncClient(app=app) as client:
        yield client
```

### Frontend Testing

#### Component Testing
```javascript
describe('ServiceList', () => {
    it('displays services', async () => {
        const wrapper = mount(ServiceList, {
            props: { services: mockServices }
        })
        expect(wrapper.findAll('.service-item')).toHaveLength(3)
    })
})
```

#### Store Testing
```javascript
describe('DeploymentStore', () => {
    it('updates deployment status', () => {
        const store = useDeploymentStore()
        store.updateDeploymentStatus(deploymentId, 'completed')
        expect(store.currentDeployment.status).toBe('completed')
    })
})
```

## Performance Considerations

### Database Optimization
- One shared asyncpg engine per app lifetime; one unpooled connection per request or websocket (see Bootstrap resource ownership)
- Prepared statements for frequent queries
- Index optimization for common access patterns
- Query result caching where appropriate

### Async Processing
- Non-blocking I/O throughout the stack
- Concurrent request handling
- Background task processing
- WebSocket connection pooling

### Frontend Optimization
- Code splitting for lazy loading
- Component-level caching
- Virtual scrolling for large lists
- Optimistic UI updates

## Observability

### Metrics
- Deployment success/failure tracking in database
- Step execution status tracking
- WebSocket connection status for real-time updates

## Scalability Considerations

### Current Implementation
- Async I/O throughout the stack with FastAPI and asyncpg
- One shared engine without a connection pool, bounded by PostgreSQL `max_connections`
- WebSocket connection management
- Stateless API design allowing multiple instances

### Performance Features
- Non-blocking database operations
- Efficient query patterns with SQLAlchemy
- Async command and event processing
- Concurrent request handling

### Bootstrap resource ownership

FastAPI lifespan owns one SQLAlchemy engine and session factory. Each HTTP
request or websocket gets its own UOW, connection and session, closed at dependency
teardown. The engine uses `NullPool`: a websocket keeps its connection for its whole
lifetime, so a bounded shared pool would let open dashboards or idle unauthenticated
sockets block runner step reports and deployment starts. Concurrency is bounded by
PostgreSQL `max_connections`, as with the former engine-per-request setup. Only
lifespan shutdown disposes the engine, after draining the connection manager. Engine construction is lazy: startup neither checks connectivity nor
creates schema. Normal serving needs ordinary read/write permissions without
schema creation privileges.

Initialize the database explicitly before serving with the existing setup CLI:
`uv run python commands.py createuser` creates tables before creating the first
user. CLI/bootstrap callers retain a separate engine and their existing explicit
`create_db_and_tables` policy; successful CLI callers must close `bus.uow`.
Bootstrap closes internally allocated resources on connection, mapper, schema or
bus construction failure. A supplied UOW stays owned by its caller. Request
startup failure closes partial sessions/connections; lifespan startup failure
disposes its engine. Cleanup diagnostics are best effort. The initiating startup,
request or lifespan body error or cancellation propagates even if cleanup and
logging both fail. If disposal is the first failure, it propagates to the caller.

Fresh databases index `step (deployment_id, id)` and `deployment (service_id, id)`
for descending step pages and service-filtered deployment history. Global
deployment history continues to page by primary key. On an existing database, run
`uv run python commands.py upgrade-history-indexes` with the target `DATABASE_URL`
and schema privileges. The command can be run again safely. Schedule it during
a maintenance window because building an index can block writes to its table.
The serving process does not perform this upgrade.

A UOW exit always attempts rollback. If a handler, commit or cancellation is
already failing, an ordinary rollback failure is logged once as `uow_rollback_failed` with
only its exception category (at most 100 characters); the initiating exception
continues to the caller. With no initiating failure, the rollback error propagates.
Cancellation or process-exit signals raised during rollback propagate directly.
Request teardown still attempts session and connection closure. When the request
is already failing, a close failure produces a best-effort category diagnostic
and the original request error or cancellation propagates. CLI-owned UOWs also
dispose their engine. A UOW close attempts each owned resource once in session,
connection and engine order. It raises the first cleanup error or cancellation
and adds notes with the resource and exception categories of later failures.

### Step lifecycle and scroll ownership

A persisted step id identifies one lifecycle: pending → running → success/failure.
The client rejects regressions from terminal state and keeps deletion tombstones
until history eviction or session reset, across both WebSocket events and REST refreshes. A legitimate
rerun creates a fresh step id (possibly with the same name); ids are never reused.
Deletion events must agree with the deployment recorded by any cached step or tombstone.
An event rejected for ownership or lifecycle leaves any pending step refresh free
to apply the REST row. Accepted updates and deletions take precedence over in-flight
step inventories.
Scroll metadata retains only the five most recent steps observed running, including
their completions, so the fifth entry remains the scroll target. The deployment page
owns all step scrolling in one watcher that runs after rendering, so steps rendered
together cause at most one `scrollIntoView`. It scrolls only while "Follow the running
step" is checked; resuming scrolls to the target, or with fewer than five candidates
brings the newest step that is still running into view (`block: "nearest"`; between
steps it leaves the page as it is). Another deployment starts following again. Deletion removes
a candidate. Deployment completion from REST or WebSocket and WebSocket
deletion events retire this metadata for that retained history. Inactive histories
and their markers follow the retention budgets below.


### Step inventory paging

Step hydration reads descending id pages of 25 rows with an exclusive `before_id`
cursor. It stages and validates pages within the traversal budgets below before
publishing or removing cached rows;
a short/empty page sets `inventoryComplete[deploymentId]`. Failed, invalid or obsolete
traversals preserve the previous inventory and its completeness. The `fetching` counter
tracks refreshes in progress. Changing the deployment route or leaving its detail
view cancels that view's traversal, releases its fetch bookkeeping, and discards
unfinished pages. A detail refresh joins any in-flight WebSocket resync for the
same deployment. The resync keeps its own deadline and can still publish after
the detail refresh is cancelled or times out. Until an inventory is published,
the deadline expires, or the view cancels or loses ownership, the detail refresh
joins the newest resync it has not joined yet or traverses again itself. A failed
resync still reports the error to its owner, while the detail refresh can recover
by fetching the inventory under its own ownership. An inventory published by a
traversal that started after the detail refresh also completes it. A detail
refresh can join or retry only within the session that
started it. Eviction or session reset clears the retained inventory and its completeness. A deployment
detail with a complete retained inventory keeps showing its rows and live updates
during refresh and alongside a retry message if refresh fails. First loads still
show the loading placeholder. One event fence spans the whole traversal, so
intervening live updates/deletions win even when their row appears on a later page.
Terminal/deletion lifecycle guards also apply to subsequent completed REST traversals.
The API checks
deployment existence without loading its entire step collection.

### Deployment classification under the service lock

Deployment starts, direct service deletion and sync classify unfinished deployments
in ascending ID batches of at most 50. Each batch reads deployment starts, latest
activity and whether any step is pending or running. Deletion and sync stop after
the first active deployment and report its ID. A start that reaches the end without
a blocker reloads orphan candidates and their full step inventories while holding
their deployment locks. It rechecks every candidate before staging any orphan
finishes, so a step report received after classification can still block the start.

### Unit of work cleanup ownership

The SQLAlchemy UoW always attempts rollback after detaching rows, including when
`expunge_all` raises. A body error or cancellation remains primary; otherwise the
expunge error is primary. Ordinary cleanup failures while unwinding produce
best-effort diagnostics with bounded exception categories and no messages or
tracebacks. The initiating exception still propagates if the diagnostic sink
fails. Cancellation raised by rollback keeps the base UoW's existing
propagation semantics. Leaving a transaction
does not close caller-owned sessions, connections or engines: request/explicit close
owns those resources and can settle them after a failed unwind. Close attempts
session close, connection close and owned engine disposal once per connection
lifecycle, even when an earlier cleanup step raises. A later explicit connect
starts a fresh lifecycle. Shared engines are never disposed by a non-owning
request UoW.

Each step refresh has one 30-second deadline covering all pages, waits for resyncs,
and any repeated traversals. Each traversal stages at most 1,000 rows and 8 MiB of
cumulative response bytes as received (counted per streamed chunk before JSON
decoding, so whitespace or escapes cannot hide size). Oversize or timed-out
traversals abort their pending request and preserve the last good rows and their
completeness. A new user-initiated refresh starts a fresh deadline. Only a
complete inventory is published.

A history page reconciles membership in one set before publishing the updated
IDs. Accepted WebSocket updates and deletes take precedence over in-flight REST
history. Acknowledged starts protect cached rows against REST omissions. Events
refused by the retirement or lifecycle fence leave REST free to restore or
reconcile the row; a finish refused that way is kept (for the newest 100 such
deployments, until logout) and finishes the row when a history page, a start
acknowledgement or a later event admits it unfinished, and no page row reopens a deployment the store already has
finished. The cursor follows the server page even when a deletion hides
its last row. An authoritative omission evicts the cached deployment and its step
inventory, invalidating any step refresh for that inventory. An omitted row for
the open detail leaves the list but keeps its cached deployment and steps.

Browser history retains a window of at most 200 displayed deployments. At the limit, **Older runs** opens a window before the oldest displayed ID with the same service filter. Reconnect restores that window from its original cursor. Live events update cached records without adding rows to a historical window. **Latest runs** reloads the newest page. Up to 100 additional inactive deployment histories and 100 unpinned step
histories are retained. Active deployments, the history window and the open detail
are pinned. Leaving detail releases its pin. Inactive step histories exceeding
1,000 deleted-step markers or 1,000 steps are evicted as a unit, together
with completeness, scroll, finished markers and fetch generations.

Compact monotonic id fences ignore late events for evicted histories/absent old
steps. They can conservatively ignore an unseen old event: revisit/refresh to
fetch authoritative REST data. Reopening a detail with an evicted step history always traverses REST
again; an evicted history is never treated as complete. Session reset clears the
cache and its fences. Active/displayed histories retain their lifecycle markers
until unpinned; limits on inactive history do not interrupt a live deployment.
Step events for a known unfinished deployment bypass the eviction fence, even when its
first step arrives after an older history was evicted. Pruning and eviction use
incremental per-deployment step counts and tombstone indexes, and an inventory publish prunes once
after all rows instead of once per row.
Progress counts iterate the unsorted step index directly; detail ordering is unchanged.
