from fastapi.testclient import TestClient

from app.main import app
from app.routers import mcp, system
from app.utils import auth


def test_build_updated_hosts_content_preserves_comments_and_replaces_old():
    existing = (
        "# header\n"
        "127.0.0.1\tlocalhost\n"
        "127.0.1.1\tmserver1\n"
        "::1     localhost\n"
    )
    updated = system._build_updated_hosts_content(existing, "mserver1", "musicbox")
    assert "127.0.1.1\tmusicbox\n" in updated
    assert "mserver1" not in updated
    assert "# header\n" in updated

    added = system._build_updated_hosts_content("127.0.0.1\tlocalhost\n", "mserver1", "musicbox")
    assert "127.0.1.1\tmusicbox\n" in added


def test_hostname_validation():
    assert system.HOSTNAME_REGEX.match("musicbox")
    assert system.HOSTNAME_REGEX.match("pi-audio-01")
    assert not system.HOSTNAME_REGEX.match("-bad")
    assert not system.HOSTNAME_REGEX.match("bad-")
    assert not system.HOSTNAME_REGEX.match("bad host")
    assert not system.HOSTNAME_REGEX.match("a" * 64)


def test_mcp_config_defaults_and_optional_bearer_auth(tmp_path, monkeypatch):
    cfg_file = tmp_path / "mcp_config.json"
    auth_file = tmp_path / "admin_auth.json"
    monkeypatch.setattr(mcp, "MCP_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(mcp, "MCP_CONFIG_FILE", str(cfg_file))
    monkeypatch.setattr(mcp, "_mcp_cfg_cache", None)
    monkeypatch.setattr(auth, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(auth, "ADMIN_AUTH_FILE", str(auth_file))
    monkeypatch.setattr(auth, "_admin_cfg_cache", None)
    monkeypatch.setattr(system, "IS_WINDOWS", True)
    auth._rate_limit_state.clear()
    auth._admin_sessions.clear()
    monkeypatch.setattr(auth, "AUTH_FAILURE_DELAY_SECONDS", 0.0)

    # Defaults: disabled, port 8100, auth_enabled False
    assert mcp.is_mcp_enabled() is False
    assert mcp.get_mcp_port() == 8100
    assert mcp.is_mcp_auth_enabled() is False

    # Enable MCP directly in config for endpoint tests
    mcp.set_mcp_enabled(True)
    client = TestClient(app)

    init_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}},
    }

    # Unauthenticated allowed while auth_enabled is False
    res_no_auth = client.post("/mcp", json=init_payload)
    assert res_no_auth.status_code == 200

    # Disallowed Origin blocked with 403
    res_bad_origin = client.post("/mcp", json=init_payload, headers={"Origin": "https://evil.example.com"})
    assert res_bad_origin.status_code == 403

    # Allowed localhost Origin passes
    res_good_origin = client.post("/mcp", json=init_payload, headers={"Origin": "http://localhost:8000"})
    assert res_good_origin.status_code == 200

    # MCP management endpoints require Dashboard Admin X-Admin-Token (NOT Linux password)
    assert client.post("/api/mcp/auth", json={"enabled": True}).status_code == 401
    assert client.post("/api/mcp/port", json={"port": 8105}).status_code == 401
    assert client.post("/api/mcp/token/regenerate").status_code == 401

    admin_token = client.post("/api/system/admin/login", json={"password": "0000"}).json()["token"]
    admin_headers = {"X-Admin-Token": admin_token}

    res_auth_on = client.post("/api/mcp/auth", headers=admin_headers, json={"enabled": True})
    assert res_auth_on.status_code == 200
    token = res_auth_on.json()["auth_token"]
    assert res_auth_on.json()["auth_enabled"] is True
    assert token

    # Missing/wrong Bearer token rejected
    assert client.post("/mcp", json=init_payload).status_code == 401
    assert client.post("/mcp", json=init_payload, headers={"Authorization": "Bearer wrong"}).status_code == 401

    # Valid Bearer token passes
    assert client.post("/mcp", json=init_payload, headers={"Authorization": f"Bearer {token}"}).status_code == 200

    # Token regeneration rotates token via Dashboard Admin session
    res_regen = client.post("/api/mcp/token/regenerate", headers=admin_headers)
    assert res_regen.status_code == 200
    new_token = res_regen.json()["auth_token"]
    assert new_token and new_token != token
    assert client.post("/mcp", json=init_payload, headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert client.post("/mcp", json=init_payload, headers={"Authorization": f"Bearer {new_token}"}).status_code == 200

    # Port change via Dashboard Admin session
    res_port = client.post("/api/mcp/port", headers=admin_headers, json={"port": 8105})
    assert res_port.status_code == 200
    assert res_port.json()["port"] == 8105

    # Clean up running MCP server task if started
    mcp.set_mcp_enabled(False)
    auth._admin_sessions.clear()


def test_hostname_uses_admin_session_and_ssh_uses_system_password(tmp_path, monkeypatch):
    auth_file = tmp_path / "admin_auth.json"
    monkeypatch.setattr(auth, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(auth, "ADMIN_AUTH_FILE", str(auth_file))
    monkeypatch.setattr(auth, "_admin_cfg_cache", None)
    monkeypatch.setattr(system, "IS_WINDOWS", True)
    monkeypatch.setattr(system, "_mock_hostname", "oldbox")
    monkeypatch.setenv("MUSIC_DASHBOARD_MOCK_PASSWORD", "syspass")
    auth._rate_limit_state.clear()
    auth._admin_sessions.clear()
    monkeypatch.setattr(auth, "AUTH_FAILURE_DELAY_SECONDS", 0.0)

    client = TestClient(app)

    # Hostname rejects unauthenticated requests, succeeds with X-Admin-Token without Linux password
    assert client.post("/api/system/hostname", json={"hostname": "newbox"}).status_code == 401
    admin_token = client.post("/api/system/admin/login", json={"password": "0000"}).json()["token"]
    res_host = client.post(
        "/api/system/hostname",
        headers={"X-Admin-Token": admin_token},
        json={"hostname": "newbox"},
    )
    assert res_host.status_code == 200
    assert res_host.json()["hostname"] == "newbox"

    # SSH ON/OFF still enforces Linux account password
    assert client.post("/api/system/ssh", json={"enabled": False, "password": "wrong"}).status_code == 401
    assert client.post("/api/system/ssh", json={"enabled": False, "password": "syspass"}).status_code == 200

    auth._admin_sessions.clear()
