"""Unit tests for relay per-node access password rotation & old-session invalidation."""

from __future__ import annotations

import json
import time
from pathlib import Path

from zhongling.relay import _RelayState


def test_change_access_password_preserves_tunnel_and_invalidates_old_cookies(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "relay_server.json"
    cfg.write_text(
        json.dumps(
            {
                "cookie_secret": "unit-test-cookie-secret-32chars!",
                "nodes": [
                    {
                        "node_id": "node-a",
                        "access_password": "old-password-1",
                        "tunnel_secret": "keep-this-tunnel-secret",
                    },
                    {
                        "node_id": "node-b",
                        "access_password": "other-node-pw",
                        "tunnel_secret": "other-tunnel-sec",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ZHONGLING_RELAY_SERVER_CONFIG", str(cfg))
    monkeypatch.delenv("ZHONGLING_NODES", raising=False)
    monkeypatch.delenv("ZHONGLING_NODE_ID", raising=False)

    st = _RelayState()
    assert st.verify_login("node-a", "old-password-1") is True
    assert st.verify_tunnel("node-a", "keep-this-tunnel-secret") is True

    # Simulate an older device cookie minted 5 seconds ago
    old_cookie_a = st.sign_session_token("node-a", issued_at=int(time.time()) - 5)
    old_cookie_b = st.sign_session_token("node-b", issued_at=int(time.time()) - 5)
    assert st.verify_session_token(old_cookie_a) == "node-a"
    assert st.verify_session_token(old_cookie_b) == "node-b"

    # Change node-a password
    pw_ts = st.change_access_password("node-a", "brand-new-pw-99")
    assert st.verify_login("node-a", "old-password-1") is False
    assert st.verify_login("node-a", "brand-new-pw-99") is True
    # Tunnel secret MUST remain untouched!
    assert st.verify_tunnel("node-a", "keep-this-tunnel-secret") is True

    # Old device cookie for node-a is invalidated, while node-b is unaffected
    assert st.verify_session_token(old_cookie_a) is None
    assert st.verify_session_token(old_cookie_b) == "node-b"

    # Fresh cookie for node-a works
    new_cookie_a = st.sign_session_token("node-a", issued_at=pw_ts + 1)
    assert st.verify_session_token(new_cookie_a) == "node-a"

    # Reload from disk -> everything persisted cleanly
    st2 = _RelayState()
    assert st2.verify_login("node-a", "brand-new-pw-99") is True
    assert st2.verify_tunnel("node-a", "keep-this-tunnel-secret") is True
    assert st2.verify_session_token(old_cookie_a) is None
    assert st2.verify_session_token(new_cookie_a) == "node-a"
