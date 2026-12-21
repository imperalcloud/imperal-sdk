"""Tests for imperal_sdk.steering -- single contract for pending-steer, /events and /control."""
from __future__ import annotations

import pytest

from imperal_sdk.steering import (
    CONTROL_ACTIONS,
    CONTROL_SURFACES,
    control_request,
    events_path,
    pending_steer_ack,
    pending_steer_path,
)


def test_pending_steer_path_bare():
    assert pending_steer_path("sess-1") == "/v1/agent/sessions/sess-1/pending-steer"


def test_pending_steer_path_mode_and_label():
    assert (
        pending_steer_path("sess-1", mode="plan")
        == "/v1/agent/sessions/sess-1/pending-steer?mode=plan"
    )
    assert (
        pending_steer_path("sess-1", label="billing fix")
        == "/v1/agent/sessions/sess-1/pending-steer?label=billing%20fix"
    )
    assert (
        pending_steer_path("sess-1", mode="plan", label="billing fix")
        == "/v1/agent/sessions/sess-1/pending-steer?mode=plan&label=billing%20fix"
    )


def test_pending_steer_path_ack_reader_and_caps():
    assert (
        pending_steer_path("sess-1", reader="watch:host:42")
        == "/v1/agent/sessions/sess-1/pending-steer?ack=1&reader=watch%3Ahost%3A42"
    )
    assert (
        pending_steer_path("sess-1", caps="late_final,confirm")
        == "/v1/agent/sessions/sess-1/pending-steer?caps=late_final,confirm"
    )
    assert (
        pending_steer_path(
            "sess-1",
            mode="autopilot",
            label="work item",
            reader="watch:mac:99",
            caps="late_final",
        )
        == "/v1/agent/sessions/sess-1/pending-steer"
        "?mode=autopilot&label=work%20item&ack=1&reader=watch%3Amac%3A99&caps=late_final"
    )


def test_pending_steer_ack():
    path, body = pending_steer_ack("sess-1", "iid-7", "watch:mac:99")
    assert path == "/v1/agent/sessions/sess-1/pending-steer/ack"
    assert body == {"iid": "iid-7", "reader": "watch:mac:99", "shown": "context"}

    path2, body2 = pending_steer_ack("sess-1", "iid-8", "hook:1", shown="toast")
    assert path2 == "/v1/agent/sessions/sess-1/pending-steer/ack"
    assert body2 == {"iid": "iid-8", "reader": "hook:1", "shown": "toast"}


def test_events_path_with_and_without_after():
    assert events_path("conv_abc123") == "/v1/conversations/conv_abc123/events"
    assert (
        events_path("conv_abc123", after="1733916000-0")
        == "/v1/conversations/conv_abc123/events?after=1733916000-0"
    )
    assert (
        events_path("conv/weird", after="a b")
        == "/v1/conversations/conv%2Fweird/events?after=a%20b"
    )


def test_control_request_valid_and_invalid():
    assert set(CONTROL_ACTIONS) == {"cancel", "steer", "mode"}
    assert set(CONTROL_SURFACES) == {"web-panel", "telegram", "desktop", "ios", "watch"}

    path, body = control_request("conv_1", "cancel", turn_id="t-9")
    assert path == "/v1/conversations/conv_1/control"
    assert body == {"action": "cancel", "turn_id": "t-9"}

    path2, body2 = control_request("conv_1", "steer", text="use vault", surface="desktop")
    assert path2 == "/v1/conversations/conv_1/control"
    assert body2 == {"action": "steer", "text": "use vault", "surface": "desktop"}

    path3, body3 = control_request("conv_1", "mode", mode="plan", surface="ios")
    assert path3 == "/v1/conversations/conv_1/control"
    assert body3 == {"action": "mode", "mode": "plan", "surface": "ios"}

    with pytest.raises(ValueError, match="control action must be one of"):
        control_request("conv_1", "purge")

    with pytest.raises(ValueError, match="control surface must be one of"):
        control_request("conv_1", "steer", text="hi", surface="unknown")


def test_live_agents_and_poke_and_wake_contracts():
    from imperal_sdk.steering import (
        AGENT_CATEGORIES,
        POKE_REASONS,
        WAKE_REASONS,
        live_agents_path,
        poke_agent_request,
        wake_session_request,
    )

    assert AGENT_CATEGORIES == ("mcp", "terminal", "desktop", "cloud", "shared")
    assert set(WAKE_REASONS) == {"job_ended", "agent_message"}
    assert set(POKE_REASONS) == {"user_poke", "agent_message"}
    assert live_agents_path() == "/v1/agents/live-sessions"

    p_path, p_body = poke_agent_request(
        "marathon-imp_u_alice-r1-s1",
        text="wake up",
        iid="msg.1",
        from_session="marathon-imp_u_alice-r1-s0",
        reason="agent_message",
    )
    assert p_path == "/v1/agents/marathon-imp_u_alice-r1-s1/poke"
    assert p_body == {
        "reason": "agent_message",
        "text": "wake up",
        "iid": "msg.1",
        "from_session": "marathon-imp_u_alice-r1-s0",
    }

    p_min_path, p_min_body = poke_agent_request("sess/1")
    assert p_min_path == "/v1/agents/sess%2F1/poke"
    assert p_min_body == {"reason": "user_poke"}

    with pytest.raises(ValueError, match="poke reason"):
        poke_agent_request("sess-1", reason="bad")

    w_path, w_body = wake_session_request(
        "marathon-imp_u_alice-r1-s1",
        user_id="imp_u_alice",
        iid="agent.msg.9",
        text="Sister check",
        reason="agent_message",
    )
    assert w_path == "/v1/agent/sessions/marathon-imp_u_alice-r1-s1/wake"
    assert w_body == {
        "user_id": "imp_u_alice",
        "iid": "agent.msg.9",
        "text": "Sister check",
        "reason": "agent_message",
    }

    with pytest.raises(ValueError, match="wake reason"):
        wake_session_request("s1", user_id="u1", iid="i1", text="hi", reason="other")


def test_push_devices_contract():
    from imperal_sdk.steering import (
        PUSH_ENVIRONMENTS,
        PUSH_PLATFORMS,
        push_device_delete_path,
        push_device_register_request,
        push_devices_path,
    )

    assert set(PUSH_PLATFORMS) == {"ios", "watch", "macos", "android"}
    assert set(PUSH_ENVIRONMENTS) == {"production", "sandbox"}
    assert push_devices_path() == "/v1/me/notifications/push/devices"
    assert push_devices_path(platform="ios") == "/v1/me/notifications/push/devices?platform=ios"

    with pytest.raises(ValueError, match="push platform"):
        push_devices_path(platform="blackberry")

    r_path, r_body = push_device_register_request(
        device_id="iphone-16",
        token="apns_hex_token_value_1234567890",
        platform="ios",
        bundle_id="io.imperal.webbee",
        environment="sandbox",
        surface="ios",
        app_version="0.14.1",
    )
    assert r_path == "/v1/me/notifications/push/devices"
    assert r_body == {
        "device_id": "iphone-16",
        "platform": "ios",
        "token": "apns_hex_token_value_1234567890",
        "environment": "sandbox",
        "surface": "ios",
        "bundle_id": "io.imperal.webbee",
        "app_version": "0.14.1",
    }
    assert push_device_delete_path("iphone 16") == "/v1/me/notifications/push/devices/iphone%2016"

    with pytest.raises(ValueError, match="push environment"):
        push_device_register_request(device_id="d1", token="tok_1234567890123456", environment="staging")
