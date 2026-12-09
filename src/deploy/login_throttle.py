"""
Limit failed logins on ``POST /token``.

Attempts are counted per (user name, client address) and per client address
inside a fixed window. IPv6 clients are counted by their /64 prefix (one
host usually holds the whole prefix and can pick any address in it); IPv4
clients, including IPv4-mapped IPv6 addresses, by their single address. An attempt is counted when it begins, before the
password is checked, and taken back when the login succeeds, so requests sent
in parallel cannot exceed the limit while their password checks are still
running. The window for a failed attempt starts when its failure is recorded.
State lives in this process, which matches the single API process.
"""

import ipaddress
import math
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

from .config import settings

MAX_TRACKED_KEYS = 20_000
PRUNE_KEYS_PER_ATTEMPT = 4
MAX_USERNAME_LENGTH = 256

Key = tuple[str, ...]
IPV6_CLIENT_PREFIX = 64


def client_key(address: str) -> str:
    """The part of a client address one budget is kept for."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        # Not an IP address (test clients, a missing peer): keep it as it is.
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network((ip, IPV6_CLIENT_PREFIX), strict=False))
    return str(ip)


@dataclass(eq=False)
class Attempt:
    """
    One login attempt. It counts from the moment it begins. For a recorded
    failure, ``stamp`` is the time of settlement.
    """

    stamp: float
    pair_key: Key
    address_key: Key
    pending: bool = True


class LoginThrottle:
    def __init__(
        self,
        *,
        limit: int | None = None,
        address_limit: int | None = None,
        window_seconds: float | None = None,
        max_tracked_keys: int = MAX_TRACKED_KEYS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        # None: read the setting on every call, so the configuration stays the single source
        self._limit = limit
        self._address_limit = address_limit
        self._window_seconds = window_seconds
        self.max_tracked_keys = max_tracked_keys
        self.clock = clock
        self._attempts: OrderedDict[Key, list[Attempt]] = OrderedDict()
        # Only keys with no pending owners may be evicted. One entry per key,
        # ordered by when it last became eligible (no stale heap records).
        self._evictable: OrderedDict[Key, None] = OrderedDict()

    @property
    def limit(self) -> int:
        return settings.login_failure_limit if self._limit is None else self._limit

    @property
    def address_limit(self) -> int:
        return settings.login_address_failure_limit if self._address_limit is None else self._address_limit

    @property
    def window_seconds(self) -> float:
        return settings.login_failure_window_seconds if self._window_seconds is None else self._window_seconds

    @property
    def enabled(self) -> bool:
        return self.limit > 0

    @staticmethod
    def _keys(username: str, address: str) -> tuple[Key, Key]:
        name = username[:MAX_USERNAME_LENGTH].casefold()
        client = client_key(address)
        return ("pair", name, client), ("address", client)

    def _store(self, key: Key, attempts: list[Attempt]) -> None:
        if attempts:
            self._attempts[key] = attempts
        else:
            self._attempts.pop(key, None)
        if attempts and not any(a.pending for a in attempts):
            self._evictable.setdefault(key, None)
        else:
            self._evictable.pop(key, None)

    def _recent(self, key: Key, now: float) -> list[Attempt]:
        cutoff = now - self.window_seconds
        recent = [attempt for attempt in self._attempts.get(key, []) if attempt.pending or attempt.stamp > cutoff]
        self._store(key, recent)
        return recent

    def _evict_overflow(self) -> None:
        # A begin/settlement can add at most two new/eligible keys. Pending
        # owners may exceed the cap, but never force a scan for an evictable key.
        for _ in range(min(2, max(0, len(self._attempts) - self.max_tracked_keys))):
            if not self._evictable:
                break
            key, _ = self._evictable.popitem(last=False)
            self._attempts.pop(key, None)

    def _prune(self, now: float) -> None:
        # Rotate a fixed number of histories, including below the cap, so idle
        # expired keys eventually retire without copying/scanning the table.
        for _ in range(min(PRUNE_KEYS_PER_ATTEMPT, len(self._attempts))):
            key = next(iter(self._attempts))
            self._attempts.move_to_end(key)
            self._recent(key, now)
        self._evict_overflow()

    def retry_after(self, username: str, address: str) -> int | None:
        """
        Seconds until another attempt is allowed, or None if one is allowed now.
        """
        if not self.enabled:
            return None
        now = self.clock()
        waits: list[float] = []
        for key, limit in zip(self._keys(username, address), (self.limit, self.address_limit), strict=True):
            recent = self._recent(key, now)
            if limit > 0 and len(recent) >= limit:
                # allowed again when enough of the oldest counted attempts left the window
                # Pending work has no known completion deadline; ask the client
                # to retry in one second when it alone occupies the allowance.
                completed = sorted(a.stamp + self.window_seconds - now for a in recent if not a.pending)
                releases_needed = len(recent) - limit + 1
                waits.append(completed[releases_needed - 1] if len(completed) >= releases_needed else 1)
        if not waits:
            return None
        return max(1, math.ceil(max(waits)))

    def begin_attempt(self, username: str, address: str) -> Attempt | None:
        """
        Count an attempt before its password check starts. The result has to
        be passed to ``record_failure`` or ``record_success`` afterwards.
        Returns None while the throttle is turned off.
        """
        if not self.enabled:
            return None
        now = self.clock()
        pair_key, address_key = self._keys(username, address)
        attempt = Attempt(stamp=now, pair_key=pair_key, address_key=address_key)
        for key, limit in ((pair_key, self.limit), (address_key, self.address_limit)):
            recent = self._recent(key, now)
            recent.append(attempt)
            # Bound completed history without dropping any pending owner.
            pending = [a for a in recent if a.pending]
            completed = sorted((a for a in recent if not a.pending), key=lambda a: a.stamp)
            self._store(key, completed[-max(limit, 1) :] + pending)
        self._prune(now)
        return attempt

    def record_failure(self, attempt: Attempt | None) -> None:
        """Keep a failed attempt counted for a full window from settlement."""
        if attempt is not None and attempt.pending:
            attempt.stamp = self.clock()
            attempt.pending = False
            for key in (attempt.pair_key, attempt.address_key):
                self._store(key, self._attempts.get(key, []))
            self._evict_overflow()

    def discard_attempt(self, attempt: Attempt | None) -> None:
        """Backend failure: remove only this attempt, preserving earlier failures."""
        if attempt is not None:
            attempt.pending = False
            for key in (attempt.pair_key, attempt.address_key):
                self._store(key, [other for other in self._attempts.get(key, []) if other is not attempt])
            self._evict_overflow()

    def record_success(self, attempt: Attempt | None) -> None:
        """
        This attempt logged in: take exactly this attempt back and forget the
        finished failures of its user name from its address. Attempts of the
        same user name and address whose password check is still running stay
        counted, and so does every other attempt from the address.
        """
        if attempt is None:
            return
        attempt.pending = False
        pair = [other for other in self._attempts.get(attempt.pair_key, []) if other is not attempt and other.pending]
        self._store(attempt.pair_key, pair)
        address = [other for other in self._attempts.get(attempt.address_key, []) if other is not attempt]
        self._store(attempt.address_key, address)
        self._evict_overflow()

    def clear(self) -> None:
        self._attempts.clear()
        self._evictable.clear()


login_throttle = LoginThrottle()
