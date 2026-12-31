"""
Deactivation & Ingress Security Guard (I-DEACTIVATED-USER-GUARD)
RFC / ICNLI Security Standard for AI Cloud OS.

Guards against resurrection of terminated sessions and workflows (e.g., personal-<imperal_id>)
via ingress signals such as Temporal SignalWithStart, Telegram webhooks, and gateway dispatches.
"""

from __future__ import annotations

from collections import OrderedDict
import logging
import time
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger("imperal_sdk.security.deactivation_guard")

_DEFAULT_BLACKLIST_MAX_SIZE = 10_000
_DEFAULT_BLACKLIST_TTL_S = 300.0


class DeactivatedUserBlockedException(Exception):
    """Raised when an ingress signal or workflow start is attempted for a deactivated user."""
    def __init__(self, imperal_id: str, reason: str = "User is deactivated"):
        self.imperal_id = imperal_id
        self.reason = reason
        super().__init__(f"I-DEACTIVATED-USER-GUARD: Blocked operation for '{imperal_id}': {reason}")


class DeactivationGuard:
    """
    Ingress and workflow boundary guard enforcing invariant I-DEACTIVATED-USER-GUARD.
    Prevents zombie workflow resurrection via SignalWithStart or webhook triggers.

    Security invariants:
    - Fail-closed by default on Redis lookup errors (``fail_closed=True``) so
      transient Redis failures cannot resurrect deactivated users.
    - Non-blocking cursor iteration via ``SCAN`` / ``scan_iter`` instead of
      Redis ``KEYS *``.
    - Bounded TTL+LRU local blacklist cache to prevent unbounded memory growth
      in long-lived workers.
    """

    def __init__(
        self,
        redis_client: Optional[Any] = None,
        temporal_client: Optional[Any] = None,
        *,
        fail_closed: bool = True,
        max_cache_size: int = _DEFAULT_BLACKLIST_MAX_SIZE,
        cache_ttl_seconds: float = _DEFAULT_BLACKLIST_TTL_S,
    ) -> None:
        self.redis = redis_client
        self.temporal = temporal_client
        self._fail_closed = fail_closed
        self._max_cache_size = max(1, int(max_cache_size))
        self._cache_ttl_seconds = float(cache_ttl_seconds)
        # OrderedDict[imperal_id, monotonic_expiry_ts] for O(1) LRU + TTL eviction
        self._local_blacklist: OrderedDict[str, float] = OrderedDict()

    def _cache_add(self, imperal_id: str) -> None:
        expires_at = (
            time.monotonic() + self._cache_ttl_seconds
            if self._cache_ttl_seconds > 0
            else float("inf")
        )
        if imperal_id in self._local_blacklist:
            self._local_blacklist.move_to_end(imperal_id)
        self._local_blacklist[imperal_id] = expires_at
        while len(self._local_blacklist) > self._max_cache_size:
            self._local_blacklist.popitem(last=False)

    def _cache_contains(self, imperal_id: str) -> bool:
        expires_at = self._local_blacklist.get(imperal_id)
        if expires_at is None:
            return False
        if time.monotonic() >= expires_at:
            self._local_blacklist.pop(imperal_id, None)
            return False
        self._local_blacklist.move_to_end(imperal_id)
        return True

    def _iter_redis_keys(self, pattern: str) -> Iterable[Any]:
        """Iterate Redis keys matching ``pattern`` without blocking ``KEYS *``."""
        if hasattr(self.redis, "scan_iter"):
            return self.redis.scan_iter(match=pattern, count=200)
        if hasattr(self.redis, "scan"):
            found: list[Any] = []
            cursor = 0
            while True:
                cursor, batch = self.redis.scan(cursor=cursor, match=pattern, count=200)
                if batch:
                    found.extend(batch)
                if not cursor or str(cursor) == "0":
                    break
            return found
        # Never fall back to blocking Redis KEYS * — log and return empty if
        # a client supports neither scan_iter nor scan.
        logger.error(
            "Redis client does not support non-blocking scan_iter/scan; "
            "refusing to run blocking KEYS for pattern '%s'",
            pattern,
        )
        return []

    def add_to_blacklist(self, imperal_id: str) -> None:
        """Add user to bounded local blacklist and persistent Redis blacklist if available."""
        self._cache_add(imperal_id)
        if self.redis is not None:
            try:
                self.redis.sadd("imperal:blacklist:deactivated", imperal_id)
                self.redis.hset(f"imperal:user:{imperal_id}", "is_active", "0")
            except Exception as e:
                logger.error("Failed to sync blacklist to redis for %s: %s", imperal_id, e)

    def remove_from_blacklist(self, imperal_id: str) -> None:
        """Remove user from local cache and Redis blacklist (e.g. on reactivation)."""
        self._local_blacklist.pop(imperal_id, None)
        if self.redis is not None:
            try:
                self.redis.srem("imperal:blacklist:deactivated", imperal_id)
                self.redis.hset(f"imperal:user:{imperal_id}", "is_active", "1")
            except Exception as e:
                logger.error("Failed to remove blacklist entry in redis for %s: %s", imperal_id, e)

    def is_user_active(self, imperal_id: str) -> bool:
        """
        Check if user is active. Returns False if blacklisted, marked inactive in
        Redis, or if Redis is unreachable when ``fail_closed=True`` (default).
        """
        if self._cache_contains(imperal_id):
            return False

        if self.redis is not None:
            try:
                if self.redis.sismember("imperal:blacklist:deactivated", imperal_id):
                    self._cache_add(imperal_id)
                    return False
                active_val = self.redis.hget(f"imperal:user:{imperal_id}", "is_active")
                if active_val is not None:
                    if isinstance(active_val, (bytes, bytearray)):
                        norm_val = active_val.decode("utf-8", errors="ignore").strip().lower()
                    else:
                        norm_val = str(active_val).strip().lower()
                    if norm_val in ("0", "false"):
                        self._cache_add(imperal_id)
                        return False
            except Exception as e:
                logger.error(
                    "Redis error while checking active status for %s (fail_closed=%s): %s",
                    imperal_id, self._fail_closed, e,
                )
                if self._fail_closed:
                    return False

        return True

    def verify_ingress_signal(self, imperal_id: str, signal_name: str, payload: Optional[Dict[str, Any]] = None) -> bool:
        """
        Pre-dispatch gate for ingress routers.
        Must be called BEFORE Temporal SignalWithStart or workflow signal dispatch.
        Raises DeactivatedUserBlockedException if user is deactivated.
        """
        if not self.is_user_active(imperal_id):
            logger.warning(
                "SECURITY ALERT [I-DEACTIVATED-USER-GUARD]: Blocked signal '%s' to personal-%s",
                signal_name, imperal_id
            )
            raise DeactivatedUserBlockedException(
                imperal_id=imperal_id,
                reason=f"Attempted signal '{signal_name}' on deactivated user workflow personal-{imperal_id}"
            )
        return True

    def cascade_deactivate_user(self, imperal_id: str, reason: str = "Administrative deactivation") -> Dict[str, Any]:
        """
        Execute full deactivation cascade:
        1. Add imperal_id to blacklist.
        2. Set is_active = False in Redis identity cache.
        3. Clear Redis session keys and Telegram binds via non-blocking SCAN.
        4. Terminate running Temporal workflows (personal-<imperal_id>).
        """
        self.add_to_blacklist(imperal_id)
        cleared_keys: List[str] = []
        workflow_terminated: bool = False

        if self.redis is not None:
            try:
                # Mark inactive in user record
                self.redis.hset(f"imperal:user:{imperal_id}", "is_active", "0")
                self.redis.hset(f"imperal:user:{imperal_id}", "deactivation_reason", reason)

                # Find and clear sessions via non-blocking scan
                pattern = f"imperal:session:{imperal_id}:*"
                for k in self._iter_redis_keys(pattern):
                    self.redis.delete(k)
                    cleared_keys.append(str(k))

                # Clear telegram binds via non-blocking scan
                tg_pattern = "imperal:bind:telegram:*"
                target_bytes = imperal_id.encode("utf-8")
                for k in self._iter_redis_keys(tg_pattern):
                    bound_id = self.redis.get(k)
                    if bound_id and (bound_id == imperal_id or bound_id == target_bytes):
                        self.redis.delete(k)
                        cleared_keys.append(str(k))
            except Exception as e:
                logger.error("Error during Redis deactivation cascade for %s: %s", imperal_id, e)

        if self.temporal is not None:
            workflow_id = f"personal-{imperal_id}"
            try:
                self.temporal.terminate_workflow(
                    workflow_id=workflow_id,
                    reason=f"I-DEACTIVATED-USER-GUARD cascade: {reason}"
                )
                workflow_terminated = True
            except Exception as e:
                logger.warning("Could not terminate Temporal workflow %s (might not exist): %s", workflow_id, e)

        return {
            "status": "deactivated",
            "imperal_id": imperal_id,
            "workflow_id": f"personal-{imperal_id}",
            "workflow_terminated": workflow_terminated,
            "cleared_keys_count": len(cleared_keys),
            "reason": reason,
        }
