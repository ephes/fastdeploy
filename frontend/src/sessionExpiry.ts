/** How long before the access token expires the interface offers to extend the session. */
export const SESSION_WARNING_MS = 120_000;

/** Longest delay setTimeout keeps; a longer one would fire at once. */
export const MAX_TIMER_DELAY_MS = 2_147_483_647;

/**
 * The expiry of an access token in milliseconds since the epoch, read
 * from the `exp` claim of the JWT payload; null when the token has no
 * readable numeric `exp`. The signature is not checked: the value only
 * times a notice, the server decides about every request itself.
 *
 * The time is the server's, compared with the browser clock. A clock
 * that is off moves the notice by the same amount.
 */
export function tokenExpiry(token: string): number | null {
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  try {
    const base64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = base64 + "=".repeat((4 - (base64.length % 4)) % 4);
    const payload: unknown = JSON.parse(atob(padded));
    if (typeof payload !== "object" || payload === null) return null;
    const exp = (payload as { exp?: unknown }).exp;
    if (typeof exp !== "number" || !Number.isFinite(exp)) return null;
    return exp * 1000;
  } catch {
    return null;
  }
}

/** Remaining time as m:ss (or h:mm:ss), never negative. */
export function formatRemaining(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = String(total % 60).padStart(2, "0");
  return hours > 0 ? `${hours}:${String(minutes).padStart(2, "0")}:${seconds}` : `${minutes}:${seconds}`;
}
