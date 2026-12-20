"""Security hardening unit tests for Swarmunity Relay (`zhongling.relay`)."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

from zhongling import relay


def test_get_client_ip_ignores_spoofed_leftmost_xff():
    # Nginx sets X-Real-IP to $remote_addr and appends $remote_addr to X-Forwarded-For
    hdrs = {
        "x-forwarded-for": "1.1.1.1, 2.2.2.2, 198.51.100.77",
        "x-real-ip": "198.51.100.77",
    }
    assert relay._get_client_ip(hdrs, SimpleNamespace(host="127.0.0.1")) == "198.51.100.77"

    # Without X-Real-IP, still takes rightmost XFF (proxy-appended), NEVER attacker-controlled leftmost!
    hdrs_no_real = {"x-forwarded-for": "9.9.9.9, 198.51.100.88"}
    assert relay._get_client_ip(hdrs_no_real, SimpleNamespace(host="127.0.0.1")) == "198.51.100.88"


def test_dual_rate_limit_blocks_distributed_proxy_pool_on_single_node():
    st = relay._RelayState()
    st.failed_logins.clear()
    st.failed_node_logins.clear()

    # Simulate 15 different attacker IPs brute-forcing the same node_id
    for i in range(15):
        ip = f"203.0.113.{i + 1}"
        assert st.check_rate_limit(ip, "victim-node") is True
        st.record_failed_login(ip, "victim-node")

    # 16th brand-new IP is STILL blocked on that node_id!
    assert st.check_rate_limit("203.0.113.99", "victim-node") is False
    # Other unrelated nodes remain unaffected
    assert st.check_rate_limit("203.0.113.99", "other-node") is True


def test_csrf_same_origin_and_security_headers_and_minimal_health():
    client = TestClient(relay.app)

    # 1. Unauthenticated /relay/health hides node counts & version
    r_h = client.get("/relay/health")
    assert r_h.status_code == 200
    body = r_h.json()
    assert body == {"status": "ok", "role": "relay_server"}
    assert r_h.headers.get("x-content-type-options") == "nosniff"
    assert r_h.headers.get("x-frame-options") == "SAMEORIGIN"
    assert r_h.headers.get("referrer-policy") == "no-referrer"

    # 2. Cross-site POST with evil Origin is rejected 403 BEFORE reaching route logic
    r_evil_orig = client.post(
        "/api/auth/logout",
        headers={"Host": "relay.example.com", "Origin": "https://evil.example.com"},
    )
    assert r_evil_orig.status_code == 403

    # 3. Cross-site POST with Sec-Fetch-Site: cross-site is rejected 403
    r_evil_sfs = client.post(
        "/api/auth/logout",
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert r_evil_sfs.status_code == 403

    # 4. Same-origin POST succeeds cleanly
    r_ok = client.post(
        "/api/auth/logout",
        headers={
            "Host": "relay.example.com",
            "Origin": "https://relay.example.com",
            "Sec-Fetch-Site": "same-origin",
        },
    )
    assert r_ok.status_code == 200
