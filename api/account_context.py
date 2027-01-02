"""Read-only Deriv account verification, scoped to the authenticated SmartPip user.

Discovery uses GET /trading/v1/options/accounts. No broker credentials are
retained, no execute permissions granted, no customer trading socket opened.
Verified snapshots and selections are durable, scoped and expiring. No live broker session is established.
"""
import math
import os
from datetime import datetime
from typing import Literal
from uuid import UUID

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, Field, SecretStr, ValidationError
from database.supabase_manager import SupabaseManager



class DiscoveryRequest(BaseModel):
    token: SecretStr = Field(min_length=1, max_length=4096)


class SelectRequest(BaseModel):
    account_id: str = Field(min_length=1, max_length=100)


class RiskPreferences(BaseModel):
    max_stake: float = Field(gt=0, le=1000000, allow_inf_nan=False)
    daily_loss_limit: float = Field(ge=0, le=1000000, allow_inf_nan=False)
    max_open_contracts: int = Field(ge=1, le=20, strict=True)
    max_trades_per_hour: int = Field(ge=1, le=100, strict=True)
    cooldown_seconds: int = Field(ge=0, le=86400, strict=True)


class RiskRequest(SelectRequest):
    risk: RiskPreferences


class Account(BaseModel):
    account_id: str = Field(min_length=1, max_length=100)
    account_type: Literal["demo", "real"]
    currency: str = Field(pattern=r"^[A-Z0-9]{2,12}$")
    balance: float = Field(allow_inf_nan=False, ge=-1e15, le=1e15)
    status: Literal["active", "inactive"]


async def discover_accounts(token: str):
    # fixed official origin; the browser cannot choose a destination
    app_id = os.getenv("DERIV_APP_ID", "")
    if not app_id:
        raise HTTPException(503, "Deriv application is not configured")
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            response = await client.get(
                "https://api.derivws.com/trading/v1/options/accounts",
                headers={"Authorization": f"Bearer {token}", "Deriv-App-ID": app_id},
            )
        if response.status_code in (401, 403):
            raise HTTPException(403, "Deriv did not authorize account discovery")
        response.raise_for_status()
        rows = response.json()["data"]
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError("Invalid accounts")
        accounts = [Account.model_validate(row) for row in rows]
        if len({account.account_id for account in accounts}) != len(accounts) or any(not math.isfinite(account.balance) for account in accounts):
            raise ValueError("Invalid account")
        return accounts
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise HTTPException(502, "Unable to verify accounts with Deriv") from None


class StoredContext(BaseModel):
    accounts: list[Account]
    selected_account_id: str | None
    verified_at: datetime | None
    expires_at: datetime | None
    revision: int = Field(ge=0)
    risk: RiskPreferences | None = None
    emergency_stopped_at: datetime | None = None


class LedgerOrder(BaseModel):
    order_key: UUID
    market: str
    contract_type: str
    direction: str
    order_state: Literal["requested", "submitted", "open", "settled", "rejected", "expired", "reconciliation_required"]
    requested_stake: float = Field(gt=0, allow_inf_nan=False)
    quoted_stake: float = Field(gt=0, allow_inf_nan=False)
    accepted_stake: float | None = Field(ge=0, allow_inf_nan=False)
    potential_payout: float = Field(gt=0, allow_inf_nan=False)
    actual_payout: float | None = Field(ge=0, allow_inf_nan=False)
    profit: float | None = Field(allow_inf_nan=False)
    contract_id: str | None
    requested_at: datetime
    submitted_at: datetime | None
    opened_at: datetime | None
    settled_at: datetime | None


class LedgerSnapshot(BaseModel):
    account_id: str
    environment: Literal["demo", "real"]
    currency: str
    revision: int = Field(ge=0)
    scope: Literal["recorded_orders_only"]
    broker_history_certified: Literal[False]
    total_orders: int = Field(ge=0)
    settled_orders: int = Field(ge=0)
    recorded_realized_pnl: float | None = Field(allow_inf_nan=False)
    known_open_exposure: float | None = Field(ge=0, allow_inf_nan=False)
    unresolved_submissions: int = Field(ge=0)
    orders: list[LedgerOrder] = Field(max_length=100)


def setup_account_routes(app: FastAPI, storage: SupabaseManager | None = None):
    # Dependency injection is for isolated tests. Production always goes through
    # the existing Supabase adapter; no process-local or mock fallback.
    store = storage if storage is not None else SupabaseManager()

    def principal(request: Request):
        user = getattr(request.state, "smartpip_user_id", None)
        if not user:
            raise HTTPException(401, "Authentication required")
        return user

    async def operation(action, uid, **kwargs):
        try:
            result = await store.account_context(action, uid, **kwargs)
        except (RuntimeError, ValueError, TypeError):
            raise HTTPException(503, "Account storage unavailable") from None
        code = result.get("error_code")
        if code == "account_not_verified":
            raise HTTPException(403, "Account is not currently verified for this user")
        if code in ("account_already_claimed", "stale_verification", "account_identity_changed"):
            # No other user's identity or account information is revealed.
            raise HTTPException(409, "Account verification conflict; disconnect and verify again")
        if code:
            raise HTTPException(502, "Account verification could not be stored")
        return result

    def context(result):
        try:
            snapshot = StoredContext.model_validate(result)
            if snapshot.selected_account_id is not None and not any(
                a.account_id == snapshot.selected_account_id and a.status == "active"
                for a in snapshot.accounts
            ):
                raise ValueError("Invalid selected account")
            if snapshot.accounts and (snapshot.verified_at is None or snapshot.expires_at is None):
                raise ValueError("Invalid verification window")
        except (ValidationError, ValueError):
            raise HTTPException(502, "Invalid account storage response") from None
        return {
            **snapshot.model_dump(mode="json"),
            "mode": "account_preview" if snapshot.accounts else "public_preview",
            "broker_session_connected": False,
            "execution_allowed": False,
            "automation_state": "EMERGENCY_STOPPED" if snapshot.emergency_stopped_at else "STOPPED",
            "reason": "Broker execution not certified; verified account balances are snapshots, not live trading sessions.",
        }

    @app.get("/api/account-context/orders")
    async def orders(request: Request, account_id: str = Query(min_length=1, max_length=100)):
        # Read only. No browser order creation/settlement endpoints exist in RC4.
        try:
            result = await store.order_ledger("list", principal(request), account_id)
        except (RuntimeError, ValueError, TypeError):
            raise HTTPException(503, "Order ledger unavailable") from None
        if result.get("error_code") == "account_not_verified":
            raise HTTPException(403, "Account is not currently verified for this user")
        if result.get("error_code"):
            raise HTTPException(502, "Order ledger unavailable")
        try:
            snapshot = LedgerSnapshot.model_validate(result)
            if snapshot.account_id != account_id:
                raise ValueError("Invalid account context")
        except (ValidationError, ValueError, TypeError):
            raise HTTPException(502, "Invalid order ledger response") from None
        return snapshot.model_dump(mode="json")

    @app.get("/api/account-context")
    async def current(request: Request):
        return context(await operation("get", principal(request)))

    @app.post("/api/account-context/discover")
    async def discover(payload: DiscoveryRequest, request: Request):
        uid = principal(request)
        # Transactionally invalidate prior verification before the broker call.
        # A later disconnect/verification supersedes this generation even across
        # process restarts. The broker token is never sent to storage.
        state = await operation("begin", uid)
        try:
            generation = str(UUID(state["generation"]))
        except (KeyError, ValueError, TypeError):
            raise HTTPException(502, "Invalid verification generation") from None
        accounts = await discover_accounts(payload.token.get_secret_value())
        return context(await operation("complete", uid, p_generation=generation,
                                       p_accounts=[a.model_dump(mode="json") for a in accounts]))

    @app.post("/api/account-context/select")
    async def select(payload: SelectRequest, request: Request):
        return context(await operation("select", principal(request), p_account_id=payload.account_id))

    @app.post("/api/account-context/disconnect")
    async def disconnect(request: Request):
        return context(await operation("disconnect", principal(request)))

    @app.post("/api/account-context/risk")
    async def risk(payload: RiskRequest, request: Request):
        return context(await operation("risk", principal(request), p_account_id=payload.account_id,
                                       p_risk=payload.risk.model_dump(mode="json")))

    @app.post("/api/account-context/emergency-stop")
    async def emergency_stop(payload: SelectRequest, request: Request):
        return context(await operation("emergency_stop", principal(request), p_account_id=payload.account_id))

    @app.post("/api/account-context/reset-stop")
    async def reset_stop(payload: SelectRequest, request: Request):
        return context(await operation("reset_stop", principal(request), p_account_id=payload.account_id))
