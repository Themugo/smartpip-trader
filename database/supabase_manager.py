import os
import logging
from typing import List, Dict, Any, Optional
from datetime import datetime
import requests
import httpx

logger = logging.getLogger(__name__)


class SupabaseManager:
    """Manages database persistence via Supabase REST API"""

    def __init__(self):
        self.url = os.getenv("SUPABASE_URL", "")
        self.key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
        self.headers = {
            "Authorization": f"Bearer {self.key}",
            "apikey": self.key,
            "Content-Type": "application/json",
        }
        if not self.url or not self.key:
            logger.warning("Supabase credentials not configured, database persistence disabled")

    def _request(self, method: str, path: str, data: Any = None, params: str = "") -> Any:
        if not self.url or not self.key:
            return None
        url = f"{self.url}/rest/v1/{path}{params}"
        try:
            resp = requests.request(method, url, headers=self.headers, json=data, timeout=10)
            resp.raise_for_status()
            if resp.status_code == 204:
                return None
            return resp.json()
        except Exception as e:
            logger.error(f"Supabase request failed: {e}")
            return None

    async def account_context(self, action: str, user_id: str, **arguments) -> dict:
        """Call only the service-owned, transactional account context RPC.

        No fallback to legacy data or fabricated success. Caller must pass the
        identity verified by RuntimeAccessMiddleware, never a payload identity.
        """
        if action not in {"get", "begin", "complete", "select", "disconnect", "risk", "emergency_stop", "reset_stop"}:
            raise ValueError("Unsupported account context action")
        return await self._secure_rpc("smartpip_account_context", {**arguments, "p_action": action, "p_user_id": user_id})

    async def broker_session(self, action: str, user_id: str, account_id: str, revision: int, **arguments) -> dict:
        """Service-owned transactional lease. Credentials never enter the RPC."""
        if action not in {"acquire", "check", "heartbeat", "status", "release", "revoke"}:
            raise ValueError("Unsupported broker session action")
        return await self._secure_rpc("smartpip_broker_session", {
            **arguments, "p_action": action, "p_user_id": user_id, "p_account_id": account_id, "p_revision": revision,
        })

    async def order_ledger(self, action: str, user_id: str, account_id: str, **arguments) -> dict:
        """Server-side durable ledger; no broker requests or user-supplied principal."""
        if action not in {"list", "pending", "request", "submit", "ambiguous", "acknowledge", "settle", "reject", "expire"}:
            raise ValueError("Unsupported order ledger action")
        return await self._secure_rpc("smartpip_order_ledger",
            {**arguments, "p_action": action, "p_user_id": user_id, "p_account_id": account_id})

    async def _secure_rpc(self, name: str, body: dict) -> dict:
        if not self.url.startswith("https://") or not self.key:
            raise RuntimeError("Account storage is not configured")
        try:
            async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
                response = await client.post(
                    f"{self.url.rstrip('/')}/rest/v1/rpc/{name}",
                    headers=self.headers, json=body,
                )
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError("Unexpected storage result")
            return result
        except (httpx.HTTPError, ValueError, TypeError):
            # Never log service-role credentials, response bodies or user data.
            raise RuntimeError("Account storage unavailable") from None

    async def readiness(self) -> str:
        """Verify authoritative account schema access without reading rows or mutating data."""
        if not self.url.startswith("https://") or not self.key:
            return "unconfigured"
        try:
            async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as client:
                response = await client.get(
                    f"{self.url.rstrip('/')}/rest/v1/broker_connections",
                    params={"select": "id,verified_at,emergency_stopped_at,session_lease_id", "limit": 0},
                    headers=self.headers,
                )
                response.raise_for_status()
                if response.json() != []:
                    return "unavailable"
                ledger = await client.get(
                    f"{self.url.rstrip('/')}/rest/v1/trades",
                    params={"select": "id,order_state,order_key,owner_id,account_session_lease_id", "limit": 0},
                    headers=self.headers,
                )
                ledger.raise_for_status()
                return "reachable" if ledger.json() == [] else "unavailable"
        except (httpx.HTTPError, ValueError, TypeError):
            return "unavailable"

    def save_trade(self, trade: Dict[str, Any]) -> bool:
        payload = {
            "market": trade.get("market", ""),
            "type": trade.get("type", ""),
            "direction": trade.get("direction", ""),
            "amount": float(trade.get("amount", 0)),
            "confidence": float(trade.get("confidence", 0)),
            "reason": trade.get("reason"),
            "entry_price": float(trade.get("entry_price", 0)),
            "entry_time": trade.get("entry_time", datetime.now().isoformat()),
            "exit_time": trade.get("exit_time"),
            "profit": trade.get("profit"),
            "contract_id": trade.get("contract_id"),
        }
        result = self._request("POST", "trades", payload)
        return result is not None

    def get_recent_trades(self, limit: int = 20) -> List[Dict[str, Any]]:
        params = f"?owner_id=is.null&order=entry_time.desc&limit={limit}"
        result = self._request("GET", "trades", params=params)
        return result or []

    def update_statistics(self, stats: Dict[str, Any]) -> bool:
        payload = {
            "total_trades": stats.get("total_trades", 0),
            "wins": stats.get("wins", 0),
            "losses": stats.get("losses", 0),
            "win_rate": stats.get("win_rate", 0),
            "total_profit": stats.get("total_profit", 0),
            "session_pnl": stats.get("session_pnl", 0),
            "best_trade": stats.get("best_trade", 0),
            "worst_trade": stats.get("worst_trade", 0),
            "avg_win": stats.get("avg_win", 0),
            "avg_loss": stats.get("avg_loss", 0),
            "updated_at": datetime.now().isoformat(),
        }
        result = self._request("PATCH", "trade_statistics", payload, "?id=eq.1")
        return result is not None

    def get_statistics(self) -> Optional[Dict[str, Any]]:
        result = self._request("GET", "trade_statistics", params="?id=eq.1")
        if result and len(result) > 0:
            return dict(result[0])
        return None

    def save_performance_metric(self, metric_name: str, metric_value: float) -> bool:
        payload = {
            "metric_name": metric_name,
            "metric_value": metric_value,
            "timestamp": datetime.now().isoformat(),
        }
        result = self._request("POST", "performance_metrics", payload)
        return result is not None

    def log_audit(self, action: str, actor: str, ip_address: Optional[str] = None,
                  details: Optional[Dict[str, Any]] = None) -> bool:
        payload = {
            "action": action,
            "actor": actor,
            "ip_address": ip_address,
            "details": details or {},
            "timestamp": datetime.now().isoformat(),
        }
        result = self._request("POST", "audit_log", payload)
        return result is not None

    def get_settings(self) -> Optional[Dict[str, Any]]:
        result = self._request("GET", "system_settings", params="?id=eq.1")
        if result and len(result) > 0:
            return dict(result[0])
        return None

    def update_settings(self, updates: Dict[str, Any]) -> bool:
        updates["updated_at"] = datetime.now().isoformat()
        result = self._request("PATCH", "system_settings", updates, "?id=eq.1")
        return result is not None
