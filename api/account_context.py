"""Read-only Deriv account verification, scoped to the authenticated SmartPip user.

Discovery uses GET /trading/v1/options/accounts. No broker credentials are
retained, no execute permissions granted, no customer trading socket opened.
Snapshots expire; a restart intentionally requires reverification.
"""
import asyncio
import math
import os
import time
from datetime import datetime, timezone
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr

TTL = 300
MAX_SNAPSHOTS = 1000


class DiscoveryRequest(BaseModel):
    token: SecretStr = Field(min_length=1, max_length=4096)


class SelectRequest(BaseModel):
    account_id: str = Field(min_length=1, max_length=100)


class Account(BaseModel):
    account_id: str
    account_type: Literal["demo", "real"]
    currency: str
    balance: float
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
        if any(not math.isfinite(account.balance) or not account.account_id for account in accounts):
            raise ValueError("Invalid account")
        return accounts
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise HTTPException(502, "Unable to verify accounts with Deriv") from None


def setup_account_routes(app: FastAPI):
    snapshots: dict = {}
    lock = asyncio.Lock()

    def principal(request: Request):
        user = getattr(request.state, "smartpip_user_id", None)
        if not user:
            raise HTTPException(401, "Authentication required")
        return user

    def context(uid):
        now = time.time()
        snapshot = snapshots.get(uid)
        if snapshot and snapshot["expires"] <= now:
            snapshots.pop(uid, None)
            snapshot = None
        return {
            "mode": "account_preview" if snapshot else "public_preview",
            "accounts": [a.model_dump() for a in snapshot["accounts"]] if snapshot else [],
            "selected_account_id": snapshot["selected"] if snapshot else None,
            "verified_at": snapshot["verified_at"] if snapshot else None,
            "expires_at": datetime.fromtimestamp(snapshot["expires"], timezone.utc).isoformat() if snapshot else None,
            "broker_session_connected": False,
            "execution_allowed": False,
            "automation_state": "STOPPED",
            "reason": "Broker execution not certified; verified account balances are snapshots, not live trading sessions.",
        }

    @app.get("/api/account-context")
    async def current(request: Request):
        async with lock:
            return context(principal(request))

    @app.post("/api/account-context/discover")
    async def discover(payload: DiscoveryRequest, request: Request):
        uid = principal(request)
        # Authenticate against the broker; no account IDs or balances from the client.
        accounts = await discover_accounts(payload.token.get_secret_value())
        async with lock:
            now = time.time()
            for key in list(snapshots):
                if snapshots[key]["expires"] <= now:
                    del snapshots[key]
            if uid not in snapshots and len(snapshots) >= MAX_SNAPSHOTS:
                raise HTTPException(503, "Account verification capacity reached")
            snapshots[uid] = {"accounts": accounts, "selected": None, "expires": now + TTL,
                              "verified_at": datetime.fromtimestamp(now, timezone.utc).isoformat()}
            return context(uid)

    @app.post("/api/account-context/select")
    async def select(payload: SelectRequest, request: Request):
        uid = principal(request)
        async with lock:
            available = context(uid)
            if not any(a["account_id"] == payload.account_id and a["status"] == "active" for a in available["accounts"]):
                raise HTTPException(403, "Account is not currently verified for this user")
            snapshots[uid]["selected"] = payload.account_id
            return context(uid)

    @app.post("/api/account-context/disconnect")
    async def disconnect(request: Request):
        async with lock:
            uid = principal(request)
            snapshots.pop(uid, None)
            return context(uid)
