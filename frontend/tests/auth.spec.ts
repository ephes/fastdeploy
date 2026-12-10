import { vi } from "vitest";
import { initPinia } from "./conftest";
import { useAuth } from "../src/stores/auth";
import { useSettings } from "../src/stores/config";

describe("Auth Store Actions", () => {
  beforeEach(() => {
    initPinia();
  });

  it("returns early if username or password are not set", async () => {
    const authStore = useAuth();
    authStore.username = "user";
    authStore.password = "";
    expect(authStore.errorMessage).toBe(null);
    await authStore.login();
    expect(authStore.errorMessage).toBe("Please enter a username and password");
  });

  it("calls login with error", async () => {
    const authStore = useAuth();
    authStore.username = "user";
    authStore.password = "password";
    authStore.client = {
      async post<T = unknown>(): Promise<T> {
        return new Promise<any>(() => {
          throw Error("Incorrect username or password")
        });
      },
      options: {headers: {}},
    } as any;
    expect(authStore.errorMessage).toBe(null);
    await authStore.login();
    expect(authStore.errorMessage).toBe("Incorrect username or password");
  });

  it("tells the user when the login is throttled", async () => {
    const authStore = useAuth();
    authStore.username = "user";
    authStore.password = "password";
    authStore.client = {
      async post<T = unknown>(): Promise<T> {
        return new Promise<any>(() => {
          const error: any = Error("Too Many Requests");
          error.response = { status: 429 };
          throw error;
        });
      },
      options: {headers: {}},
    } as any;
    await authStore.login();
    expect(authStore.errorMessage).toBe("Too many failed login attempts, try again later");
  });

  it("calls login successfully", async () => {
    const authStore = useAuth();
    authStore.username = "user";
    authStore.password = "password";
    authStore.client = {
      async post<T = unknown>(): Promise<T> {
        return new Promise<any>((resolve, reject) => {
          resolve({access_token: "access_token"});
        });
      },
      options: {headers: {}},
    } as any;
    authStore.onLoginSuccess = vi.fn();  // mock onLoginSuccess action
    expect(authStore.isAuthenticated).toBe(false);
    await authStore.login();
    expect(authStore.isAuthenticated).toBe(true);
  });

});

describe("Administrator flag", () => {
  beforeEach(() => {
    initPinia();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function answer(body: string, status = 200) {
    const fetch = vi.fn(async () => new Response(body, { status, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetch);
    return fetch;
  }

  function loggedIn() {
    const auth = useAuth();
    auth.accessToken = "token";
    auth.authenticatedApi = useSettings().api;
    return auth;
  }

  it.each([
    ['{"id": 1, "name": "alice", "is_admin": true}', true],
    ['{"id": 1, "name": "alice", "is_admin": false}', false],
    ['{"id": 1, "name": "alice"}', null],
    ['{"id": 1, "name": "alice", "is_admin": "yes"}', null],
  ])("reads the flag from GET /users/me (%s)", async (body, expected) => {
    const auth = loggedIn();
    const fetch = answer(body);
    await auth.fetchCurrentUser();
    expect(String((fetch.mock.calls[0] as any[])[0])).toMatch(/\/users\/me$/);
    expect(auth.isAdmin).toBe(expected);
  });

  it("leaves the flag unknown when the request fails", async () => {
    const auth = loggedIn();
    answer('{"detail": "nope"}', 500);
    await auth.fetchCurrentUser();
    expect(auth.isAdmin).toBe(null);
  });

  it("forgets the flag at logout and drops an answer that arrives after it", async () => {
    const auth = loggedIn();
    answer('{"id": 1, "name": "alice", "is_admin": true}');
    await auth.fetchCurrentUser();
    expect(auth.isAdmin).toBe(true);

    let release!: (response: Response) => void;
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(resolve => { release = resolve; })));
    const pending = auth.fetchCurrentUser();
    auth.endSession();
    expect(auth.isAdmin).toBe(null);
    release(new Response('{"id": 1, "name": "alice", "is_admin": true}', { status: 200, headers: { "Content-Type": "application/json" } }));
    await pending;
    expect(auth.isAdmin).toBe(null);
  });
});
