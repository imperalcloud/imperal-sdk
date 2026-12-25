# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Single canonical Zero-Trust token lifecycle & single-flight refresh manager.

One owner for ALL Python Imperal clients (``imperal-mcp``, ``webbee``, extensions,
SDK callers) matching Desktop/iOS ``keychain.rs`` and Gateway ``imperal-auth-v2`` 1:1:

- Cross-process exclusive file lock (POSIX ``flock`` / Windows ``msvcrt``) +
  intra-process per-event-loop ``asyncio.Lock``.
- ALWAYS re-reads credentials from disk after acquiring locks; if a sibling process
  already rotated the token pair (``disk.access_token != observed`` or
  ``disk.refresh_token != observed``), adopts it immediately — even on ``force=True``!
- Releases the cross-process lock BEFORE sleeping on ``409 refresh_in_progress``
  conflict retries (jittered backoff 180/420/850ms, up to 3 attempts) so a sibling
  process can finish persisting rotated tokens without deadlock.
- Sends canonical zero-trust headers & payloads on every refresh: ``X-Imperal-Proof``
  (PoP), ``X-Imperal-Device-Id``, ``X-Imperal-Surface``, ``X-Imperal-Auth-Protocol``,
  ``device_id``, and dynamic ``pq_kem`` from ``/.well-known/auth-config``.
- Strictly separates ``TerminalAuthError`` (confirmed server revocation ONLY) from
  ``TransientAuthError`` (409, 429, 5xx, network, proxy 401): NEVER writes a terminal
  refusal marker or logs the user out on transient/unstructured responses.
- Atomic ``0600`` writes with Windows retry, automatically clearing stale refusal
  markers on fresh save/login.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from imperal_sdk.auth.pop import (
    fetch_kem_binding,
    get_device_id,
    pop_headers,
)
from imperal_sdk.auth.refresh import (
    DEFAULT_TERMINAL_REFRESH_CODE,
    MAX_REFRESH_CONFLICT_RETRIES,
    TerminalAuthError,
    TransientAuthError,
    _extract_code,
    _parse_body,
    is_refresh_conflict_retryable,
    is_retryable_refresh_response,
    is_terminal_refresh_response,
    refresh_conflict_backoff_ms,
)

AUTH_PROTOCOL_VERSION = "imperal-auth-v2"
DEFAULT_REFRESH_SKEW_S = 60.0
ROTATED_ELSEWHERE_SKEW_S = 30.0
LOCK_WAIT_S = 45.0
SIBLING_RETRY_DELAY_S = 0.35
_REPLACE_TRIES = 6
_IS_WINDOWS = os.name == "nt"


def default_creds_path() -> Path:
    """Default on-disk credential store for Python clients (``~/.imperal/credentials.json``)."""
    return Path(os.path.expanduser("~")) / ".imperal" / "credentials.json"


def atomic_replace(src: str, dst: Path) -> None:
    """``os.replace`` with bounded retry on Windows while another process reads ``dst``."""
    for i in range(_REPLACE_TRIES):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if not _IS_WINDOWS or i == _REPLACE_TRIES - 1:
                raise
            time.sleep(0.1 * (i + 1))


def _try_lock_fd(fd: int) -> bool:
    try:
        if _IS_WINDOWS:
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def acquire_machine_lock(lock_path: Path, *, wait: float = LOCK_WAIT_S) -> int | None:
    """Acquire an exclusive cross-process file lock, bounded by ``wait`` seconds.

    Returns the open file descriptor, or ``None`` if locking timed out or is unavailable
    (fail-open on lock error so a broken filesystem never permanently blocks sign-in).
    """
    deadline = time.time() + float(wait)
    try:
        lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None
    while True:
        if _try_lock_fd(fd):
            return fd
        if time.time() >= deadline:
            try:
                os.close(fd)
            except OSError:
                pass
            return None
        time.sleep(0.05)


def release_machine_lock(fd: int | None) -> None:
    """Release and close a file lock acquired by :func:`acquire_machine_lock`."""
    if fd is None:
        return
    try:
        if _IS_WINDOWS:
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _token_digest(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def jwt_exp_unix(token: str) -> float | None:
    """Extract ``exp`` claim from a JWT access token without verifying signature."""
    parts = (token or "").strip().split(".")
    if len(parts) < 2:
        return None
    payload_b64 = parts[1]
    pad = "=" * ((4 - len(payload_b64) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode((payload_b64 + pad).encode("ascii"))
        claims = json.loads(raw.decode("utf-8"))
        if isinstance(claims, dict):
            exp = claims.get("exp")
            if isinstance(exp, (int, float)) and exp > 0:
                return float(exp)
    except Exception:  # noqa: BLE001
        return None
    return None


def is_access_token_fresh(
    creds: dict[str, Any] | None,
    skew_s: float = DEFAULT_REFRESH_SKEW_S,
    *,
    now: float | None = None,
) -> bool:
    """Return True if ``creds`` has a non-empty access token valid beyond ``skew_s``."""
    if not isinstance(creds, dict):
        return False
    token = str(creds.get("access_token") or "").strip()
    if not token:
        return False
    current_ts = time.time() if now is None else float(now)
    exp = creds.get("access_expires_at")
    exp_f: float | None = float(exp) if isinstance(exp, (int, float)) and exp > 0 else None
    if exp_f is None:
        exp_f = jwt_exp_unix(token)
    if exp_f is None:
        return False
    return (exp_f - float(skew_s)) > current_ts


class CredentialStore:
    """Atomic 0600 credential file store with cross-process lock & terminal refusal mark."""

    def __init__(self, path: Path | Callable[[], Path] | None = None) -> None:
        self._path_or_fn = path or default_creds_path

    @property
    def path(self) -> Path:
        return self._path_or_fn() if callable(self._path_or_fn) else self._path_or_fn

    @property
    def lock_path(self) -> Path:
        return self.path.with_name("credentials.lock")

    @property
    def refused_path(self) -> Path:
        return self.path.with_name("refresh-refused")

    def load(self) -> dict[str, Any] | None:
        p = self.path
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (ValueError, OSError):
            return None

    def save(self, data: dict[str, Any]) -> None:
        p = self.path
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(p.parent, 0o700)
        except OSError:
            pass
        fd, tmp_name = tempfile.mkstemp(dir=str(p.parent), prefix=".credentials.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.chmod(tmp_name, 0o600)
            atomic_replace(tmp_name, p)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        # A newly saved credential pair supersedes any previous terminal refusal marker.
        new_rt = str(data.get("refresh_token") or "").strip()
        if new_rt and not self.is_refused(new_rt):
            self.clear_refused()

    def clear(self) -> None:
        for p in (self.path, self.refused_path):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass

    def is_refused(self, refresh_token: str) -> bool:
        if not refresh_token:
            return False
        try:
            return self.refused_path.read_text(encoding="utf-8").strip() == _token_digest(refresh_token)
        except OSError:
            return False

    def mark_refused(self, refresh_token: str) -> None:
        if not refresh_token:
            return
        try:
            p = self.refused_path
            p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            p.write_text(_token_digest(refresh_token), encoding="utf-8")
            os.chmod(str(p), 0o600)
        except OSError:
            pass

    def clear_refused(self) -> None:
        try:
            if self.refused_path.exists():
                self.refused_path.unlink()
        except OSError:
            pass


def _canonical_platform() -> str:
    p = (sys.platform or "").lower()
    if p == "darwin":
        return "macos"
    if p.startswith("linux"):
        return "linux"
    if p in ("win32", "cygwin", "msys"):
        return "windows"
    return p[:32]


_MACHINE_ID_CACHE: str | None = None
_MACHINE_ID_LOADED: bool = False


def normalize_machine_id(raw: str) -> str | None:
    """Normalize a machine UUID/fingerprint identically to Desktop ``desktop.rs`` and ``webbee`` CLI.

    Strips surrounding quotes/whitespace, removes hyphens, lowercases, keeps ASCII
    alphanumeric/underscore up to 32 chars, and requires at least 8 characters.
    """
    cleaned = "".join(
        ch
        for ch in raw.strip().strip('"').lower()
        if ch != "-" and (ch.isascii() and (ch.isalnum() or ch == "_"))
    )[:32]
    return cleaned if len(cleaned) >= 8 else None


def _read_local_machine_id_uncached() -> str | None:
    env_override = os.getenv("IMPERAL_MACHINE_ID")
    if env_override:
        norm = normalize_machine_id(env_override)
        if norm:
            return norm

    # 1. Linux /etc/machine-id (matches Desktop desktop.rs & webbee CLI)
    try:
        etc_id = Path("/etc/machine-id")
        if etc_id.is_file():
            norm = normalize_machine_id(etc_id.read_text(encoding="utf-8", errors="ignore"))
            if norm:
                return norm
    except Exception:  # noqa: BLE001
        pass

    # 2. macOS hardware UUID (IOPlatformUUID)
    if sys.platform == "darwin":
        try:
            out = subprocess.check_output(
                ["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            for line in out.splitlines():
                if "IOPlatformUUID" in line and "=" in line:
                    _, rhs = line.split("=", 1)
                    norm = normalize_machine_id(rhs)
                    if norm:
                        return norm
        except Exception:  # noqa: BLE001
            pass

    # 3. Windows MachineGuid
    if sys.platform == "win32":
        try:
            import winreg  # type: ignore[import-not-found]

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "MachineGuid")
                if isinstance(val, str):
                    norm = normalize_machine_id(val)
                    if norm:
                        return norm
        except Exception:  # noqa: BLE001
            pass

    # 4. Shared webbee CLI fallback file (~/.local/share/webbee/machine-id)
    try:
        fallback = Path.home() / ".local" / "share" / "webbee" / "machine-id"
        if fallback.is_file():
            norm = normalize_machine_id(fallback.read_text(encoding="utf-8", errors="ignore"))
            if norm:
                return norm
    except Exception:  # noqa: BLE001
        pass

    return None


def get_machine_id() -> str | None:
    """Return cached canonical machine fingerprint matching Webbee Desktop and CLI."""
    global _MACHINE_ID_CACHE, _MACHINE_ID_LOADED
    env_override = os.getenv("IMPERAL_MACHINE_ID")
    if env_override:
        return normalize_machine_id(env_override)
    if not _MACHINE_ID_LOADED:
        _MACHINE_ID_CACHE = _read_local_machine_id_uncached()
        _MACHINE_ID_LOADED = True
    return _MACHINE_ID_CACHE


def reset_machine_id_cache_for_tests() -> None:
    """Reset cached machine_id (tests only)."""
    global _MACHINE_ID_CACHE, _MACHINE_ID_LOADED
    _MACHINE_ID_CACHE = None
    _MACHINE_ID_LOADED = False


def client_meta_headers(
    *,
    surface: str = "",
    client_name: str = "",
    device_id: str | None = None,
    pop_state_path: Path | None = None,
    machine_id: str | None = None,
) -> dict[str, str]:
    """Single canonical builder for device/surface/client/protocol headers across all Python clients.

    Emits both canonical ``X-Imperal-*`` headers (Zero-Trust auth & gateway registry,
    including ``X-Imperal-Machine-Id`` and ``X-Imperal-Host`` for Local vs Remote
    agent locality matching 1:1 with Desktop) and legacy ``X-Surface`` / ``X-Client-Name`` /
    ``X-Device-Id`` / ``X-Device-Name`` aliases so every gateway route sees identical
    machine identity with zero duplication.
    """
    hdrs: dict[str, str] = {
        "X-Imperal-Auth-Protocol": AUTH_PROTOCOL_VERSION,
    }
    eff_surface = (os.getenv("IMPERAL_SURFACE") or surface or "").strip()[:40]
    eff_client = (os.getenv("IMPERAL_CLIENT_NAME") or client_name or "").strip()[:80]
    if eff_surface:
        hdrs["X-Imperal-Surface"] = eff_surface
        hdrs["X-Surface"] = eff_surface
    if eff_client:
        hdrs["X-Imperal-Client"] = eff_client
        hdrs["X-Client-Name"] = eff_client
    did = (device_id or "").strip()
    if not did:
        try:
            did = get_device_id(state_path=pop_state_path)
        except Exception:  # noqa: BLE001 -- never break requests if PoP path is unreadable
            did = ""
    if did:
        clean_did = did[:128]
        hdrs["X-Imperal-Device-Id"] = clean_did
        hdrs["X-Device-Id"] = clean_did
    mid = normalize_machine_id(machine_id) if machine_id else None
    if not mid:
        try:
            mid = get_machine_id()
        except Exception:  # noqa: BLE001
            mid = None
    if mid:
        hdrs["X-Imperal-Machine-Id"] = mid
    try:
        host = (socket.gethostname() or "").strip()[:120]
        if host:
            hdrs["X-Imperal-Host"] = host
            hdrs["X-Imperal-Device-Name"] = host
            hdrs["X-Device-Name"] = host
    except Exception:  # noqa: BLE001
        pass
    plat = _canonical_platform()
    if plat:
        hdrs["X-Imperal-Platform"] = plat
    return hdrs


def _parse_retry_after_s(header_value: str | None) -> float | None:
    """Parse HTTP ``Retry-After`` delta-seconds (clamped to 0.1..5.0s for responsive CLI retry)."""
    raw = (header_value or "").strip()
    if not raw:
        return None
    try:
        secs = float(raw)
    except ValueError:
        return None
    if secs <= 0:
        return None
    return max(0.1, min(secs, 5.0))


async def refresh_token_pair(
    api_url: str,
    refresh_token: str,
    *,
    client: httpx.AsyncClient | None = None,
    surface: str = "cli",
    client_name: str = "",
    pop_state_path: Path | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Execute one canonical zero-trust ``POST /v1/auth/refresh`` request.

    Attaches ``device_id``, dynamic ``pq_kem`` binding (from ``/.well-known/auth-config``),
    ``X-Imperal-Proof`` (PoP), and canonical device/surface/protocol headers.
    Raises :class:`TerminalAuthError` ONLY on confirmed server revocation, and
    :class:`TransientAuthError` on every conflict, retryable, network, or proxy error.
    """
    base = (api_url or "").strip().rstrip("/")
    if not base:
        raise TransientAuthError("refresh failed: missing api_url")

    device_id = get_device_id(state_path=pop_state_path)
    clean_surface = (surface or "cli").strip() or "cli"
    user_agent = (os.getenv("IMPERAL_CLIENT_NAME") or client_name or "imperal-sdk").strip()[:80] or "imperal-sdk"

    async def _send(cli: httpx.AsyncClient) -> httpx.Response:
        payload: dict[str, Any] = {
            "refresh_token": refresh_token,
            "device_id": device_id,
        }
        pq_kem = await fetch_kem_binding(base, client=cli)
        if pq_kem:
            payload["pq_kem"] = pq_kem
        raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": user_agent,
            **client_meta_headers(
                surface=clean_surface,
                client_name=client_name,
                device_id=device_id,
                pop_state_path=pop_state_path,
            ),
            **pop_headers("POST", "/v1/auth/refresh", raw_body, state_path=pop_state_path),
        }
        return await cli.post(
            f"{base}/v1/auth/refresh",
            content=raw_body,
            headers=headers,
        )

    try:
        if client is not None:
            resp = await _send(client)
        else:
            async with httpx.AsyncClient(timeout=timeout, headers={"User-Agent": user_agent}) as cli:
                resp = await _send(cli)
    except httpx.HTTPError as exc:
        raise TransientAuthError(f"refresh transport error: {type(exc).__name__}") from exc

    body = _parse_body(resp.content)
    if resp.status_code == 200:
        if not isinstance(body, dict) or not str(body.get("access_token") or "").strip():
            raise TransientAuthError("refresh response missing access_token", status_code=200)
        return body

    retry_after_s = _parse_retry_after_s(resp.headers.get("retry-after") if hasattr(resp, "headers") else None)
    code = _extract_code(body) if isinstance(body, dict) else ""
    if is_refresh_conflict_retryable(resp.status_code, body):
        raise TransientAuthError(
            f"refresh conflict retryable: HTTP {resp.status_code} ({code or 'refresh_in_progress'})",
            status_code=resp.status_code,
            code=code or "refresh_in_progress",
            is_conflict=True,
            retry_after_s=retry_after_s,
        )
    if is_retryable_refresh_response(resp.status_code, body):
        raise TransientAuthError(
            f"refresh retryable: HTTP {resp.status_code}",
            status_code=resp.status_code,
            code=code,
            is_conflict=False,
            retry_after_s=retry_after_s,
        )
    if is_terminal_refresh_response(resp.status_code, body):
        raise TerminalAuthError(
            f"session expired ({code or DEFAULT_TERMINAL_REFRESH_CODE})",
            status_code=resp.status_code,
            code=code or DEFAULT_TERMINAL_REFRESH_CODE,
        )
    if resp.status_code == 401:
        # Backward-compat for legacy FastAPI detail-only ({"detail": "..."}) 401
        # from /v1/auth/refresh, while NEVER treating empty proxy/gateway 401s,
        # proxy error JSON (e.g. {"error": "upstream_timeout"}), explicit
        # non-terminal flags, or non-JSON HTML error pages as a logout verdict.
        has_structured_code = isinstance(body, dict) and bool(
            str(body.get("code") or "").strip() or str(body.get("error") or "").strip()
        )
        is_legacy_detail_only = (
            isinstance(body, dict)
            and body.get("terminal") is not False
            and body.get("retryable") is not True
            and not has_structured_code
            and isinstance(body.get("detail"), str)
            and bool(body["detail"].strip())
        )
        if is_legacy_detail_only:
            raise TerminalAuthError(
                f"session expired ({DEFAULT_TERMINAL_REFRESH_CODE})",
                status_code=401,
                code=DEFAULT_TERMINAL_REFRESH_CODE,
            )
    raise TransientAuthError(
        f"refresh non-terminal failure: HTTP {resp.status_code}",
        status_code=resp.status_code,
        code=code,
        is_conflict=False,
        retry_after_s=retry_after_s,
    )


RefreshCallable = Callable[[str, str], Awaitable[dict[str, Any]]]


class TokenManager:
    """Single-flight, multi-process-safe zero-trust token manager for Python clients."""

    def __init__(
        self,
        store: CredentialStore | None = None,
        *,
        surface: str = "cli",
        client_name: str = "",
        pop_state_path: Path | None = None,
        skew_s: float = DEFAULT_REFRESH_SKEW_S,
        lock_wait_s: float = LOCK_WAIT_S,
        sibling_retry_delay_s: float = SIBLING_RETRY_DELAY_S,
        max_conflict_retries: int = MAX_REFRESH_CONFLICT_RETRIES,
        refresh_fn: RefreshCallable | None = None,
        lock_acquire: Callable[[Path, float], int | None] | None = None,
        lock_release: Callable[[int | None], None] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.store = store or CredentialStore()
        self.surface = surface
        self.client_name = client_name
        self.pop_state_path = pop_state_path
        self.skew_s = float(skew_s)
        self.lock_wait_s = float(lock_wait_s)
        self.sibling_retry_delay_s = float(sibling_retry_delay_s)
        self.max_conflict_retries = int(max_conflict_retries)
        self._refresh_fn = refresh_fn
        self._lock_acquire = lock_acquire
        self._lock_release = lock_release
        self._sleep_fn = sleep_fn
        self._loop_locks: dict[int, asyncio.Lock] = {}

    async def _sleep(self, seconds: float) -> None:
        if self._sleep_fn is not None:
            await self._sleep_fn(seconds)
        else:
            await asyncio.sleep(seconds)

    def _get_loop_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lid = id(loop)
        lock = self._loop_locks.get(lid)
        if lock is None:
            # Prune stale references if many ephemeral loops were created (e.g. CLI/tests)
            if len(self._loop_locks) > 16:
                self._loop_locks.clear()
            lock = asyncio.Lock()
            self._loop_locks[lid] = lock
        return lock

    async def _do_refresh(self, api_url: str, refresh_token: str) -> dict[str, Any]:
        if self._refresh_fn is not None:
            return await self._refresh_fn(api_url, refresh_token)
        return await refresh_token_pair(
            api_url,
            refresh_token,
            surface=self.surface,
            client_name=self.client_name,
            pop_state_path=self.pop_state_path,
        )

    def _acquire_file_lock_sync(self) -> int | None:
        if self._lock_acquire is not None:
            return self._lock_acquire(self.store.lock_path, self.lock_wait_s)
        return acquire_machine_lock(self.store.lock_path, wait=self.lock_wait_s)

    def _release_file_lock_sync(self, handle: int | None) -> None:
        if self._lock_release is not None:
            self._lock_release(handle)
        else:
            release_machine_lock(handle)

    def _build_updated_creds(
        self,
        base_creds: dict[str, Any],
        tok: dict[str, Any],
        presented_rt: str,
    ) -> dict[str, Any]:
        now = time.time()
        new_at = str(tok["access_token"]).strip()
        new_rt = str(tok.get("refresh_token") or presented_rt).strip()
        exp = jwt_exp_unix(new_at)
        if exp is None:
            if isinstance(tok.get("expires_at"), (int, float)) and tok["expires_at"] > 0:
                exp = float(tok["expires_at"])
            else:
                exp = now + int(tok.get("expires_in", 900))
        updated = dict(base_creds)
        updated["access_token"] = new_at
        updated["refresh_token"] = new_rt
        updated["access_expires_at"] = exp
        return updated

    async def ensure_access_token(
        self,
        api_url: str,
        *,
        force: bool = False,
        stale_access_token: str | None = None,
    ) -> str:
        """Return a valid access token, refreshing single-flight only when needed.

        If ``force=True`` (e.g. caller received HTTP 401), pass ``stale_access_token``
        so if another process/task ALREADY rotated credentials on disk while we waited
        for the lock, we adopt the fresh token immediately instead of re-rotating.
        """
        initial = self.store.load()
        if not initial or not str(initial.get("refresh_token") or "").strip():
            raise TerminalAuthError("not logged in", status_code=None, code="not_logged_in")

        if not force and is_access_token_fresh(initial, self.skew_s):
            return str(initial["access_token"])

        observed_at = (
            stale_access_token
            if stale_access_token is not None
            else str(initial.get("access_token") or "")
        )
        observed_rt = str(initial.get("refresh_token") or "")
        loop = asyncio.get_running_loop()

        async with self._get_loop_lock():
            for attempt in range(self.max_conflict_retries + 1):
                file_lock = await loop.run_in_executor(None, self._acquire_file_lock_sync)
                lock_held = True
                try:
                    fresh = self.store.load() or initial
                    fresh_rt = str(fresh.get("refresh_token") or "").strip()
                    if not fresh_rt:
                        raise TerminalAuthError("not logged in", status_code=None, code="not_logged_in")

                    fresh_at = str(fresh.get("access_token") or "").strip()
                    rotated_elsewhere = (
                        (bool(observed_at) and bool(fresh_at) and fresh_at != observed_at)
                        or (bool(observed_rt) and fresh_rt != observed_rt)
                    )
                    if rotated_elsewhere and is_access_token_fresh(fresh, ROTATED_ELSEWHERE_SKEW_S):
                        return fresh_at
                    if not force and is_access_token_fresh(fresh, self.skew_s):
                        return fresh_at

                    if self.store.is_refused(fresh_rt):
                        raise TerminalAuthError(
                            "session expired (previously refused)",
                            status_code=401,
                            code="session_expired",
                        )

                    try:
                        tok = await self._do_refresh(api_url, fresh_rt)
                    except TransientAuthError as exc:
                        can_retry = exc.is_conflict or exc.status_code in (429, 503)
                        if not can_retry:
                            raise
                        # Release cross-process lock BEFORE backing off so a racing sibling
                        # can finish persisting its rotated pair to disk.
                        self._release_file_lock_sync(file_lock)
                        lock_held = False
                        if attempt < self.max_conflict_retries:
                            delay_s = (
                                exc.retry_after_s
                                if exc.retry_after_s is not None
                                else refresh_conflict_backoff_ms(attempt) / 1000.0
                            )
                            await self._sleep(delay_s)
                            continue
                        raise
                    except TerminalAuthError:
                        # An older/unpatched sibling without lock may have won rotation;
                        # release lock, wait briefly, and inspect disk before marking refused.
                        self._release_file_lock_sync(file_lock)
                        lock_held = False
                        await self._sleep(self.sibling_retry_delay_s)
                        sibling = self.store.load()
                        sib_at = str((sibling or {}).get("access_token") or "").strip()
                        sib_rt = str((sibling or {}).get("refresh_token") or "").strip()
                        if (
                            sibling
                            and sib_at
                            and sib_at != observed_at
                            and is_access_token_fresh(sibling, ROTATED_ELSEWHERE_SKEW_S)
                        ):
                            return sib_at
                        if not sib_rt or sib_rt == fresh_rt:
                            self.store.mark_refused(fresh_rt)
                            raise
                        # Sibling wrote a newer refresh_token; try once with it under lock.
                        file_lock = await loop.run_in_executor(None, self._acquire_file_lock_sync)
                        lock_held = True
                        try:
                            tok = await self._do_refresh(api_url, sib_rt)
                        except TerminalAuthError:
                            self.store.mark_refused(sib_rt)
                            raise
                        updated = self._build_updated_creds(sibling, tok, sib_rt)
                        self.store.save(updated)
                        return updated["access_token"]

                    updated = self._build_updated_creds(fresh, tok, fresh_rt)
                    self.store.save(updated)
                    return updated["access_token"]
                finally:
                    if lock_held:
                        self._release_file_lock_sync(file_lock)

        raise TransientAuthError("session refresh conflict retry loop exhausted", status_code=409, is_conflict=True)


def make_token_provider(
    api_url: str | Callable[[], str],
    *,
    manager: TokenManager | None = None,
    surface: str = "cli",
    client_name: str = "",
):
    """Canonical ``token_provider()`` + ``token_provider.force_refresh()`` factory.

    Tracks the last token handed to the caller so ``force_refresh()`` passes it as
    ``stale_access_token`` — preventing double-rotation when another process already
    refreshed while a request was in flight.
    """
    mgr = manager or TokenManager(surface=surface, client_name=client_name)
    last_issued: dict[str, str | None] = {"token": None}

    def _url() -> str:
        return api_url() if callable(api_url) else api_url

    async def token_provider() -> str:
        tok = await mgr.ensure_access_token(_url(), force=False)
        last_issued["token"] = tok
        return tok

    async def force_refresh(stale_access_token: str | None = None) -> str:
        stale = stale_access_token if stale_access_token is not None else last_issued["token"]
        tok = await mgr.ensure_access_token(_url(), force=True, stale_access_token=stale)
        last_issued["token"] = tok
        return tok

    token_provider.force_refresh = force_refresh  # type: ignore[attr-defined]
    token_provider.manager = mgr  # type: ignore[attr-defined]
    return token_provider
