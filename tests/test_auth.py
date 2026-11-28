import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.utils import auth


@pytest.fixture(autouse=True)
def isolated_auth_state(tmp_path, monkeypatch):
    auth_file = tmp_path / "admin_auth.json"
    monkeypatch.setattr(auth, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(auth, "ADMIN_AUTH_FILE", str(auth_file))
    monkeypatch.setattr(auth, "_admin_cfg_cache", None)
    auth._rate_limit_state.clear()
    auth._admin_sessions.clear()
    monkeypatch.setattr(auth, "AUTH_FAILURE_DELAY_SECONDS", 0.0)
    yield
    auth._rate_limit_state.clear()
    auth._admin_sessions.clear()


def test_default_admin_login_and_protected_endpoints():
    client = TestClient(app)

    # Protected routes reject unauthenticated requests
    assert client.post("/api/services/shairport-sync.service/restart").status_code == 401
    assert client.post("/api/system/reboot").status_code == 401
    assert client.post("/api/system/shutdown").status_code == 401
    assert client.post("/api/system/hostname", json={"hostname": "newhost"}).status_code == 401
    assert client.post("/api/updates/check").status_code == 401
    assert client.get("/api/mcp/token").status_code == 401
    assert client.post("/api/mcp/toggle", json={"enabled": True}).status_code == 401
    assert client.post("/api/mcp/port", json={"port": 8101}).status_code == 401
    assert client.post("/api/mcp/auth", json={"enabled": True}).status_code == 401
    assert client.post("/api/mcp/token/regenerate").status_code == 401

    st_before = client.get("/api/system/admin/status")
    assert st_before.status_code == 200
    assert st_before.json() == {"authenticated": False, "is_default_password": True}

    # Login with default 0000
    login_res = client.post("/api/system/admin/login", json={"password": "0000"})
    assert login_res.status_code == 200
    token = login_res.json()["token"]
    assert token

    st_after = client.get("/api/system/admin/status", headers={"X-Admin-Token": token})
    assert st_after.status_code == 200
    assert st_after.json() == {"authenticated": True, "is_default_password": True}

    # Protected route succeeds with token (IS_WINDOWS or mocked run_cmd)
    res_tok = client.get("/api/mcp/token", headers={"X-Admin-Token": token})
    assert res_tok.status_code == 200

    # Logout revokes token
    client.post("/api/system/admin/logout", headers={"X-Admin-Token": token})
    assert client.get("/api/mcp/token", headers={"X-Admin-Token": token}).status_code == 401


def test_admin_password_change_and_session_rotation():
    client = TestClient(app)
    token1 = client.post("/api/system/admin/login", json={"password": "0000"}).json()["token"]

    # Wrong current password
    bad = client.post(
        "/api/system/admin/password",
        headers={"X-Admin-Token": token1},
        json={"current_password": "wrong", "new_password": "newpass123"},
    )
    assert bad.status_code == 401

    # Valid change
    ok = client.post(
        "/api/system/admin/password",
        headers={"X-Admin-Token": token1},
        json={"current_password": "0000", "new_password": "newpass123"},
    )
    assert ok.status_code == 200
    token2 = ok.json()["token"]
    assert ok.json()["is_default_password"] is False
    assert token2 != token1

    # Old token invalidated, old password rejected
    assert client.get("/api/mcp/token", headers={"X-Admin-Token": token1}).status_code == 401
    assert client.get("/api/mcp/token", headers={"X-Admin-Token": token2}).status_code == 200
    assert client.post("/api/system/admin/login", json={"password": "0000"}).status_code == 401
    assert client.post("/api/system/admin/login", json={"password": "newpass123"}).status_code == 200


def test_admin_rate_limit_lockout_after_5_failures():
    client = TestClient(app)
    for _ in range(5):
        r = client.post("/api/system/admin/login", json={"password": "bad"})
        assert r.status_code == 401

    locked = client.post("/api/system/admin/login", json={"password": "0000"})
    assert locked.status_code == 429


def test_updates_websocket_requires_admin_token():
    client = TestClient(app)
    with client.websocket_connect("/api/updates/ws/run") as ws:
        ws.send_json({"action": "apt_update", "token": "invalid"})
        msg = ws.receive_json()
        assert msg["type"] == "error"
        assert msg["code"] == "auth_required"
