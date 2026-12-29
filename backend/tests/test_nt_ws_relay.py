"""Tests for loopback-only peer IP + constant-time token auth on /api/live/ws-relay."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from api.app import create_app
from api.config import AppConfig
from nt_engine.ws_bridge import RELAY_TOKEN_HEADER, is_trusted_relay_request


def test_is_trusted_relay_request_checks_peer_and_token() -> None:
    assert is_trusted_relay_request("127.0.0.1", "secret-tok", "secret-tok") is True
    assert is_trusted_relay_request("::1", "secret-tok", "secret-tok") is True
    assert is_trusted_relay_request("10.0.0.5", "secret-tok", "secret-tok") is False
    assert is_trusted_relay_request("127.0.0.1", "wrong-tok", "secret-tok") is False
    assert is_trusted_relay_request("127.0.0.1", None, "secret-tok") is False
    assert is_trusted_relay_request(None, "secret-tok", "secret-tok") is False


def test_ws_relay_endpoint_rejects_bad_auth_and_publishes_valid(tmp_path: Path) -> None:
    app = create_app(
        AppConfig(
            data_dir=tmp_path,
            database_url="sqlite:///:memory:",
            enable_upstream_ws=False,
            seed_on_startup=False,
        )
    )
    app.state.ws_relay_token = "unit-test-token"
    published: list[tuple[str, dict[str, Any]]] = []
    app.state.ws_hub.publish_channel_event = lambda ch, payload: published.append((ch, payload))

    with TestClient(app, client=("192.168.1.10", 50000)) as remote_client:
        # Even with spoofed Host/Origin headers + valid token, non-loopback peer is rejected.
        bad_peer = remote_client.post(
            "/api/live/ws-relay",
            headers={
                "Host": "127.0.0.1:8000",
                "Origin": "http://127.0.0.1:8000",
                RELAY_TOKEN_HEADER: "unit-test-token",
            },
            json={"channel": "orders", "eventType": "OrderFilled"},
        )
        assert bad_peer.status_code == 403
        assert published == []

    with TestClient(app, client=("127.0.0.1", 50000)) as local_client:
        missing_tok = local_client.post(
            "/api/live/ws-relay",
            json={"channel": "orders", "eventType": "OrderFilled"},
        )
        assert missing_tok.status_code == 403

        ok = local_client.post(
            "/api/live/ws-relay",
            headers={RELAY_TOKEN_HEADER: "unit-test-token"},
            json={"channel": "orders", "eventType": "OrderFilled", "accountId": "live-1"},
        )
        assert ok.status_code == 200
        assert ok.json() == {"relayed": True, "channel": "orders"}
        assert len(published) == 1
        assert published[0][0] == "orders"

        bad_channel = local_client.post(
            "/api/live/ws-relay",
            headers={RELAY_TOKEN_HEADER: "unit-test-token"},
            json={"channel": "arbitrary", "eventType": "Nope"},
        )
        assert bad_channel.status_code == 400
