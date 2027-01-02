import asyncio
import time
from datetime import datetime, timezone
from uuid import uuid4
from unittest.mock import AsyncMock
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from security.runtime_access import RuntimeAccessMiddleware
from api.account_context import Account, setup_account_routes
from core.connection import DerivConnection
from trading.deriv_execution import DerivExecutionAdapter, DerivProposal


class FixtureStorage:
    """Explicit test double for the RPC; actual DB constraints run in qa SQL."""
    def __init__(self):
        self.rows = {}
        self.calls = []

    async def account_context(self, action, uid, **kwargs):
        self.calls.append((action, uid, kwargs))
        state = self.rows.setdefault(uid, {"revision": 0, "accounts": [], "selected_account_id": None,
                                          "verification": None, "expires": 0})
        if action in ("begin", "disconnect"):
            state.update(revision=state["revision"] + 1, accounts=[], selected_account_id=None,
                         expires=0, verification=str(uuid4()) if action == "begin" else None)
            if action == "begin":
                return {"generation": state["verification"]}
        elif action == "complete":
            if state["verification"] != kwargs["p_generation"]:
                return {"error_code": "stale_verification"}
            state.update(revision=state["revision"] + 1, accounts=kwargs["p_accounts"],
                         expires=time.time()+300, verification=None)
        elif action in ("risk","emergency_stop","reset_stop"):
            if state["expires"] <= time.time() or state["selected_account_id"] != kwargs["p_account_id"]:
                return {"error_code":"account_not_verified"}
            record = state.setdefault("preferences", {}).setdefault(kwargs["p_account_id"], {})
            if action == "risk":
                record["risk"] = kwargs["p_risk"]
            else:
                record["emergency_stopped_at"] = datetime.now(timezone.utc).isoformat() if action == "emergency_stop" else None
            state["revision"] += 1
        elif action == "select":
            if state["expires"] <= time.time() or not any(
                a["account_id"] == kwargs["p_account_id"] and a["status"] == "active" for a in state["accounts"]
            ):
                return {"error_code": "account_not_verified"}
            state.update(revision=state["revision"]+1, selected_account_id=kwargs["p_account_id"])
        visible = state["expires"] > time.time()
        preferences = state.get("preferences", {}).get(state["selected_account_id"], {}) if visible else {}
        return {**preferences, "accounts": state["accounts"] if visible else [],
                "selected_account_id": state["selected_account_id"] if visible else None,
                "revision": state["revision"],
                "verified_at": datetime.fromtimestamp(state["expires"]-300,timezone.utc).isoformat() if visible else None,
                "expires_at": datetime.fromtimestamp(state["expires"],timezone.utc).isoformat() if visible else None}

    async def order_ledger(self, action, uid, account_id):
        self.calls.append((action, uid, {"account_id": account_id}))
        state = self.rows.get(uid, {})
        if state.get("expires", 0) <= time.time() or state.get("selected_account_id") != account_id:
            return {"error_code": "account_not_verified"}
        account = next(a for a in state["accounts"] if a["account_id"] == account_id)
        return {"account_id": account_id, "environment": account["account_type"],
                "currency": account["currency"], "revision": state["revision"],
                "scope": "recorded_orders_only", "broker_history_certified": False,
                "total_orders": 0, "settled_orders": 0, "recorded_realized_pnl": None,
                "known_open_exposure": None, "unresolved_submissions": 0, "orders": []}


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
    storage = FixtureStorage()
    setup_account_routes(app, storage)
    app.add_middleware(RuntimeAccessMiddleware)
    result = TestClient(app)
    result.storage = storage
    return result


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
    assert "generation" not in discovered
    assert "token" not in client.storage.calls[-1][2]
    assert discovered["revision"] == 2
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
    client.storage.rows["a"]["expires"] = time.time()-1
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


def test_storage_unavailable_never_calls_broker(monkeypatch):
    from database.supabase_manager import SupabaseManager
    async def identity(_):
        return "a", 200
    monkeypatch.setattr("security.runtime_access.verify_principal", identity)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    broker = AsyncMock(side_effect=AssertionError("Broker must not be reached"))
    monkeypatch.setattr("api.account_context.discover_accounts", broker)
    app = FastAPI()
    setup_account_routes(app, SupabaseManager())
    app.add_middleware(RuntimeAccessMiddleware)
    client = TestClient(app)
    assert client.get("/api/account-context", headers=headers("user-a")).status_code == 503
    assert client.post("/api/account-context/discover", headers=headers("user-a"), json={"token":"test-only"}).status_code == 503
    broker.assert_not_awaited()


def test_discovery_superseded_by_disconnect_is_denied(client, monkeypatch):
    async def broker(token):
        # A second worker disconnects while the broker response is outstanding.
        await client.storage.account_context("disconnect", "a")
        return [Account(account_id="late", account_type="demo", currency="USD", balance=1, status="active")]
    monkeypatch.setattr("api.account_context.discover_accounts", broker)
    response = client.post("/api/account-context/discover", headers=headers("user-a"), json={"token":"test-only"})
    assert response.status_code == 409
    assert client.get("/api/account-context", headers=headers("user-a")).json()["accounts"] == []


def test_account_risk_and_emergency_stop_are_account_specific(client):
    a, b = headers("user-a"), headers("user-b")
    client.post("/api/account-context/discover", headers=a, json={"token":"owned-a"})
    aid = "owned-a-demo"
    client.post("/api/account-context/select", headers=a, json={"account_id":aid})
    prefs = {"max_stake":1,"daily_loss_limit":5,"max_open_contracts":1,"max_trades_per_hour":4,"cooldown_seconds":30}
    result = client.post("/api/account-context/risk", headers=a, json={"account_id":aid,"risk":prefs})
    assert result.status_code == 200 and result.json()["risk"] == prefs
    assert client.post("/api/account-context/risk", headers=b, json={"account_id":aid,"risk":prefs}).status_code == 403
    assert client.post("/api/account-context/risk", headers=a, json={"account_id":aid,"risk":{**prefs,"max_stake":0}}).status_code == 422
    stopped = client.post("/api/account-context/emergency-stop", headers=a, json={"account_id":aid}).json()
    assert stopped["automation_state"] == "EMERGENCY_STOPPED" and stopped["execution_allowed"] is False
    reset = client.post("/api/account-context/reset-stop", headers=a, json={"account_id":aid}).json()
    assert reset["automation_state"] == "STOPPED" and reset["execution_allowed"] is False

def test_order_ledger_requires_selected_owned_account(client):
    path = "/api/account-context/orders"
    assert client.get(path, params={"account_id": "token-demo"}).status_code == 401
    assert client.get(path, params={"account_id": "token-demo"}, headers=headers("user-a")).status_code == 403
    client.storage.rows["a"] = {"revision": 7, "expires": time.time()+300,
        "accounts": [{"account_id": "token-demo", "account_type": "demo", "currency": "USD"}],
        "selected_account_id": "token-demo"}
    response = client.get(path, params={"account_id": "token-demo"}, headers=headers("user-a"))
    assert response.status_code == 200
    assert response.json()["broker_history_certified"] is False
    assert response.json()["recorded_realized_pnl"] is None
    assert "no-store" in response.headers["cache-control"]
    assert client.get(path, params={"account_id": "token-demo"}, headers=headers("user-b")).status_code == 403
    assert client.get(path, params={"account_id": "other-demo"}, headers=headers("user-a")).status_code == 403
    client.storage.rows["a"]["expires"] = 0
    assert client.get(path, params={"account_id": "token-demo"}, headers=headers("user-a")).status_code == 403
