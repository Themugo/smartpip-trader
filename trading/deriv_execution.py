"""Canonical Deriv options execution adapter.

Live orders follow the broker lifecycle: proposal -> buy -> proposal_open_contract.
The adapter never reads directly from the shared websocket; all messages are
correlated by DerivConnection.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, asdict
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

DIGIT_TYPES = {
    "DIGITMATCH", "DIGITDIFF", "DIGITOVER", "DIGITUNDER", "DIGITEVEN", "DIGITODD",
}
DIRECTION_TYPES = {"CALL", "PUT", "RISEFALL", "RISE", "FALL"}


@dataclass(frozen=True)
class DerivProposal:
    id: str
    ask_price: float
    payout: float
    spot: Optional[float]
    proposal_raw: Dict[str, Any]

    @property
    def gross_return_multiple(self) -> float:
        return self.payout / self.ask_price if self.ask_price > 0 else 0.0

    @property
    def profit_multiple(self) -> float:
        return self.gross_return_multiple - 1.0


@dataclass(frozen=True)
class DerivTrade:
    contract_id: str
    proposal_id: str
    symbol: str
    contract_type: str
    amount: float
    buy_price: float
    payout: float
    entry_spot: Optional[float]
    opened_at: float
    raw: Dict[str, Any]


def expected_value_per_stake(win_probability: float, payout: float, stake: float) -> float:
    """Expected P&L in account currency using the broker quote.

    ``payout`` is treated as gross settlement and ``stake`` as the buy price.
    EV = p * payout - stake.
    """
    p = max(0.0, min(1.0, float(win_probability)))
    s = max(0.0, float(stake))
    return p * float(payout) - s


def required_win_probability(payout: float, stake: float) -> float:
    """Break-even win probability for a gross payout quote."""
    if payout <= 0:
        return 1.0
    return min(1.0, max(0.0, stake / payout))


class DerivExecutionAdapter:
    """One canonical execution adapter for the live trading system."""

    def __init__(self, connection, read_only: bool = False, quote_ttl_seconds: float = 10.0):
        self.connection = connection
        self.read_only = read_only
        self._open_contracts: Dict[str, DerivTrade] = {}
        self._contract_accounts: Dict[str, Any] = {}
        self._sell_pending = set()
        self._contract_waiters: Dict[str, asyncio.Event] = {}
        self._contract_latest: Dict[str, Dict[str, Any]] = {}
        self._handlers_registered = False
        if not math.isfinite(quote_ttl_seconds) or not 0 < quote_ttl_seconds <= 30:
            raise ValueError("Invalid quote lifetime")
        self._quote_ttl = quote_ttl_seconds
        self._issued_quotes = {}
        self._used_quotes = set()
        self._reconciliation_required = False

    @property
    def reconciliation_required(self) -> bool:
        """An ambiguous submission may have succeeded. No new order until independently reconciled."""
        return self._reconciliation_required

    def _session_identity(self):
        return (getattr(self.connection, "account_id", None),
                getattr(self.connection, "session_generation", None),
                id(getattr(self.connection, "websocket", self.connection)))


    async def _ensure_handlers(self):
        if self._handlers_registered:
            return
        self.connection.add_handler("proposal_open_contract", self._on_contract_update)
        self._handlers_registered = True

    async def _on_contract_update(self, message: Dict[str, Any]):
        contract = message.get("proposal_open_contract") or {}
        cid = str(contract.get("contract_id")) if contract.get("contract_id") is not None else None
        if not cid or cid not in self._open_contracts:
            return
        if self._contract_accounts.get(cid) != getattr(self.connection, "account_id", None):
            self._reconciliation_required = True
            return
        self._contract_latest[cid] = contract
        if cid in self._contract_waiters and self._is_terminal(contract):
            self._contract_waiters[cid].set()

    @staticmethod
    def _is_terminal(contract: Dict[str, Any]) -> bool:
        if contract.get("is_sold") in (1, True):
            return True
        status = str(contract.get("status", "")).lower()
        return status in {"won", "lost", "sold", "expired"}

    async def get_proposal(
        self,
        *,
        symbol: str,
        contract_type: str,
        amount: float,
        currency: str,
        duration: int,
        duration_unit: str,
        barrier: Optional[str] = None,
        prediction: Optional[str] = None,
        timeout: float = 8.0,
    ) -> DerivProposal:
        if not self.connection.authorized:
            raise PermissionError("Deriv session is not authorized")
        if not math.isfinite(amount) or amount <= 0:
            raise ValueError("Trade amount must be finite and positive")
        if self._reconciliation_required:
            raise PermissionError("Previous submission requires reconciliation")
        if duration <= 0:
            raise ValueError("Duration must be positive")
        payload: Dict[str, Any] = {
            "proposal": 1,
            "amount": float(amount),
            "basis": "stake",
            "contract_type": contract_type.upper(),
            "currency": currency,
            "duration": int(duration),
            "duration_unit": duration_unit,
            "underlying_symbol": symbol,
        }
        if barrier is not None:
            payload["barrier"] = str(barrier)
        if prediction is not None:
            payload["prediction"] = str(prediction)
        session = self._session_identity()
        response = await self.connection.request(payload, timeout=timeout)
        if session != self._session_identity() or not self.connection.authorized:
            raise PermissionError("Broker session changed during quote")
        if response.get("error"):
            raise RuntimeError("Broker rejected proposal")
        proposal = response.get("proposal") or {}
        proposal_id = proposal.get("id")
        if proposal_id is None:
            raise RuntimeError("Deriv returned no proposal id")
        ask = float(proposal.get("ask_price", proposal.get("display_value", 0)) or 0)
        payout = float(proposal.get("payout", 0) or 0)
        if not all(math.isfinite(v) and v > 0 for v in (ask, payout)) or ask > amount + 1e-9:
            raise RuntimeError("Deriv proposal returned unusable pricing")
        for key, expected in (("underlying_symbol", symbol), ("contract_type", contract_type.upper()), ("currency", currency)):
            if proposal.get(key) is not None and str(proposal[key]) != expected:
                raise RuntimeError("Broker quote context mismatch")
        spot = float(proposal["spot"]) if proposal.get("spot") is not None else None
        if spot is not None and not math.isfinite(spot):
            raise RuntimeError("Broker quote spot invalid")
        # A quote is bound to this adapter/session and expires by monotonic clock.
        now = time.monotonic()
        self._issued_quotes = {key: value for key, value in self._issued_quotes.items() if value[1] > now}
        if len(self._issued_quotes) >= 1000 or len(self._used_quotes) >= 10000:
            raise RuntimeError("Quote capacity reached; reconciliation required")
        if str(proposal_id) in self._used_quotes or str(proposal_id) in self._issued_quotes:
            raise RuntimeError("Broker returned a duplicate proposal identifier")
        issued = DerivProposal(id=str(proposal_id), ask_price=ask, payout=payout, spot=spot, proposal_raw=dict(proposal))
        self._issued_quotes[issued.id] = (issued, now + self._quote_ttl, session, symbol, contract_type.upper(), currency)
        return issued

    def quote_expires_at(self, proposal: DerivProposal) -> float:
        quote = self._issued_quotes.get(proposal.id)
        if quote is None or quote[0] is not proposal or quote[2] != self._session_identity():
            raise PermissionError("Quote is not bound to current session")
        return time.time() + max(0.0, quote[1] - time.monotonic())

    async def buy(self, proposal: DerivProposal, max_price: Optional[float] = None, timeout: float = 8.0) -> DerivTrade:
        if self.read_only:
            raise PermissionError("Broker execution is not certified")
        if self._reconciliation_required:
            raise PermissionError("Previous submission requires reconciliation")
        if not self.connection.authorized:
            raise PermissionError("Deriv session is not authorized")
        quote = self._issued_quotes.get(proposal.id)
        if quote is None or quote[0] is not proposal or proposal.id in self._used_quotes:
            raise PermissionError("Quote was not issued by this session or was already used")
        _, expires, session, symbol, contract_type, currency = quote
        if time.monotonic() >= expires or session != self._session_identity():
            self._issued_quotes.pop(proposal.id, None)
            raise PermissionError("Quote expired or broker session changed")
        price = float(max_price if max_price is not None else proposal.ask_price)
        if not math.isfinite(price) or price <= 0 or price > proposal.ask_price + 1e-12:
            raise ValueError("Invalid buy price")
        # Consume before the first await. A timeout/cancellation/invalid ack may
        # represent a successful purchase; block all further purchases on this
        # adapter, not merely retries of the same proposal.
        self._used_quotes.add(proposal.id)
        self._issued_quotes.pop(proposal.id, None)
        self._reconciliation_required = True
        await self._ensure_handlers()
        response = await self.connection.request({"buy": proposal.id, "price": price}, timeout=timeout)
        if session != self._session_identity():
            raise RuntimeError("Broker session changed during submission; reconcile")
        if response.get("error"):
            # Explicit correlated broker rejection; never retry the consumed quote.
            self._reconciliation_required = False
            raise RuntimeError("Broker rejected purchase")
        buy = response.get("buy") or {}
        cid = buy.get("contract_id")
        if cid is None or str(cid) in self._open_contracts:
            raise RuntimeError("Broker acknowledgement requires reconciliation")
        for key, expected in (("underlying_symbol",symbol),("contract_type",contract_type),("currency",currency)):
            if buy.get(key) is not None and str(buy[key]) != expected:
                raise RuntimeError("Broker acknowledgement context mismatch; reconcile")
        # Only broker-confirmed monetary values are accepted. Missing settlement
        # data is not inferred from the prior quote.
        accepted_price = float(buy.get("buy_price", float("nan")))
        accepted_payout = float(buy.get("payout", float("nan")))
        if not all(math.isfinite(v) and v > 0 for v in (accepted_price,accepted_payout)) or accepted_price > price + 1e-9:
            raise RuntimeError("Invalid broker acknowledgement; reconcile")
        entry_spot = float(buy["spot"]) if buy.get("spot") is not None else None
        if entry_spot is not None and not math.isfinite(entry_spot):
            raise RuntimeError("Invalid broker entry spot; reconcile")
        trade = DerivTrade(
            contract_id=str(cid), proposal_id=proposal.id, symbol=symbol,
            contract_type=contract_type, amount=price, buy_price=accepted_price,
            payout=accepted_payout, entry_spot=entry_spot, opened_at=time.time(), raw=buy,
        )
        self._open_contracts[trade.contract_id] = trade
        self._contract_accounts[trade.contract_id] = getattr(self.connection, "account_id", None)
        self._reconciliation_required = False
        return trade

    async def watch_contract(self, contract_id: str, timeout: Optional[float] = None) -> Dict[str, Any]:
        cid = str(contract_id)
        if cid not in self._open_contracts or self._contract_accounts.get(cid) != getattr(self.connection, "account_id", None):
            raise PermissionError("Contract is not owned by this broker account")
        await self._ensure_handlers()
        try:
            # Register before subscribing so a terminal push arriving first is
            # not overwritten by the initial, older open-state response.
            event = self._contract_waiters.setdefault(cid, asyncio.Event())
            response = await self.connection.request(
                {"proposal_open_contract": 1, "contract_id": int(cid) if cid.isdigit() else cid, "subscribe": 1},
                timeout=8.0,
            )
            if response.get("error"):
                raise RuntimeError("Broker rejected contract subscription")
            contract = response.get("proposal_open_contract") or {}
            if str(contract.get("contract_id")) != cid:
                raise RuntimeError("Contract response does not match requested contract")
            if not self._is_terminal(self._contract_latest.get(cid, {})):
                self._contract_latest[cid] = contract
            contract = self._contract_latest[cid]
            if not self._is_terminal(contract):
                if timeout is None:
                    await event.wait()
                else:
                    await asyncio.wait_for(event.wait(), timeout=timeout)
                contract = self._contract_latest.get(cid, {})
            if self._contract_accounts.get(cid) != getattr(self.connection, "account_id", None):
                raise RuntimeError("Broker account changed while monitoring")
            if str(contract.get("contract_id")) != cid or not self._is_terminal(contract):
                raise RuntimeError("Contract is not broker-confirmed settled")
            if not math.isfinite(float(contract.get("profit", float("nan")))):
                raise RuntimeError("Contract settlement amount unavailable")
            self._open_contracts.pop(cid, None)
            self._contract_accounts.pop(cid, None)
            self._contract_latest.pop(cid, None)
            self._sell_pending.discard(cid)
            return contract
        except BaseException:
            self._reconciliation_required = True
            raise
        finally:
            self._contract_waiters.pop(cid, None)

    async def read_settlement(self, *, contract_id: str, market: str, accepted_stake: float,
                              purchase_transaction_id: str) -> Optional[Dict[str, Any]]:
        """Read a durable owned contract after restart; caller supplies ledger identity.

        Require terminal contract evidence AND a matching scoped statement sale.
        No inference from quote payout, market direction, or entry timestamps.
        """
        from datetime import datetime, timezone
        cid = str(contract_id)
        session = self._session_identity()
        if not self.connection.authorized or not cid.isdigit():
            raise PermissionError("Verified broker contract required")
        response = await self.connection.request({"proposal_open_contract": 1, "contract_id": int(cid)})
        contract = response.get("proposal_open_contract") or {}
        if (response.get("error") or str(contract.get("contract_id")) != cid
            or contract.get("underlying_symbol") != market or session != self._session_identity()):
            raise RuntimeError("Contract evidence mismatch")
        if not self._is_terminal(contract):
            return None
        ids = contract.get("transaction_ids") or {}
        if str(ids.get("buy")) != purchase_transaction_id or ids.get("sell") is None:
            raise RuntimeError("Settlement transaction evidence unavailable")
        if not math.isclose(float(contract["buy_price"]), accepted_stake, rel_tol=0, abs_tol=1e-8):
            raise RuntimeError("Contract stake mismatch")
        sale_id = str(ids["sell"])
        statement = await self.connection.request({"statement": 1, "action_type": "sell", "limit": 100})
        if statement.get("error") or session != self._session_identity() or not self.connection.authorized:
            raise RuntimeError("Settlement statement unavailable")
        transactions = (statement.get("statement") or {}).get("transactions")
        if not isinstance(transactions, list) or len(transactions) > 100:
            raise RuntimeError("Invalid statement")
        matches = [tx for tx in transactions if str(tx.get("contract_id")) == cid
                   and str(tx.get("transaction_id")) == sale_id and tx.get("action_type") == "sell"]
        if len(matches) != 1:
            raise RuntimeError("Settlement statement evidence unavailable")
        tx = matches[0]
        if isinstance(tx.get("amount"), bool) or isinstance(tx.get("transaction_time"), bool):
            raise RuntimeError("Invalid statement values")
        amount, epoch = float(tx["amount"]), float(tx["transaction_time"])
        if (not math.isfinite(amount) or amount < 0 or not math.isfinite(epoch) or epoch <= 0
            or epoch > time.time()+5 or not math.isclose(amount,float(contract["sell_price"]),rel_tol=0,abs_tol=1e-8)
            or not math.isclose(amount-accepted_stake,float(contract["profit"]),rel_tol=0,abs_tol=1e-8)):
            raise RuntimeError("Inconsistent settlement evidence")
        return {"contract_id":cid,"transaction_id":sale_id,"actual_payout":amount,
                "settled_at":datetime.fromtimestamp(epoch,timezone.utc).isoformat()}

    async def sell(self, contract_id: str, price: float = 0.0, timeout: float = 8.0) -> Dict[str, Any]:
        if self.read_only:
            raise PermissionError("Broker execution is not certified")
        cid = str(contract_id)
        if (not self.connection.authorized or cid not in self._open_contracts
            or self._contract_accounts.get(cid) != getattr(self.connection, "account_id", None)):
            raise PermissionError("Contract is not owned by this broker account")
        if cid in self._sell_pending:
            raise PermissionError("Sale outcome requires reconciliation")
        if not math.isfinite(price) or price < 0:
            raise ValueError("Invalid sell price")
        self._sell_pending.add(cid)
        try:
            response = await self.connection.request({"sell": cid, "price": price}, timeout=timeout)
        except BaseException:
            self._reconciliation_required = True
            raise
        if response.get("error"):
            self._sell_pending.discard(cid)
            raise RuntimeError("Broker rejected sale")
        if not response.get("sell"):
            self._reconciliation_required = True
            raise RuntimeError("Sale acknowledgement requires reconciliation")
        # Do not clear exposure on a sale acknowledgement; wait for settlement.
        return response["sell"]

    def get_open_contracts(self) -> Dict[str, DerivTrade]:
        return dict(self._open_contracts)
