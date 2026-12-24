"""Unit & API tests for relay invite-code self-registration and admin approval workflow."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from zhongling import relay as relay_mod
from zhongling.relay import _RelayState


def _setup_relay_cfg(tmp_path: Path, monkeypatch, *, admin_nodes: list[str] | None = None) -> Path:
    cfg = tmp_path / "relay_server.json"
    data = {
        "cookie_secret": "unit-test-relay-cookie-secret-32chars!",
        "nodes": [
            {
                "node_id": "admin-pc",
                "access_password": "admin-password-123",
                "tunnel_secret": "admin-tunnel-sec",
            },
            {
                "node_id": "member-pc",
                "access_password": "member-password-123",
                "tunnel_secret": "member-tunnel-sec",
            },
        ],
    }
    if admin_nodes is not None:
        data["admin_nodes"] = admin_nodes
    cfg.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("ZHONGLING_RELAY_SERVER_CONFIG", str(cfg))
    monkeypatch.delenv("ZHONGLING_NODES", raising=False)
    monkeypatch.delenv("ZHONGLING_NODE_ID", raising=False)
    monkeypatch.delenv("ZHONGLING_RELAY_ADMIN_NODES", raising=False)
    return cfg


def test_registration_disabled_without_admin_nodes(tmp_path: Path, monkeypatch):
    _setup_relay_cfg(tmp_path, monkeypatch, admin_nodes=[])
    st = _RelayState()
    assert st.is_registration_enabled() is False
    assert st.is_admin("admin-pc") is False


def test_invite_register_approve_and_reject_state_machine(tmp_path: Path, monkeypatch):
    cfg = _setup_relay_cfg(tmp_path, monkeypatch, admin_nodes=["admin-pc"])
    st = _RelayState()
    assert st.is_registration_enabled() is True
    assert st.is_admin("admin-pc") is True
    assert st.is_admin("member-pc") is False

    # Create single-use invite code
    inv = st.create_invite_code("admin-pc", note="给新朋友", max_uses=1, expires_hours=24)
    code = inv["code"]
    assert code.startswith("SWARM-")

    # Invalid invite code rejected
    try:
        st.submit_registration(invite_code="SWARM-FAKE-0000", node_id="alice-pc", password="password123")
        assert False, "expected LookupError"
    except LookupError:
        pass

    # Reserved / invalid node_id rejected
    for bad_nid in ("admin", "a", "-leading-dash", "bad!char", "has space"):
        try:
            st.submit_registration(invite_code=code, node_id=bad_nid, password="password123")
            assert False, f"expected ValueError for {bad_nid}"
        except ValueError:
            pass

    # Existing node_id rejected
    try:
        st.submit_registration(invite_code=code, node_id="member-pc", password="password123")
        assert False, "expected FileExistsError"
    except FileExistsError:
        pass

    # Valid registration enters pending state (cannot log in yet!)
    reg = st.submit_registration(
        invite_code=code.lower(),  # case-insensitive
        node_id="alice-pc",
        password="alice-secret-pw",
        note="Alice 的笔记本",
        client_ip="1.2.3.4",
    )
    assert reg["status"] == "pending"
    assert reg["tunnel_secret"]
    assert st.verify_login("alice-pc", "alice-secret-pw") is False
    assert st.verify_tunnel("alice-pc", reg["tunnel_secret"]) is False
    assert st.count_pending_registrations() == 1

    # Single-use invite code cannot be reused while used_count == max_uses
    try:
        st.submit_registration(invite_code=code, node_id="bob-pc", password="bob-password-1")
        assert False, "expected LookupError for exhausted invite"
    except LookupError:
        pass

    # Rejecting with refund_invite=True restores invite usage and cleans secrets
    rej = st.reject_registration(reg["request_id"], "admin-pc", reason="请改一下备注", refund_invite=True)
    assert rej["status"] == "rejected"
    assert st.count_pending_registrations() == 0
    status_info = st.get_registration_status("alice-pc", reg["request_id"])
    assert status_info is not None
    assert status_info["status"] == "rejected"
    assert status_info["reject_reason"] == "请改一下备注"

    # Re-submit with refunded invite code
    reg2 = st.submit_registration(
        invite_code=code,
        node_id="alice-pc",
        password="alice-secret-pw-2",
        note="Alice 正式机",
    )
    assert reg2["status"] == "pending"

    # Admin approves -> immediately active in memory & persisted in relay_server.json
    approved = st.approve_registration(reg2["request_id"], "admin-pc")
    assert approved["status"] == "approved"
    assert st.verify_login("alice-pc", "alice-secret-pw-2") is True
    assert st.verify_tunnel("alice-pc", reg2["tunnel_secret"]) is True
    assert st.count_pending_registrations() == 0

    # Plaintext password must be scrubbed from relay_registration.json after approval
    reg_disk = json.loads((tmp_path / "relay_registration.json").read_text(encoding="utf-8"))
    approved_rec = next(r for r in reg_disk["requests"] if r["id"] == reg2["request_id"])
    assert approved_rec["access_password"] == ""

    # Fresh reload from disk keeps the approved node working
    st2 = _RelayState()
    assert st2.verify_login("alice-pc", "alice-secret-pw-2") is True
    assert st2.verify_tunnel("alice-pc", reg2["tunnel_secret"]) is True

    # Admin cannot delete self, can delete non-admin node
    try:
        st2.delete_node("admin-pc", "admin-pc")
        assert False, "expected PermissionError"
    except PermissionError:
        pass
    st2.delete_node("alice-pc", "admin-pc")
    assert st2.verify_login("alice-pc", "alice-secret-pw-2") is False
    raw_cfg = json.loads(cfg.read_text(encoding="utf-8"))
    assert all(e["node_id"] != "alice-pc" for e in raw_cfg["nodes"])


def test_relay_registration_and_admin_http_endpoints(tmp_path: Path, monkeypatch):
    _setup_relay_cfg(tmp_path, monkeypatch, admin_nodes=["admin-pc"])
    relay_mod.relay_state._load_config()
    relay_mod.relay_state.failed_logins.clear()
    relay_mod.relay_state.failed_node_logins.clear()

    client = TestClient(relay_mod.app)

    # Registration info enabled
    r = client.get("/api/auth/register-info")
    assert r.status_code == 200
    assert r.json() == {"enabled": True}

    # Unauthenticated /admin redirects to /login?next=admin
    r = client.get("/admin", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].endswith("/login?next=admin")

    # Non-admin member cannot access admin APIs or /admin page
    r = client.post("/api/auth/login", json={"node_id": "member-pc", "password": "member-password-123"})
    assert r.status_code == 200
    assert client.get("/api/auth/me").json()["is_admin"] is False
    assert client.get("/api/relay-admin/overview").status_code == 403
    assert client.post("/api/relay-admin/invites", json={"note": "hack"}).status_code == 403
    assert client.get("/admin").status_code == 403

    # Log in as admin
    client.post("/api/auth/logout")
    r = client.post("/api/auth/login", json={"node_id": "admin-pc", "password": "admin-password-123"})
    assert r.status_code == 200
    me = client.get("/api/auth/me").json()
    assert me["is_admin"] is True
    assert me["pending_registrations"] == 0
    assert client.get("/admin").status_code == 200

    # Admin creates an invite code
    inv_res = client.post(
        "/api/relay-admin/invites",
        json={"note": "给测试同学", "max_uses": 2, "expires_hours": 48},
    )
    assert inv_res.status_code == 200
    code = inv_res.json()["invite"]["code"]

    # Applicant (separate unauthenticated client) registers
    anon = TestClient(relay_mod.app)
    reg_res = anon.post(
        "/api/auth/register",
        json={
            "invite_code": code,
            "node_id": "charlie-pc",
            "password": "charlie-pw-999",
            "note": "Charlie 测试机",
        },
    )
    assert reg_res.status_code == 200
    reg_data = reg_res.json()
    req_id = reg_data["request_id"]
    assert reg_data["status"] == "pending"
    assert reg_data["tunnel_secret"]

    # Applicant polls status -> pending
    st_res = anon.get("/api/auth/register-status", params={"node_id": "charlie-pc", "request_id": req_id})
    assert st_res.status_code == 200
    assert st_res.json()["status"] == "pending"

    # Applicant cannot log in before approval
    assert anon.post("/api/auth/login", json={"node_id": "charlie-pc", "password": "charlie-pw-999"}).status_code == 401

    # Admin sees pending count = 1 and approves
    assert client.get("/api/auth/me").json()["pending_registrations"] == 1
    ov = client.get("/api/relay-admin/overview").json()
    assert ov["pending_count"] == 1
    app_res = client.post(f"/api/relay-admin/requests/{req_id}/approve", json={})
    assert app_res.status_code == 200

    # Applicant status is now approved and can immediately log in!
    st_res2 = anon.get("/api/auth/register-status", params={"node_id": "charlie-pc", "request_id": req_id})
    assert st_res2.json()["status"] == "approved"
    login_res = anon.post("/api/auth/login", json={"node_id": "charlie-pc", "password": "charlie-pw-999"})
    assert login_res.status_code == 200
    assert login_res.json()["node_id"] == "charlie-pc"

    # Admin revokes the invite code -> further registration fails
    rev_res = client.post(f"/api/relay-admin/invites/{code}/revoke", json={})
    assert rev_res.status_code == 200
    bad_reg = anon.post(
        "/api/auth/register",
        json={"invite_code": code, "node_id": "dave-pc", "password": "dave-password-1"},
    )
    assert bad_reg.status_code == 400
