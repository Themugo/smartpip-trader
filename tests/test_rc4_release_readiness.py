import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from api.routes import setup_routes
from security.runtime_access import RuntimeAccessMiddleware
from trading_system import TradingSystem
from database.supabase_manager import SupabaseManager


def test_unconfigured_storage_probe_does_not_contact_network(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    assert asyncio.run(SupabaseManager().readiness()) == "unconfigured"


def test_liveness_does_not_claim_readiness_or_current_signal(monkeypatch):
    from api import routes
    monkeypatch.setattr(routes.SupabaseManager, "readiness", AsyncMock(return_value="unconfigured"))
    system = MagicMock()
    system.market_data_fresh.return_value = False
    system.market.get_current_market.return_value = "R_100"
    system._last_tick_epoch = time.time() - 100
    app = FastAPI()
    setup_routes(app, system)
    app.add_middleware(RuntimeAccessMiddleware)
    client = TestClient(app)
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["scope"] == "process_liveness"
    assert health.json()["execution_allowed"] is False
    ready = client.get("/api/readiness")
    assert ready.status_code == 503
    assert ready.headers["cache-control"] == "no-store"
    assert ready.json()["checks"]["account_database"] == "unconfigured"
    assert ready.json()["checks"]["execution_worker"] == "locked"
    assert ready.json()["execution_allowed"] is False
    signals = client.get("/api/signals").json()
    assert signals["signals"] == [] and signals["consensus"] is None
    system.analysis.get_best_prediction.assert_not_called()


def test_market_freshness_checks_session_symbol_and_timestamp():
    system = object.__new__(TradingSystem)
    system.connection = SimpleNamespace(connected=True)
    system.market = SimpleNamespace(get_current_market=lambda: "R_100")
    system.settings = SimpleNamespace(decision_ttl_seconds=10)
    system._last_tick_epoch = time.time()
    system._last_tick_symbol = "R_100"
    assert system.market_data_fresh()
    system._last_tick_symbol = "R_50"
    assert not system.market_data_fresh()
    system._last_tick_symbol = "R_100"
    system._last_tick_epoch = time.time() + 100
    assert not system.market_data_fresh()
    system._last_tick_epoch = time.time() - 100
    assert not system.market_data_fresh()
    system._last_tick_epoch = time.time()
    system.connection.connected = False
    assert not system.market_data_fresh()


def test_tick_rejects_forged_time_and_preserves_trailing_zero():
    from collections import deque
    system = object.__new__(TradingSystem)
    system.connection = SimpleNamespace(connected=True)
    system.market = MagicMock()
    system.market.get_current_market.return_value = "R_100"
    system.settings = SimpleNamespace(auto_trading=False, decision_ttl_seconds=10)
    system.metrics = MagicMock()
    system.analysis = MagicMock()
    system.analysis.get_best_prediction.return_value = None
    system._last_tick_epoch = 0
    system._last_tick_symbol = None
    system.price_history = deque()
    system.digit_history = deque()
    system.last_20_digits = []
    asyncio.run(system.process_tick({"symbol": "R_100", "quote": 100.12, "pip_size": 3}))
    assert not system.price_history
    asyncio.run(system.process_tick({"symbol": "R_100", "quote": 100.12, "pip_size": 3, "epoch": time.time()+60}))
    assert not system.price_history
    asyncio.run(system.process_tick({"symbol": "R_100", "quote": 100.12, "pip_size": 3, "epoch": time.time()}))
    assert system.last_20_digits == [0]
    assert system.market_data_fresh()
