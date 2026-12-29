import { nextTick, ref } from "vue";
import { vi } from "vitest";
import { mount } from "@vue/test-utils";
import { initPinia } from "./conftest";
import SessionRenewal from "../src/components/SessionRenewal.vue";
import {
  RENEWAL_THROTTLED_MESSAGE,
  RENEWAL_WRONG_PASSWORD_MESSAGE,
  SESSION_EXPIRED_MESSAGE,
  useAuth,
} from "../src/stores/auth";
import { useServices } from "../src/stores/service";
import { useDeployments } from "../src/stores/deployment";
import { useWebsocketStore } from "../src/stores/websocket";
import { formatRemaining, MAX_TIMER_DELAY_MS, SESSION_WARNING_MS, tokenExpiry } from "../src/sessionExpiry";
import { RECONNECT_DELAYS_MS } from "../src/websocket";

vi.mock("vue-router", () => ({
  useRouter: () => ({ push: vi.fn(), currentRoute: { value: null } }),
}));

/** A websocket whose events are fired by the test. */
class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readyState = FakeWebSocket.CONNECTING;
  sent: string[] = [];
  closeCalls = 0;
  onopen: ((event: any) => void) | null = null;
  onclose: ((event: any) => void) | null = null;
  onmessage: ((event: any) => void) | null = null;

  constructor(public url: string) {
    FakeWebSocket.instances.push(this);
  }
  send(data: string) {
    this.sent.push(data);
  }
  close() {
    this.closeCalls++;
    this.readyState = FakeWebSocket.CLOSED;
  }
  open() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.({ target: this });
  }
  drop() {
    this.readyState = FakeWebSocket.CLOSED;
    return this.onclose?.({ target: this });
  }
  receive(data: object) {
    this.onmessage?.({ data: JSON.stringify(data) });
  }
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: any) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const base64url = (value: string) => btoa(value).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

/** An unsigned JWT-shaped token expiring at the given time (ms); the label tells tokens apart. */
function tokenUntil(expiresAtMs: number, label = "alice"): string {
  const header = base64url(JSON.stringify({ alg: "HS256", typ: "JWT" }));
  const payload = base64url(JSON.stringify({ user: label, type: "user", exp: Math.floor(expiresAtMs / 1000) }));
  return `${header}.${payload}.signature-${label}`;
}

const credentials = (token: string) => JSON.stringify({ access_token: token });

const apiService = { id: 1, name: "fastdeploy", data: {}, type: "service" };
const apiDeployment = {
  id: 7, service_id: 1, origin: "frontend", user: "alice",
  started: "2021-11-23T10:03:01.000000", finished: null, type: "deployment",
};

/** A login client answering POST /token from the given function. */
function tokenClient(answer: (options: any) => Promise<any>) {
  const calls: { body: string; options: any }[] = [];
  return {
    calls,
    client: {
      async post(_url: string, _data: unknown, options: any) {
        calls.push({ body: options.body, options });
        return answer(options);
      },
      options: { headers: {} },
    } as any,
  };
}

function httpError(status: number) {
  return Object.assign(new Error("refused"), { response: { status } });
}

async function login(token: string) {
  const auth = useAuth();
  auth.username = "alice";
  auth.password = "alice-password";
  auth.client = tokenClient(async () => ({ access_token: token })).client;
  await auth.login();
  await vi.advanceTimersByTimeAsync(0);
  return auth;
}

/** Logged in as alice with an authenticated websocket and some live data. */
async function aliceSession(token: string) {
  const auth = await login(token);
  const socket = FakeWebSocket.instances[0];
  socket.open();
  socket.receive({ type: "authentication", status: "success" });
  socket.receive(apiService);
  socket.receive(apiDeployment);
  return { auth, socket };
}

describe("tokenExpiry", () => {
  it("reads exp from the token payload in milliseconds", () => {
    expect(tokenExpiry(tokenUntil(1_700_000_000_000))).toBe(1_700_000_000_000);
  });

  it.each([
    ["no JWT", "alice-token"],
    ["undecodable payload", "a.%%%.c"],
    ["no exp", `a.${base64url(JSON.stringify({ user: "alice" }))}.c`],
    ["string exp", `a.${base64url(JSON.stringify({ exp: "1700000000" }))}.c`],
    ["payload not an object", `a.${base64url("17")}.c`],
  ])("returns null for %s", (_case, token) => {
    expect(tokenExpiry(token)).toBeNull();
  });

  it("formats the remaining time", () => {
    expect(formatRemaining(119_001)).toBe("2:00");
    expect(formatRemaining(61_000)).toBe("1:01");
    expect(formatRemaining(9_000)).toBe("0:09");
    expect(formatRemaining(-5_000)).toBe("0:00");
    expect(formatRemaining(3_723_000)).toBe("1:02:03");
  });
});

describe("Session renewal", () => {
  const realWebSocket = globalThis.WebSocket;
  let requests: string[] = [];

  beforeEach(() => {
    FakeWebSocket.instances = [];
    (globalThis as any).WebSocket = FakeWebSocket;
    requests = [];
    vi.stubGlobal("fetch", async (url: any, init: any = {}) => {
      const headers = new Headers(init.headers);
      requests.push(`${init.method} ${url} ${headers.get("Authorization")}`);
      return new Response("[]", { status: 200, headers: { "Content-Type": "application/json" } });
    });
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-10T08:00:00Z"));
    vi.spyOn(console, "warn").mockImplementation(() => {});
    initPinia();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    (globalThis as any).WebSocket = realWebSocket;
  });

  describe("expiry notice", () => {
    it("is announced two minutes before the token expires", async () => {
      const expiresAt = Date.now() + 10 * 60_000;
      const auth = await login(tokenUntil(expiresAt));

      expect(auth.expiresAt).toBe(expiresAt);
      expect(auth.expiresSoon).toBe(false);
      await vi.advanceTimersByTimeAsync(expiresAt - SESSION_WARNING_MS - Date.now() - 1);
      expect(auth.expiresSoon).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
      expect(auth.expiresSoon).toBe(true);
    });

    it("is announced at once for a token that expires within the warning time", async () => {
      const auth = await login(tokenUntil(Date.now() + 60_000));
      expect(auth.expiresSoon).toBe(true);
    });

    it("waits correctly beyond the longest setTimeout delay", async () => {
      const expiresAt = Date.now() + 365 * 24 * 3600_000;
      const auth = await login(tokenUntil(expiresAt));

      await vi.advanceTimersByTimeAsync(MAX_TIMER_DELAY_MS + 1000);
      expect(auth.expiresSoon).toBe(false);
      await vi.advanceTimersByTimeAsync(expiresAt - SESSION_WARNING_MS - Date.now());
      expect(auth.expiresSoon).toBe(true);
    });

    it("stays off for a token without a readable expiry", async () => {
      const auth = await login("alice-token");
      expect(auth.expiresAt).toBeNull();
      await vi.advanceTimersByTimeAsync(24 * 3600_000);
      expect(auth.expiresSoon).toBe(false);
    });

    it("is cleared by logout, together with its timer", async () => {
      const auth = await login(tokenUntil(Date.now() + 10 * 60_000));
      auth.renewPassword = "typed";
      auth.renewErrorMessage = "earlier error";

      auth.logout();
      await vi.advanceTimersByTimeAsync(20 * 60_000);

      expect(auth.expiresAt).toBeNull();
      expect(auth.expiresSoon).toBe(false);
      expect(auth.renewPassword).toBe("");
      expect(auth.renewErrorMessage).toBeNull();
    });

    it("of an earlier session does not fire in a new one", async () => {
      const auth = await login(tokenUntil(Date.now() + 5 * 60_000, "first"));
      auth.logout();
      await login(tokenUntil(Date.now() + 30 * 60_000, "second"));

      await vi.advanceTimersByTimeAsync(10 * 60_000);
      expect(auth.expiresSoon).toBe(false);
    });
  });

  describe("renewSession", () => {
    it("continues the session with the new token on the open websocket", async () => {
      const oldToken = tokenUntil(Date.now() + 3 * 60_000, "old");
      const { auth, socket } = await aliceSession(oldToken);
      await vi.advanceTimersByTimeAsync(60_000);
      expect(auth.expiresSoon).toBe(true);
      const sessionId = auth.sessionId;
      const newExpiry = Date.now() + 3 * 60_000;
      const newToken = tokenUntil(newExpiry, "new");
      const server = tokenClient(async () => ({ access_token: newToken }));
      auth.client = server.client;
      requests.length = 0;

      auth.renewPassword = "secret pw";
      await auth.renewSession();

      expect(server.calls).toHaveLength(1);
      expect(server.calls[0].body).toBe("grant_type=password&username=alice&password=secret+pw");
      expect("body" in server.calls[0].options).toBe(false);
      expect(auth.renewPassword).toBe("");
      expect(auth.renewErrorMessage).toBeNull();
      expect(auth.renewing).toBe(false);
      expect(auth.accessToken).toBe(newToken);
      expect(auth.sessionId).toBe(sessionId);
      expect(auth.expiresAt).toBe(newExpiry);
      expect(auth.expiresSoon).toBe(false);
      // the same connection gets the new token, no reconnect
      expect(FakeWebSocket.instances).toHaveLength(1);
      expect(socket.sent).toStrictEqual([credentials(oldToken), credentials(newToken)]);
      socket.receive({ type: "authentication", status: "success" });
      expect(useWebsocketStore().isOnline).toBe(true);
      // the live data stays and keeps arriving
      expect(Object.keys(useServices().services)).toStrictEqual(["1"]);
      socket.receive({ ...apiDeployment, id: 8 });
      expect(Object.keys(useDeployments().deployments)).toStrictEqual(["7", "8"]);
      // later requests carry the new token; a re-authentication is no reconnect, nothing is reloaded
      expect(requests).toStrictEqual([]);
      expect(useServices().client.options.headers.Authorization).toBe(`Bearer ${newToken}`);
      await useServices().fetchServices();
      expect(requests).toStrictEqual([`GET http://localhost:8000/services/ Bearer ${newToken}`]);
    });

    it("reconnects with the new token when the server closed at the old expiry first", async () => {
      // The server keeps a connection until exp + 5 s. A renewal whose frame
      // arrives after that finds the socket closed; the reconnect must not
      // use the old token, or the session ends after all.
      const oldExpiry = Date.now() + 2 * 60_000;
      const oldToken = tokenUntil(oldExpiry, "old");
      const { auth, socket } = await aliceSession(oldToken);
      const answer = deferred<{ access_token: string }>();
      auth.client = tokenClient(() => answer.promise).client;
      auth.renewPassword = "pw";
      const renewal = auth.renewSession();

      await vi.advanceTimersByTimeAsync(oldExpiry + 5_000 - Date.now());
      socket.receive({ type: "warning", detail: "Your session has expired." });
      const reconnecting = socket.drop();
      const newToken = tokenUntil(Date.now() + 30 * 60_000, "new");
      answer.resolve({ access_token: newToken });
      await renewal;
      await vi.advanceTimersByTimeAsync(1000);
      await reconnecting;

      expect(socket.sent).toStrictEqual([credentials(oldToken)]);
      const reconnect = FakeWebSocket.instances[1];
      reconnect.open();
      expect(reconnect.sent).toStrictEqual([credentials(newToken)]);
      reconnect.receive({ type: "authentication", status: "success" });
      expect(auth.isAuthenticated).toBe(true);
      expect(useWebsocketStore().isOnline).toBe(true);
      expect(useWebsocketStore().serverWarning).toBe("");
    });

    it("logs in again as the session's user, not as the login form's field", async () => {
      const { auth } = await aliceSession(tokenUntil(Date.now() + 60_000));
      const server = tokenClient(async () => ({ access_token: tokenUntil(Date.now() + 30 * 60_000, "new") }));
      auth.client = server.client;
      // e.g. back to the login page through the browser history
      auth.username = "mallory";
      auth.renewPassword = "pw";

      await auth.renewSession();

      expect(server.calls[0].body).toBe("grant_type=password&username=alice&password=pw");
      expect(auth.sessionUsername).toBe("alice");
      auth.logout();
      expect(auth.sessionUsername).toBe("");
    });

    it("reconnects with the new token when the server refuses the old one it replaced", async () => {
      // A reconnect sent the old token just before the renewal finished. The
      // server answers frames in order: it refuses the old token (and closes)
      // before it sees the new one. That refusal must not end the session.
      const oldToken = tokenUntil(Date.now() + 60_000, "old");
      const auth = await login(oldToken);
      const socket = FakeWebSocket.instances[0];
      socket.open();
      const newToken = tokenUntil(Date.now() + 30 * 60_000, "new");
      auth.client = tokenClient(async () => ({ access_token: newToken })).client;
      auth.renewPassword = "pw";
      await auth.renewSession();
      expect(socket.sent).toStrictEqual([credentials(oldToken), credentials(newToken)]);
      // this was the last reconnect the old token had left
      auth.websocketClient!.retryCount = RECONNECT_DELAYS_MS.length;

      socket.receive({ type: "authentication", status: "failure" });
      void socket.drop();
      await vi.advanceTimersByTimeAsync(1000);

      expect(auth.isAuthenticated).toBe(true);
      expect(auth.errorMessage).toBeNull();
      const reconnect = FakeWebSocket.instances[1];
      reconnect.open();
      expect(reconnect.sent).toStrictEqual([credentials(newToken)]);
      reconnect.receive({ type: "authentication", status: "success" });
      expect(useWebsocketStore().isOnline).toBe(true);
    });

    it("still ends the session when the server refuses the current token", async () => {
      const oldToken = tokenUntil(Date.now() + 60_000, "old");
      const { auth, socket } = await aliceSession(oldToken);
      const newToken = tokenUntil(Date.now() + 30 * 60_000, "new");
      auth.client = tokenClient(async () => ({ access_token: newToken })).client;
      auth.renewPassword = "pw";
      await auth.renewSession();

      socket.receive({ type: "authentication", status: "failure" });

      expect(auth.isAuthenticated).toBe(false);
      expect(auth.errorMessage).toBe(SESSION_EXPIRED_MESSAGE);
    });

    it("lets a connection that is still opening authenticate with the new token", async () => {
      const oldToken = tokenUntil(Date.now() + 60_000, "old");
      const auth = await login(oldToken);
      const socket = FakeWebSocket.instances[0];
      const newToken = tokenUntil(Date.now() + 30 * 60_000, "new");
      auth.client = tokenClient(async () => ({ access_token: newToken })).client;
      auth.renewPassword = "pw";

      await auth.renewSession();
      expect(socket.sent).toStrictEqual([]);
      socket.open();

      expect(socket.sent).toStrictEqual([credentials(newToken)]);
    });

    it.each([
      [401, RENEWAL_WRONG_PASSWORD_MESSAGE],
      [429, RENEWAL_THROTTLED_MESSAGE],
      [500, "Unknown error. Your session was not extended."],
    ])("keeps the session as it is when the server answers %s", async (status, message) => {
      const oldToken = tokenUntil(Date.now() + 60_000, "old");
      const { auth, socket } = await aliceSession(oldToken);
      const server = tokenClient(async () => { throw httpError(status); });
      auth.client = server.client;
      auth.renewPassword = "wrong";

      await auth.renewSession();

      expect(auth.renewErrorMessage).toBe(message);
      expect(auth.renewPassword).toBe("");
      expect("body" in server.calls[0].options).toBe(false);
      expect(auth.renewing).toBe(false);
      expect(auth.accessToken).toBe(oldToken);
      expect(auth.expiresSoon).toBe(true);
      expect(auth.errorMessage).toBeNull();
      expect(socket.sent).toStrictEqual([credentials(oldToken)]);
      expect(Object.keys(useServices().services)).toStrictEqual(["1"]);
    });

    it("explains a renewal that could not reach the server", async () => {
      const { auth } = await aliceSession(tokenUntil(Date.now() + 60_000));
      auth.client = tokenClient(async () => { throw new TypeError("Failed to fetch"); }).client;
      auth.renewPassword = "pw";

      await auth.renewSession();

      expect(auth.renewErrorMessage).toBe("Failed to fetch");
      expect(auth.isAuthenticated).toBe(true);
    });

    it("asks for the password before sending anything", async () => {
      const { auth } = await aliceSession(tokenUntil(Date.now() + 60_000));
      const server = tokenClient(async () => ({ access_token: "unused" }));
      auth.client = server.client;

      await auth.renewSession();

      expect(server.calls).toHaveLength(0);
      expect(auth.renewErrorMessage).toBe("Please enter your password");
    });

    it("sends one request at a time", async () => {
      const { auth } = await aliceSession(tokenUntil(Date.now() + 60_000));
      const answer = deferred<{ access_token: string }>();
      const server = tokenClient(() => answer.promise);
      auth.client = server.client;
      auth.renewPassword = "pw";
      const first = auth.renewSession();
      auth.renewPassword = "pw";

      await auth.renewSession();
      answer.resolve({ access_token: tokenUntil(Date.now() + 30 * 60_000, "new") });
      await first;

      expect(server.calls).toHaveLength(1);
    });

    it("drops an answer that arrives after logout", async () => {
      const { auth, socket } = await aliceSession(tokenUntil(Date.now() + 60_000));
      const answer = deferred<{ access_token: string }>();
      auth.client = tokenClient(() => answer.promise).client;
      auth.renewPassword = "pw";
      const renewal = auth.renewSession();

      auth.logout();
      answer.resolve({ access_token: tokenUntil(Date.now() + 30 * 60_000, "new") });
      await renewal;

      expect(auth.accessToken).toBeNull();
      expect(auth.expiresAt).toBeNull();
      expect(auth.renewing).toBe(false);
      expect(socket.sent).toHaveLength(1);
    });

    it("leaves the expiry path unchanged when the session is not extended", async () => {
      const expiresAt = Date.now() + 2 * 60_000;
      const { auth, socket } = await aliceSession(tokenUntil(expiresAt, "old"));
      const push = vi.fn();
      auth.router = { push, currentRoute: ref({ fullPath: "/deployments/7" }) };

      await vi.advanceTimersByTimeAsync(expiresAt + 5_000 - Date.now());
      socket.receive({ type: "warning", detail: "Your session has expired." });
      void socket.drop();
      await vi.advanceTimersByTimeAsync(1000);
      const reconnect = FakeWebSocket.instances[1];
      reconnect.open();
      reconnect.receive({ type: "authentication", status: "failure" });

      expect(auth.isAuthenticated).toBe(false);
      expect(auth.errorMessage).toBe(SESSION_EXPIRED_MESSAGE);
      expect(push).toHaveBeenCalledWith({ name: "login", query: { redirect: "/deployments/7" } });
      expect(auth.expiresSoon).toBe(false);
    });
  });

  describe("SessionRenewal bar", () => {
    it("shows the remaining time and extends the session from the password field", async () => {
      const { auth } = await aliceSession(tokenUntil(Date.now() + 90_000, "old"));
      const newToken = tokenUntil(Date.now() + 30 * 60_000, "new");
      const server = tokenClient(async () => ({ access_token: newToken }));
      auth.client = server.client;
      const bar = mount(SessionRenewal);

      expect(bar.get('[role="timer"]').text()).toBe("1:30");
      await vi.advanceTimersByTimeAsync(1000);
      expect(bar.get('[role="timer"]').text()).toBe("1:29");
      await bar.get('input[type="password"]').setValue("pw");
      await bar.get("form").trigger("submit");
      await vi.advanceTimersByTimeAsync(0);

      expect(server.calls[0].body).toBe("grant_type=password&username=alice&password=pw");
      expect(auth.accessToken).toBe(newToken);
      expect(auth.expiresSoon).toBe(false);
      bar.unmount();
    });

    it("locks the password field while the request is pending", async () => {
      const { auth } = await aliceSession(tokenUntil(Date.now() + 90_000));
      const answer = deferred<{ access_token: string }>();
      auth.client = tokenClient(() => answer.promise).client;
      const bar = mount(SessionRenewal);
      const field = bar.get('input[type="password"]');

      await field.setValue("pw");
      await bar.get("form").trigger("submit");
      await nextTick();
      expect(field.attributes("disabled")).toBeDefined();
      expect(bar.get("button").attributes("disabled")).toBeDefined();
      // whatever might still reach the store meanwhile is gone after the renewal
      auth.renewPassword = "typed late";
      answer.resolve({ access_token: tokenUntil(Date.now() + 30 * 60_000, "new") });
      await vi.advanceTimersByTimeAsync(0);

      expect(auth.renewPassword).toBe("");
      expect(auth.expiresSoon).toBe(false);
      bar.unmount();
    });

    it("shows a renewal error as an alert", async () => {
      const { auth } = await aliceSession(tokenUntil(Date.now() + 90_000));
      auth.client = tokenClient(async () => { throw httpError(401); }).client;
      const bar = mount(SessionRenewal);

      await bar.get('input[type="password"]').setValue("wrong");
      await bar.get("form").trigger("submit");
      await vi.advanceTimersByTimeAsync(0);
      await nextTick();

      expect(bar.get('[role="alert"]').text()).toBe(RENEWAL_WRONG_PASSWORD_MESSAGE);
      expect((bar.get('input[type="password"]').element as HTMLInputElement).value).toBe("");
      bar.unmount();
    });

    it("says when the session has already ended", async () => {
      const expiresAt = Date.now() + 30_000;
      await aliceSession(tokenUntil(expiresAt));
      const bar = mount(SessionRenewal);

      await vi.advanceTimersByTimeAsync(31_000);

      expect(bar.text()).toContain("Your session has ended.");
      bar.unmount();
    });
  });
});
