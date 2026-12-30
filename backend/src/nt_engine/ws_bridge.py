"""Loopback-only authenticated WebSocket event relay between live_node and FastAPI."""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Any

import httpx

LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1"})
RELAY_TOKEN_HEADER = "x-ws-relay-token"
DEFAULT_TOKEN_PATH = Path.home() / ".config" / "project_quant" / "ws_relay.token"


def get_or_create_relay_token(token_path: Path | None = None) -> str:
    """Resolve shared relay token from env or a 0600 file under ~/.config/project_quant/."""
    env_tok = os.environ.get("QUANT_WS_RELAY_TOKEN", "").strip()
    if env_tok:
        return env_tok
    path = token_path or Path(os.environ.get("QUANT_WS_RELAY_TOKEN_FILE", str(DEFAULT_TOKEN_PATH)))
    if path.exists():
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token)
    return token


def is_trusted_relay_request(
    client_host: str | None,
    token_header: str | None,
    expected_token: str,
) -> bool:
    """Verify socket peer IP is loopback and token matches in constant time."""
    if not client_host or client_host not in LOOPBACK_HOSTS:
        return False
    if not token_header or not expected_token:
        return False
    return secrets.compare_digest(token_header, expected_token)


class RelayClient:
    """Best-effort HTTP client posting live trading events to FastAPI /api/live/ws-relay."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        resolved = base_url or os.environ.get("QUANT_WS_RELAY_URL", "http://127.0.0.1:8000")
        self._url = f"{resolved.rstrip('/')}/api/live/ws-relay"
        self._token = token or get_or_create_relay_token()
        self._client = client

    def publish(self, channel: str, payload: dict[str, Any]) -> bool:
        """Broadcast one event payload over the loopback relay (returns False on error)."""
        body = {"channel": channel, **payload}
        headers = {RELAY_TOKEN_HEADER: self._token}
        try:
            if self._client is not None:
                resp = self._client.post(self._url, json=body, headers=headers, timeout=1.0)
            else:
                with httpx.Client(timeout=1.0) as http:
                    resp = http.post(self._url, json=body, headers=headers)
            return resp.status_code < 300
        except Exception:
            return False
