import { computed, markRaw, reactive, toRefs, unref, watch } from "vue";
import { createWebsocketClient } from "../websocket";
import { defineStore, acceptHMRUpdate, getActivePinia } from "pinia";
import { WebsocketClient } from "../typings";

import { getClientWithoutAuth, getClient } from "./httpClient";
import { adminFlag } from "../restAdmission";
import { useSteps } from "./step";
import { useSettings } from "./config";
import { useServices } from "./service";
import { useDeployments } from "./deployment";
import { useWebsocketStore } from "./websocket";
import { loginLocation } from "../navigation";
import { MAX_TIMER_DELAY_MS, SESSION_WARNING_MS, tokenExpiry } from "../sessionExpiry";

export const SESSION_EXPIRED_MESSAGE = "Your session has expired. Please log in again.";
export const RENEWAL_WRONG_PASSWORD_MESSAGE = "Wrong password. Your session was not extended.";
export const RENEWAL_THROTTLED_MESSAGE = "Too many failed login attempts. Try again later; your session was not extended.";

/** The form body of a password login at `POST /token`. */
function passwordGrant(username: string, password: string): string {
  return "grant_type=password&" + new URLSearchParams({ username, password }).toString();
}

export const useAuth = defineStore("auth", () => {
  const pinia = getActivePinia();
  const settings = useSettings(pinia);
  const createLoginClient = () => {
    const api = settings.api;
    return getClientWithoutAuth(api, () => settings.api === api);
  };
  const initialState = () => {
    return {
      accessToken: null as string | null,
      authenticatedApi: null as string | null,
      username: "" as string,
      /**
       * Whether the logged in user is an administrator, from
       * `GET /users/me`; null while unknown. Only a hint for the
       * interface: the server checks every admin-only request itself.
       */
      isAdmin: null as boolean | null,
      password: "" as string,
      errorMessage: null as string | null,
      client: createLoginClient(),
      router: null as any,
      /**
       * Counts login sessions: incremented whenever one ends or a new
       * one begins. Requests remember it (see rememberSession) and drop
       * their response if it changed while they were waiting.
       */
      sessionId: 0 as number,
      loginAttemptId: 0 as number,
      /**
       * The websocket client of the current session, kept to be able
       * to dispose it on logout.
       */
      websocketClient: null as WebsocketClient | null,
      /**
       * When the access token expires (ms since the epoch, from its
       * `exp` claim); null without a session or a readable claim.
       */
      expiresAt: null as number | null,
      /** Set shortly before expiresAt: the interface offers to extend the session. */
      expiresSoon: false as boolean,
      /**
       * The user the session's token belongs to: the name sent with the
       * successful login. Extending the session logs in as this user, never
       * as whatever the login form's field holds now.
       */
      sessionUsername: "" as string,
      /** The password typed to extend the session, kept only until it is sent. */
      renewPassword: "" as string,
      renewErrorMessage: null as string | null,
      /** An extension request is waiting for the server. */
      renewing: false as boolean,
    };
  };
  const state = reactive(initialState());
  const isAuthenticated = computed(() => !!state.accessToken);
  let expiryTimer: ReturnType<typeof setTimeout> | undefined;

  function clearExpiryTimer(): void {
    clearTimeout(expiryTimer);
    expiryTimer = undefined;
  }

  /**
   * Read the expiry of the current access token and set expiresSoon
   * SESSION_WARNING_MS before it. Replaces any timer of an earlier
   * token. Delays beyond what setTimeout keeps are waited in steps.
   */
  function scheduleExpiryWarning(): void {
    clearExpiryTimer();
    state.expiresSoon = false;
    state.expiresAt = state.accessToken ? tokenExpiry(state.accessToken) : null;
    const expiresAt = state.expiresAt;
    if (expiresAt === null) return;
    const check = () => {
      expiryTimer = undefined;
      const delay = expiresAt - SESSION_WARNING_MS - Date.now();
      if (delay <= 0) {
        state.expiresSoon = true;
      } else {
        expiryTimer = setTimeout(check, Math.min(delay, MAX_TIMER_DELAY_MS));
      }
    };
    check();
  }

  // The store's effect scope owns this watcher, including after recreation
  // from retained state. A destination change retires pending logins too.
  watch(
    [() => settings.api, () => settings.websocket],
    () => useAuth(pinia).endSession(),
    { flush: "sync" },
  );

  const actions = {
    $reset(): void {
      const auth = useAuth(pinia);
      auth.$patch(state => {
        auth.endSession();
        state.username = "";
        state.errorMessage = null;
        state.router = null;
      });
    },
    /**
     * Support for hot module reloading.
     * @param meta
     */
    useHMRUpdate(meta: any) {
      if (meta.hot) {
        meta.hot.accept(acceptHMRUpdate(useAuth, meta.hot));
      }
    },
    /**
     * Create the websocket client and try to authenticate the
     * websocket connection.
     */
    async initWebsocketClient() {
      if (state.websocketClient) {
        state.websocketClient.dispose();
      }
      const websocketClient = markRaw(createWebsocketClient());
      state.websocketClient = websocketClient;
      if (state.accessToken) {
        websocketClient.initWebsocketConnection(
          settings.websocket,
          state.accessToken
        );
      }

      // register store hooks for websocket events
      const stores = [useSteps(pinia), useServices(pinia), useDeployments(pinia)];
      for (const store of stores) {
        websocketClient.registerStore(store);
      }
    },
    /**
     * After successful authentication, set the http clients
     * of the stores to the authenticated client.
     */
    async setAuthenticatedClients() {
      const stores = [useSteps(pinia), useServices(pinia), useDeployments(pinia)];
      const authenticatedClient = getClient();
      for (const store of stores) {
        store.client = authenticatedClient;
      }
    },
    /**
     * Functions that have to be called after successful authentication
     */
    async onLoginSuccess(): Promise<void> {
      const auth = useAuth(pinia);
      const sessionId = state.sessionId;
      const isCurrent = () => state.sessionId === sessionId;
      await auth.initWebsocketClient();
      if (!isCurrent()) return;
      await auth.setAuthenticatedClients();
      if (!isCurrent()) return;
      const serviceStore = useServices(pinia);
      serviceStore.fetchServices();
      if (isCurrent()) serviceStore.fetchServiceNames();
      if (isCurrent()) auth.fetchCurrentUser();
    },
    /**
     * Ask the server whether the logged in user is an administrator.
     * A failed request or an older server without the field leaves
     * isAdmin unknown (null): the interface then offers every action
     * and the server decides.
     */
    async fetchCurrentUser(): Promise<void> {
      const sessionId = state.sessionId;
      const api = settings.api;
      const isCurrent = () => state.sessionId === sessionId && settings.api === api;
      try {
        const user = await getClient().get<unknown>("users/me");
        if (isCurrent()) state.isAdmin = adminFlag(user);
      } catch {
        // unknown stays unknown
      }
    },
    /**
     * Logs in the user with the given credentials. Need to use
     * form encoded body to post to token endpoint. The mande wrapper
     * is not really helpful here, so we set the body manually.
     *
     * Dunno how to get the detail error message from the response on
     * 401, so we just show a generic message.
     */
    async login() {
      const attemptId = ++state.loginAttemptId;
      const api = settings.api;
      state.errorMessage = null;
      if (!state.username || !state.password) {
        state.errorMessage = "Please enter a username and password";
        return;
      }
      const username = state.username;
      const body = passwordGrant(username, state.password);
      const client = state.client;
      const options: any = {
        body,
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
      };
      await client
        .post<{ access_token: string }>("/token", undefined, options)
        .then((response) => {
          if (state.loginAttemptId !== attemptId || settings.api !== api) {
            // a logout or another login happened meanwhile: this
            // response belongs to an attempt that is over
            return;
          }
          // whatever a previous session left behind goes first
          useAuth(pinia).endSession();
          state.authenticatedApi = api;
          state.sessionUsername = username;
          state.accessToken = response.access_token;
          scheduleExpiryWarning();
          if (isAuthenticated.value) {
            useAuth(pinia).onLoginSuccess();
          }
        })
        .catch((err) => {
          if (state.loginAttemptId !== attemptId || settings.api !== api) {
            return;
          }
          if (err.response === undefined) {
            state.errorMessage = err.message;
          } else if (err.response.status === 401) {
            state.errorMessage = "Invalid username or password";
          } else if (err.response.status === 429) {
            state.errorMessage = "Too many failed login attempts, try again later";
          } else {
            state.errorMessage = "Unknown error";
          }
        })
        .finally(() => {
          // the request body holds the password
          delete options["body"];
        });
    },
    /**
     * Extend the current session before it expires: log in again with
     * the user's password and continue with the new access token. The
     * session itself goes on: the page, the stores and the websocket
     * connection stay; the http clients and the websocket get the new
     * token, the websocket on its open connection. A wrong password or
     * a throttled login leaves the session as it is, with a message.
     * Nothing is stored beyond the token in memory: no refresh token,
     * no web storage.
     */
    async renewSession(): Promise<void> {
      if (!state.accessToken || !state.sessionUsername || state.renewing) return;
      const sessionId = state.sessionId;
      const api = settings.api;
      const isCurrent = () => state.sessionId === sessionId && settings.api === api;
      state.renewErrorMessage = null;
      if (!state.renewPassword) {
        state.renewErrorMessage = "Please enter your password";
        return;
      }
      const options: any = {
        body: passwordGrant(state.sessionUsername, state.renewPassword),
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
      };
      state.renewPassword = "";
      state.renewing = true;
      try {
        const response = await state.client.post<{ access_token: string }>("/token", undefined, options);
        // a logout or a new session meanwhile: this answer belongs to nobody
        if (!isCurrent()) return;
        const token: unknown = response?.access_token;
        if (typeof token !== "string" || !token) {
          state.renewErrorMessage = "Unknown error. Your session was not extended.";
          return;
        }
        state.accessToken = token;
        state.renewPassword = "";
        scheduleExpiryWarning();
        await useAuth(pinia).setAuthenticatedClients();
        if (isCurrent()) state.websocketClient?.reauthenticate(token);
      } catch (err: any) {
        if (!isCurrent()) return;
        if (err?.response === undefined) {
          state.renewErrorMessage = err?.message || "Unknown error. Your session was not extended.";
        } else if (err.response.status === 401) {
          state.renewErrorMessage = RENEWAL_WRONG_PASSWORD_MESSAGE;
        } else if (err.response.status === 429) {
          state.renewErrorMessage = RENEWAL_THROTTLED_MESSAGE;
        } else {
          state.renewErrorMessage = "Unknown error. Your session was not extended.";
        }
      } finally {
        // the request body holds the password
        delete options["body"];
        if (isCurrent()) state.renewing = false;
      }
    },
    /**
     * End the current login session and everything that could still
     * act or speak for it:
     *
     * - the access token and the passwords are forgotten, the expiry
     *   notice and its timer go with them,
     * - the websocket client is disposed (no reconnect with the old token),
     * - the stores are reset, which also replaces their http clients
     *   by ones without Authorization header,
     * - requests still in flight will find a different sessionId and
     *   drop their response.
     */
    endSession(): void {
      state.loginAttemptId++;
      state.sessionId++;
      state.accessToken = null;
      state.authenticatedApi = null;
      state.isAdmin = null;
      state.password = "";
      clearExpiryTimer();
      state.sessionUsername = "";
      state.expiresAt = null;
      state.expiresSoon = false;
      state.renewPassword = "";
      state.renewErrorMessage = null;
      state.renewing = false;
      if (state.websocketClient) {
        state.websocketClient.dispose();
        state.websocketClient = null;
      }
      state.client = createLoginClient();
      const stores = [useSteps(pinia), useServices(pinia), useDeployments(pinia), useWebsocketStore(pinia)];
      for (const store of stores) {
        store.$reset();
      }
    },
    /**
     * Log out: end the session and go to the login page.
     *
     * With `expired`, the server ended the session (the websocket
     * authentication was refused): the login page explains that, and
     * logging in again returns to the page the user was on.
     */
    logout(options: { expired?: boolean } = {}) {
      const router = state.router;
      // The reactive state unwraps the router's currentRoute ref; unref covers both shapes.
      const returnTo: unknown = options.expired ? unref(router?.currentRoute)?.fullPath : undefined;
      useAuth(pinia).endSession();
      state.errorMessage = options.expired ? SESSION_EXPIRED_MESSAGE : null;
      if (router) {
        router.push(options.expired ? loginLocation(typeof returnTo === "string" ? returnTo : null) : "/login");
      }
    },
  };
  return { ...toRefs(state), isAuthenticated, ...actions };
});
