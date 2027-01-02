"""Account-scoped RC4 orchestration, not a second trading engine.

Production creates read-only OTP sessions. The internal order path is exercised
with explicit non-network fixture transports only; no HTTP execution route or
environment flag can enable it. Durable ledger remains the order authority.
"""
from __future__ import annotations

import asyncio
import math
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from ai_core.trade_approval import TradeApprover
from core.connection import DerivConnection
from trading.deriv_execution import DerivExecutionAdapter


logger = logging.getLogger(__name__)


class RuntimeUnavailable(RuntimeError):
    """Sanitized account runtime failure."""


@dataclass(frozen=True)
class Scope:
    user_id: str
    account_id: str
    environment: str
    currency: str
    revision: int
    expires: float


@dataclass
class Session:
    scope: Scope
    lease_id: str
    connection: Any
    adapter: DerivExecutionAdapter
    balance: float
    checked_at: float
    reconciliation: str = "waiting"


@dataclass(frozen=True)
class QualifiedIntent:
    """Server-owned qualification, never parsed from a customer HTTP payload."""
    order_key: UUID
    account_id: str
    account_revision: int
    currency: str
    market: str
    contract_type: str
    direction: str
    stake: float
    duration: int
    duration_unit: str
    probability: float
    risk_score: float
    model_version: str
    market_observed_at: float
    expires_at: float
    qualified: bool
    barrier: str | None = None


def _number(value):
    if isinstance(value, bool):
        raise RuntimeUnavailable("Invalid broker evidence")
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError):
        raise RuntimeUnavailable("Invalid broker evidence") from None
    if not math.isfinite(n):
        raise RuntimeUnavailable("Invalid broker evidence")
    return n


def _stamp(value):
    try:
        return datetime.fromtimestamp(_number(value), timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        raise RuntimeUnavailable("Invalid broker timestamp") from None


def _identifier(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not 1 <= len(str(value)) <= 200:
        raise RuntimeUnavailable("Missing broker evidence identifier")
    return str(value)


class AccountRuntime:
    """One bounded session per principal, with durable revision fencing."""

    def __init__(self, storage, *, connection_factory=None, fixture_execution=False):
        self.storage = storage
        self._fixture_execution = bool(fixture_execution and connection_factory is not None)
        self._factory = connection_factory or DerivConnection.for_verified_account
        self._available = connection_factory is not None or (os.getenv("SMARTPIP_BROKER_READONLY_SESSIONS_ENABLED", "").lower() == "true" and bool(os.getenv("DERIV_APP_ID")))
        self._instance_id = str(uuid4())
        self._sessions: dict[str, Session] = {}
        # Bounded locks: no unbounded per-request principal dictionary.
        self._locks = [asyncio.Lock() for _ in range(64)]
        self._capacity = asyncio.Lock()
        self._reserved = 0
        self._max_sessions = 32
        self._approver = TradeApprover()

    def _lock(self, user_id):
        return self._locks[hash(user_id) % len(self._locks)]

    @staticmethod
    def _scope(user_id, context, account_id=None):
        selected = context.get("selected_account_id")
        if not selected or (account_id is not None and selected != account_id):
            raise RuntimeUnavailable("Select a verified account")
        account = next((a for a in context.get("accounts", []) if a.get("account_id") == selected), None)
        try:
            expires_at = datetime.fromisoformat(context["expires_at"])
            if expires_at.tzinfo is None:
                raise ValueError("Missing timezone")
            expiry = expires_at.timestamp()
            revision = context["revision"]
            if (not account or account.get("status") != "active" or account.get("account_type") not in {"demo","real"}
                or not isinstance(revision, int) or isinstance(revision, bool) or revision < 0 or expiry <= time.time()):
                raise ValueError("Invalid account")
            return Scope(user_id, selected, account["account_type"], account["currency"], revision, expiry)
        except (KeyError, TypeError, ValueError, OverflowError):
            raise RuntimeUnavailable("Account verification expired or unavailable") from None

    async def _context(self, uid):
        result = await self.storage.account_context("get", uid)
        if not isinstance(result, dict) or result.get("error_code"):
            raise RuntimeUnavailable("Account context unavailable")
        return result

    async def _lease(self, scope, action, lease_id=None, **details):
        arguments = dict(details)
        if lease_id is not None:
            arguments.update(p_instance_id=self._instance_id, p_lease_id=lease_id)
        result = await self.storage.broker_session(
            action, scope.user_id, scope.account_id, scope.revision, **arguments)
        if not isinstance(result, dict) or result.get("error_code"):
            raise RuntimeUnavailable("Broker session lease unavailable or fenced")
        return result

    async def _release(self, scope, lease_id):
        # Best effort on outage. Database expiry fences a dead process; a late
        # release cannot remove a lease now owned by another instance.
        try:
            await self._lease(scope, "release", lease_id)
        except (RuntimeError, ValueError, TypeError, OSError):
            logger.warning("Broker session lease release unconfirmed; expiry applies")

    async def _close(self, uid):
        session = self._sessions.pop(uid, None)
        if session:
            try:
                await session.connection.close()
            finally:
                await self._release(session.scope, session.lease_id)

    async def revoke(self, uid, account_id, revision):
        async with self._lock(uid):
            scope = self._scope(uid, await self._context(uid), account_id)
            if scope.revision != revision:
                raise RuntimeUnavailable("Account selection changed; refresh")
            # Must persist revocation before acknowledging it, even when the
            # socket is hosted on another worker. No upstream revoke guessed.
            result = await self._lease(scope, "revoke")
            if result.get("released") is not True:
                raise RuntimeUnavailable("Session revocation unavailable")
            await self._close(uid)
            return await self._context(uid)

    async def invalidate(self, uid):
        async with self._lock(uid):
            await self._close(uid)

    async def close(self):
        for uid in list(self._sessions):
            await self.invalidate(uid)

    async def _assert_current(self, session):
        context = await self._context(session.scope.user_id)
        scope = self._scope(session.scope.user_id, context, session.scope.account_id)
        if (scope != session.scope or not session.connection.authorized
            or not session.connection.is_connected() or session.connection.account_id != scope.account_id):
            raise RuntimeUnavailable("Broker session no longer matches verified account")
        if (await self._lease(scope, "check", session.lease_id)).get("owned") is not True:
            raise RuntimeUnavailable("Broker session no longer owned")
        return context

    async def _balance(self, session):
        response = await session.connection.request({"balance": 1})
        data = response.get("balance")
        if response.get("error") or not isinstance(data, dict) or data.get("currency") != session.scope.currency:
            raise RuntimeUnavailable("Broker balance verification failed")
        if data.get("loginid") is not None and str(data["loginid"]) != session.scope.account_id:
            raise RuntimeUnavailable("Broker account mismatch")
        balance = _number(data.get("balance"))
        if balance < 0 or balance > 1e15:
            raise RuntimeUnavailable("Broker balance invalid")
        session.balance, session.checked_at = balance, time.time()

    async def _heartbeat(self, session):
        if (await self._lease(session.scope, "heartbeat", session.lease_id,
            p_balance=session.balance, p_reconciliation=session.reconciliation)).get("owned") is not True:
            raise RuntimeUnavailable("Broker session no longer owned")

    async def attach(self, uid, account_id, revision, token):
        if not self._available:
            raise RuntimeUnavailable("Read-only broker sessions have not been enabled")
        async with self._lock(uid):
            scope = self._scope(uid, await self._context(uid), account_id)
            if scope.revision != revision:
                raise RuntimeUnavailable("Account selection changed; refresh")
            await self._close(uid)
            async with self._capacity:
                if len(self._sessions) + self._reserved >= self._max_sessions:
                    raise RuntimeUnavailable("Broker session capacity reached")
                self._reserved += 1
            connection = None
            lease_id = str(uuid4())
            try:
                result = await self._lease(scope, "acquire", lease_id)
                if result.get("acquired") is not True:
                    raise RuntimeUnavailable("Broker session already owned")
                connection = self._factory(scope.account_id, scope.environment, token)
                # Actual brokerage transport is always read-only. Explicit fixture
                # injection may use the adapter purchase flow on a fake transport.
                fixture = self._fixture_execution and not isinstance(connection, DerivConnection)
                if not fixture and not connection.read_only:
                    raise RuntimeUnavailable("Read-only broker boundary required")
                if not await connection.connect_verified():
                    raise RuntimeUnavailable("Broker session unavailable")
                adapter = DerivExecutionAdapter(connection, read_only=not fixture)
                session = Session(scope, lease_id, connection, adapter, 0, 0)
                await self._assert_current(session)
                await self._balance(session)
                await self._assert_current(session)
                await self._heartbeat(session)
                self._sessions[uid] = session
                return await self._context(uid)
            except BaseException:
                try:
                    if connection is not None:
                        self._sessions.pop(uid, None)
                        await connection.close()
                finally:
                    # Also release an unacknowledged acquisition if the database
                    # committed before the response was lost. Exact IDs prevent
                    # releasing a competing owner.
                    await self._release(scope, lease_id)
                raise
            finally:
                async with self._capacity:
                    self._reserved -= 1

    async def status(self, uid, context):
        # Load the durable observation, not process-local socket state. A
        # load-balanced status request may hit a different worker.
        unavailable = {"broker_session_available": self._available, "broker_session_connected": False,
            "broker_session_state": "disconnected", "session_balance": None, "session_checked_at": None,
            "session_expires_at": None, "reconciliation_state": "unavailable"}
        if not self._available:
            return unavailable
        async with self._lock(uid):
            session = self._sessions.get(uid)
            try:
                scope = self._scope(uid, context)
                if session and (scope != session.scope or not session.connection.authorized
                    or not session.connection.is_connected() or time.time()-session.checked_at > 45):
                    await self._close(uid)
                    session = None
                if session:
                    try:
                        await self._assert_current(session)
                    except (RuntimeError, ValueError, TypeError, OSError):
                        # A stale local socket must not mask a newly acquired
                        # remote lease for the same current account revision.
                        await self._close(uid)
                        session = None
                result = await self._lease(scope, "status")
                state = result.get("state")
                if state not in {"connected", "connecting", "disconnected", "reauthorization_required"}:
                    raise RuntimeUnavailable("Invalid session state")
                connected = result.get("connected") is True
                if connected != (state == "connected"):
                    raise RuntimeUnavailable("Invalid session state")
                balance = _number(result.get("balance")) if connected else None
                if connected and (balance < 0 or balance > 1e15 or not result.get("checked_at")
                    or not result.get("expires_at") or result.get("reconciliation") not in {"waiting","checked","attention_required"}):
                    raise RuntimeUnavailable("Invalid session observation")
                return {**unavailable, "broker_session_connected": connected, "broker_session_state": state,
                    "session_balance": balance, "session_checked_at": result.get("checked_at") if connected else None,
                    "session_expires_at": result.get("expires_at"), "reconciliation_state": result.get("reconciliation") if connected else "unavailable"}
            except (RuntimeError, ValueError, TypeError, OSError):
                if session:
                    await self._close(uid)
                return unavailable

    async def _ledger(self, session, action, key=None, details=None):
        scope = session.scope
        arguments = {"p_details": {**(details or {}), "expected_revision": scope.revision,
            "lease_id": session.lease_id, "instance_id": self._instance_id}}
        if key is not None:
            arguments["p_order_key"] = str(key)
        result = await self.storage.order_ledger(action, scope.user_id, scope.account_id, **arguments)
        if not isinstance(result, dict) or result.get("error_code"):
            raise RuntimeUnavailable("Order ledger rejected operation")
        return result

    async def execute_qualified(self, uid, intent: QualifiedIntent):
        """Internal fixture-only integration of approver, ledger and adapter."""
        async with self._lock(uid):
            session = self._sessions.get(uid)
            if (not session or not self._fixture_execution or isinstance(session.connection, DerivConnection)
                or session.adapter.read_only or session.scope.environment != "demo"):
                raise RuntimeUnavailable("Customer execution remains disabled")
            context = await self._assert_current(session)
            risk = context.get("risk")
            now = time.time()
            if (not isinstance(intent, QualifiedIntent) or not intent.qualified or not intent.model_version
                or (intent.account_id,intent.account_revision,intent.currency)!=(session.scope.account_id,session.scope.revision,session.scope.currency)
                or not 0 <= now-intent.market_observed_at <= 15 or not now < intent.expires_at <= now+30
                or not isinstance(intent.duration, int) or isinstance(intent.duration, bool) or intent.duration <= 0 or intent.duration_unit not in {"t","s","m","h"}
                or not risk or context.get("emergency_stopped_at") or not 0 < intent.stake <= _number(risk["max_stake"])):
                raise RuntimeUnavailable("Decision not qualified")
            await self._balance(session)
            if intent.stake > session.balance:
                raise RuntimeUnavailable("Insufficient broker balance")
            await self._assert_current(session)
            quote = await session.adapter.get_proposal(symbol=intent.market, contract_type=intent.contract_type,
                amount=intent.stake, currency=session.scope.currency, duration=intent.duration,
                duration_unit=intent.duration_unit, barrier=intent.barrier)
            decision = self._approver.approve(win_probability=intent.probability, payout=quote.payout,
                stake=quote.ask_price, risk_score=intent.risk_score, model_ready=intent.qualified,
                market_data_fresh=0 <= time.time()-intent.market_observed_at <= 15 and time.time()<intent.expires_at)
            if not decision.approved:
                raise RuntimeUnavailable("Trade approval rejected")
            await self._assert_current(session)
            if time.time() >= intent.expires_at:
                raise RuntimeUnavailable("Decision expired")
            expires = min(intent.expires_at, time.time()+5, session.adapter.quote_expires_at(quote))
            reservation = await self._ledger(session,"request",intent.order_key,{
                "market":intent.market,"contract_type":intent.contract_type,"direction":intent.direction,
                "currency":session.scope.currency,"requested_stake":intent.stake,"quoted_stake":quote.ask_price,
                "potential_payout":quote.payout,"quote_id":quote.id,"quote_expires_at":_stamp(expires)})
            if reservation.get("duplicate") or reservation.get("state") != "requested":
                raise RuntimeUnavailable("Order already recorded")
            await self._assert_current(session)
            claim = await self._ledger(session,"submit",intent.order_key)
            if claim.get("claim_acquired") is not True:
                raise RuntimeUnavailable("Submission claim not acquired")
            # After claim, any failure (including cancellation or storage outage)
            # leaves durable submitted/ambiguous state; never retry the buy.
            try:
                await self._assert_current(session)
                if time.time() >= expires:
                    raise RuntimeUnavailable("Quote expired")
                trade = await session.adapter.buy(quote)
                await self._ledger(session,"acknowledge",intent.order_key,{
                    "contract_id":trade.contract_id,"transaction_id":_identifier(trade.raw.get("transaction_id")),
                    "accepted_stake":trade.buy_price,"entry_price":trade.entry_spot,
                    "opened_at":_stamp(trade.raw.get("purchase_time"))})
            except BaseException:
                try:
                    await self._ledger(session,"ambiguous",intent.order_key)
                except BaseException:
                    logger.warning("Order remains claimed; ledger reconciliation required")  # no credential/order payload
                    # durable submitted claim still prevents a repeat
                raise
            return {"order_key":str(intent.order_key),"state":"open"}

    async def reconcile(self, uid):
        """One bounded read-only pass. Unknown submissions are never guessed."""
        async with self._lock(uid):
            session = self._sessions.get(uid)
            if not session:
                return
            try:
                await self._assert_current(session)
                await self._balance(session)
                await self._heartbeat(session)
                pending = await self._ledger(session,"pending")
                scope = session.scope
                if any(pending.get(k) != v for k,v in {"account_id":scope.account_id,"environment":scope.environment,
                    "currency":scope.currency,"revision":scope.revision}.items()):
                    raise RuntimeUnavailable("Ledger scope mismatch")
                rows = pending.get("orders")
                if not isinstance(rows,list) or len(rows)>100:
                    raise RuntimeUnavailable("Invalid reconciliation queue")
                blocked = bool(pending.get("unresolved_submissions"))
                for row in rows[:20]:
                    await self._assert_current(session)
                    key = UUID(str(row["order_key"]))
                    if row["order_state"] in {"requested","submitted"}:
                        await self._ledger(session,"expire" if row["order_state"]=="requested" else "ambiguous",key)
                        blocked |= row["order_state"]=="submitted"
                        continue
                    if row["order_state"] != "open":
                        raise RuntimeUnavailable("Invalid order state")
                    try:
                        evidence = await session.adapter.read_settlement(
                            contract_id=_identifier(row["contract_id"]), market=row["market"],
                            accepted_stake=_number(row["accepted_stake"]),
                            purchase_transaction_id=_identifier(row["purchase_transaction_id"]))
                        if evidence is not None:
                            await self._assert_current(session)
                            await self._ledger(session,"settle",key,evidence)
                    except (RuntimeError, ValueError, TypeError, KeyError, TimeoutError, OSError, OverflowError):
                        blocked = True
                session.reconciliation = "attention_required" if blocked or len(rows)>20 else "checked"
                # A fresh broker observation, not a local timer, renews the lease.
                await self._assert_current(session)
                await self._balance(session)
                await self._heartbeat(session)
            except (RuntimeError, ValueError, TypeError, KeyError, TimeoutError, OSError, OverflowError):
                await self._close(uid)

    async def run(self):
        while True:
            limiter = asyncio.Semaphore(8)
            async def visit(uid):
                async with limiter:
                    try:
                        await asyncio.wait_for(self.reconcile(uid),timeout=30)
                    except (TimeoutError, RuntimeError, OSError):
                        await self.invalidate(uid)
                    except Exception:
                        logger.error("Account reconciliation worker failed; session closed")
                        await self.invalidate(uid)
            await asyncio.gather(*(visit(uid) for uid in list(self._sessions)))
            await asyncio.sleep(10)
