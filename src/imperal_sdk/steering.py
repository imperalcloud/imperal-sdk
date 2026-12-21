"""One client contract for a session's inbox and its control (Block 4 v0).

Pure: paths, query and bodies only -- each client keeps its own transport.
webbee (thread.py) and imperal-mcp (watch.py, hooks.py) build the same requests
from here, so the gateway contract lives in one place.
"""
from __future__ import annotations

from urllib.parse import quote

CONTROL_ACTIONS: tuple[str, ...] = ("cancel", "steer", "mode")
CONTROL_SURFACES: tuple[str, ...] = ("web-panel", "telegram", "desktop", "ios", "watch")

# Canonical unified live-agents categories (ICNLI 2.1) — matches gateway
# GET /v1/agents/live-sessions across Panel, Desktop (tray & sidebar), and Mobile.
AGENT_CATEGORIES: tuple[str, ...] = ("mcp", "terminal", "desktop", "cloud", "shared")
WAKE_REASONS: tuple[str, ...] = ("job_ended", "agent_message")
POKE_REASONS: tuple[str, ...] = ("user_poke", "agent_message")
PUSH_PLATFORMS: tuple[str, ...] = ("ios", "watch", "macos", "android")
PUSH_ENVIRONMENTS: tuple[str, ...] = ("production", "sandbox")


def pending_steer_path(
    session_id: str,
    *,
    mode: str = "",
    label: str = "",
    reader: str = "",
    caps: str = "",
) -> str:
    """Build the GET path for polling a session's pending-steer inbox."""
    params: list[str] = []
    if mode:
        params.append(f"mode={mode}")
    if label:
        params.append(f"label={quote(label)}")
    if reader:
        params.append(f"ack=1&reader={quote(reader, safe='')}")
    if caps:
        params.append(f"caps={quote(caps, safe=',')}")
    path = f"/v1/agent/sessions/{session_id}/pending-steer"
    return path + ("?" + "&".join(params) if params else "")


def pending_steer_ack(
    session_id: str,
    iid: str,
    reader: str,
    shown: str = "context",
) -> tuple[str, dict[str, str]]:
    """Build (path, json_body) for acknowledging a delivered pending-steer item."""
    return (
        f"/v1/agent/sessions/{session_id}/pending-steer/ack",
        {"iid": str(iid), "reader": reader, "shown": shown},
    )


def events_path(conversation_id: str, after: str = "") -> str:
    """Build the GET path for a conversation's unified SSE events stream."""
    base = f"/v1/conversations/{quote(conversation_id, safe='')}/events"
    return f"{base}?after={quote(after, safe='')}" if after else base


def control_request(
    conversation_id: str,
    action: str,
    *,
    text: str = "",
    mode: str = "",
    surface: str = "",
    turn_id: str = "",
) -> tuple[str, dict[str, str]]:
    """Build (path, json_body) for the unified POST /v1/conversations/{id}/control endpoint."""
    if action not in CONTROL_ACTIONS:
        raise ValueError(
            f"control action must be one of {CONTROL_ACTIONS}, got {action!r}"
        )
    if surface and surface not in CONTROL_SURFACES:
        raise ValueError(
            f"control surface must be one of {CONTROL_SURFACES}, got {surface!r}"
        )
    body: dict[str, str] = {"action": action}
    for key, val in (
        ("text", text),
        ("mode", mode),
        ("surface", surface),
        ("turn_id", turn_id),
    ):
        if val:
            body[key] = val
    return (f"/v1/conversations/{quote(conversation_id, safe='')}/control", body)


def live_agents_path() -> str:
    """Build the GET path for the unified live-agents inventory (tray + sidebar)."""
    return "/v1/agents/live-sessions"


def poke_agent_request(
    session_id: str,
    *,
    text: str = "",
    iid: str = "",
    from_session: str = "",
    reason: str = "user_poke",
) -> tuple[str, dict[str, str]]:
    """Build (path, json_body) for POST /v1/agents/{session_id}/poke."""
    sid = (session_id or "").strip()
    if not sid:
        raise ValueError("session_id is required")
    if reason not in POKE_REASONS:
        raise ValueError(f"poke reason must be one of {POKE_REASONS}, got {reason!r}")
    body: dict[str, str] = {"reason": reason}
    for key, val in (("text", text), ("iid", iid), ("from_session", from_session)):
        if val:
            body[key] = val
    return (f"/v1/agents/{quote(sid, safe='')}/poke", body)


def wake_session_request(
    session_id: str,
    *,
    user_id: str,
    iid: str,
    text: str,
    reason: str = "job_ended",
) -> tuple[str, dict[str, str]]:
    """Build (path, json_body) for POST /v1/agent/sessions/{session_id}/wake."""
    sid = (session_id or "").strip()
    uid = (user_id or "").strip()
    req_iid = (iid or "").strip()
    msg = (text or "").strip()
    if not sid:
        raise ValueError("session_id is required")
    if not uid:
        raise ValueError("user_id is required")
    if not req_iid:
        raise ValueError("iid is required")
    if not msg:
        raise ValueError("text is required")
    if reason not in WAKE_REASONS:
        raise ValueError(f"wake reason must be one of {WAKE_REASONS}, got {reason!r}")
    return (
        f"/v1/agent/sessions/{quote(sid, safe='')}/wake",
        {"user_id": uid, "iid": req_iid, "text": msg, "reason": reason},
    )


def push_devices_path(*, platform: str = "") -> str:
    """Build the GET path for listing the caller's registered push devices."""
    base = "/v1/me/notifications/push/devices"
    if not platform:
        return base
    plat = platform.strip().lower()
    if plat not in PUSH_PLATFORMS:
        raise ValueError(f"push platform must be one of {PUSH_PLATFORMS}, got {platform!r}")
    return f"{base}?platform={quote(plat, safe='')}"


def push_device_register_request(
    *,
    device_id: str,
    token: str,
    platform: str = "ios",
    bundle_id: str = "",
    environment: str = "production",
    surface: str = "ios",
    app_version: str = "",
) -> tuple[str, dict[str, str]]:
    """Build (path, json_body) for POST /v1/me/notifications/push/devices."""
    did = (device_id or "").strip()
    tok = (token or "").strip()
    plat = (platform or "ios").strip().lower()
    env = (environment or "production").strip().lower()
    if not did:
        raise ValueError("device_id is required")
    if not tok:
        raise ValueError("token is required")
    if plat not in PUSH_PLATFORMS:
        raise ValueError(f"push platform must be one of {PUSH_PLATFORMS}, got {platform!r}")
    if env not in PUSH_ENVIRONMENTS:
        raise ValueError(
            f"push environment must be one of {PUSH_ENVIRONMENTS}, got {environment!r}"
        )
    body: dict[str, str] = {
        "device_id": did,
        "platform": plat,
        "token": tok,
        "environment": env,
        "surface": (surface or plat).strip() or plat,
    }
    if bundle_id:
        body["bundle_id"] = bundle_id.strip()
    if app_version:
        body["app_version"] = app_version.strip()
    return ("/v1/me/notifications/push/devices", body)


def push_device_delete_path(device_id: str) -> str:
    """Build the DELETE path for unregistering one push device."""
    did = (device_id or "").strip()
    if not did:
        raise ValueError("device_id is required")
    return f"/v1/me/notifications/push/devices/{quote(did, safe='')}"
