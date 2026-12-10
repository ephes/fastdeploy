import type { RouteLocationNormalized, RouteLocationRaw, Router } from "vue-router";

const MAX_REDIRECT_LENGTH = 2048;
const PROBE_ORIGIN = "http://fastdeploy.invalid";

/**
 * Return value as an in-app path to come back to after login, or null.
 *
 * Only same-origin absolute paths are accepted: no scheme, no host, no
 * protocol-relative `//host`, no backslashes (browsers read them as
 * slashes) and no control characters. The login page itself is refused,
 * it would only lead back to the form.
 */
export function internalRedirect(value: unknown): string | null {
  if (typeof value !== "string" || value.length > MAX_REDIRECT_LENGTH) return null;
  if (!value.startsWith("/") || value.startsWith("//")) return null;
  if (/[\\\u0000-\u001f\u007f]/.test(value)) return null;
  let url: URL;
  try {
    url = new URL(value, PROBE_ORIGIN);
  } catch {
    return null;
  }
  if (url.origin !== PROBE_ORIGIN) return null;
  if (url.pathname === "/login" || url.pathname.startsWith("/login/")) return null;
  return value;
}

/**
 * The login route, remembering where to go back to when that is worth it.
 */
export function loginLocation(returnTo?: string | null): RouteLocationRaw {
  const redirect = internalRedirect(returnTo);
  if (redirect === null || redirect === "/") return { name: "login" };
  return { name: "login", query: { redirect } };
}

/**
 * The target after a successful login: the `redirect` query parameter
 * when it is an internal path the router knows, otherwise the start page.
 */
export function afterLoginTarget(router: Router, redirectParameter: unknown): string {
  const redirect = internalRedirect(redirectParameter);
  if (redirect === null) return "/";
  try {
    const resolved = router.resolve(redirect);
    if (resolved.matched.length === 0 || resolved.name === "login") return "/";
  } catch {
    return "/";
  }
  return redirect;
}

/**
 * Navigation guard: every page but the login page needs a session.
 * A requested page of the web interface is kept as `redirect`, so the
 * login can return to it; an unmatched location (such as the entry
 * document `/static/index.html`) is not.
 */
export function requireLogin(to: RouteLocationNormalized, isAuthenticated: boolean): true | RouteLocationRaw {
  if (isAuthenticated || to.name === "login") return true;
  return loginLocation(to.matched.length > 0 ? to.fullPath : null);
}
