import asyncio
from unittest.mock import AsyncMock
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from security.runtime_access import RuntimeAccessMiddleware
from api.account_context import Account, setup_account_routes
from core.connection import DerivConnection
from trading.deriv_execution import DerivExecutionAdapter, DerivProposal


@pytest.fixture
def client(monkeypatch):
    # Explicit injected test identities; no external broker or auth requests.
    async def identity(header):
        return {"Bearer user-a": ("a", 200), "Bearer user-b": ("b", 200),
                "Bearer operator": ("operator", 200)}.get(header, (None, 401))
    monkeypatch.setattr("security.runtime_access.verify_principal", identity)
    monkeypatch.setenv("SMARTPIP_OPERATOR_USER_IDS", "operator")
    async def accounts(token):
        return [Account(account_id=f"{token}-demo", account_type="demo",
                        currency="USD", balance=1234, status="active"),
                Account(account_id=f"{token}-real", account_type="real",
                        currency="USD", balance=20, status="active")]
    monkeypatch.setattr("api.account_context.discover_accounts", accounts)
    app = FastAPI()
    @app.get("/api/health")
    def health():
        return {"scope": "liveness"}
    @app.get("/api/status")
    def private_status():
        return {"private": True}
    @app.post("/api/trade")
    def trade():
        raise AssertionError("Trade handler must never run")
    @app.post("/api/start")
    def start():
        raise AssertionError("Start handler must never run")
    @app.post("/api/settings")
    def settings():
        raise AssertionError("Settings handler must never run")
    @app.websocket("/ws")
    async def ws(websocket):
        raise AssertionError("Anonymous WebSocket reached handler")
    setup_account_routes(app)
    app.add_middleware(RuntimeAccessMiddleware)
    return TestClient(app)


def headers(who):
    return {"Authorization": f"Bearer {who}"}


@pytest.mark.parametrize("path", ["/api/status", "/api/account-context", "/api/v2/accounts", "/api/future-private"])
def test_private_default_denies_anonymous(client, path):
    assert client.get(path).status_code == 401


def test_public_health_and_operator_only_shared_data(client):
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/status", headers=headers("user-a")).status_code == 403
    assert client.get("/api/status", headers=headers("operator")).json() == {"private": True}


@pytest.mark.parametrize("path", ["/api/trade", "/api/start", "/api/settings"])
def test_shared_mutation_locked_even_for_operator(client, path):
    assert client.post(path).status_code == 401
    assert client.post(path, headers=headers("user-a")).status_code == 403
    assert client.post(path, headers=headers("operator")).status_code == 423


def test_account_discovery_selection_isolation_and_disconnect(client):
    a, b = headers("user-a"), headers("user-b")
    discovered = client.post("/api/account-context/discover", headers=a, json={"token": "owned-a"}).json()
    assert len(discovered["accounts"]) == 2
    assert discovered["execution_allowed"] is False
    assert discovered["broker_session_connected"] is False
    assert "token" not in discovered
    assert client.get("/api/account-context", headers=a).headers["cache-control"] == "no-store"
    assert client.get("/api/account-context", headers=b).json()["accounts"] == []
    assert client.post("/api/account-context/select", headers=b, json={"account_id":"owned-a-real"}).status_code == 403
    selected = client.post("/api/account-context/select", headers=a, json={"account_id":"owned-a-demo"}).json()
    assert selected["selected_account_id"] == "owned-a-demo"
    assert selected["automation_state"] == "STOPPED"
    assert client.post("/api/account-context/disconnect", headers=a).json()["accounts"] == []


def test_expired_snapshot_cannot_be_selected(client, monkeypatch):
    a = headers("user-a")
    client.post("/api/account-context/discover", headers=a, json={"token":"owned-a"})
    import time
    now = time.time()
    monkeypatch.setattr("api.account_context.time.time", lambda: now+301)
    assert client.post("/api/account-context/select", headers=a,json={"account_id":"owned-a-demo"}).status_code == 403


def test_socket_denied(client):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as err:
        with client.websocket_connect("/ws"):
            pass
    assert err.value.code == 4401


def test_read_only_adapter_never_buys():
    connection=AsyncMock()
    adapter=DerivExecutionAdapter(connection, read_only=True)
    with pytest.raises(PermissionError):
        asyncio.run(adapter.buy(DerivProposal("test",1,2,100,{})))
    connection.request.assert_not_awaited()


@pytest.mark.parametrize("payload", [{"buy":"id","price":1},{"sell":1},{"auto_start":1},{"cancel":1}])
def test_shared_connection_blocks_broker_mutations(payload):
    connection=DerivConnection(read_only=True)
    with pytest.raises(PermissionError):
        asyncio.run(connection.request(payload))
