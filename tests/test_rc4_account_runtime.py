"""Non-executing fixtures for the real account runtime and canonical adapter.

No credentials, broker network, real account or database are used. SQL role and
atomicity constraints are exercised separately in qa/rc4-db-assertions.sql.
"""
import asyncio
import copy
import time
from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.account_context import setup_account_routes
from core.connection import DerivConnection
from security.runtime_access import RuntimeAccessMiddleware
from trading.account_runtime import AccountRuntime, QualifiedIntent, RuntimeUnavailable


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


class LedgerFixture:
    def __init__(self):
        now = time.time()
        self.contexts = {
            uid: {"accounts":[{"account_id":account,"account_type":env,"currency":"USD",
                               "balance":1000,"status":"active"}],
                  "selected_account_id":account,"revision":7,"verified_at":iso(now),
                  "expires_at":iso(now+300),"risk":{"max_stake":2,"daily_loss_limit":5,
                  "max_open_contracts":2,"max_trades_per_hour":10,"cooldown_seconds":0},
                  "emergency_stopped_at":None}
            for uid,account,env in [("a","demo-a","demo"),("b","demo-b","demo"),("r","real-r","real")]
        }
        self.orders = {}
        self.actions = []
        self.fail_ack = False
        self.leases = {}
        self.lease_time_offset = 0

    async def account_context(self, action, uid, **kwargs):
        self.actions.append((action,uid,kwargs))
        state = self.contexts[uid]
        if action == "disconnect":
            state.update(accounts=[], selected_account_id=None, revision=state["revision"]+1,
                         verified_at=None,expires_at=None)
        return copy.deepcopy(state)

    async def broker_session(self, action, uid, aid, revision, **kwargs):
        self.actions.append((action,uid,copy.deepcopy(kwargs)))
        ctx=self.contexts[uid]
        key=(uid,aid)
        lease=self.leases.get(key)
        current=ctx["selected_account_id"]==aid and ctx["revision"]==revision
        now=time.time()+self.lease_time_offset
        live=current and lease and lease["revision"]==revision and lease["expiry"]>now
        owned=lease and lease["revision"]==revision and lease["id"]==kwargs.get("p_lease_id") and lease["instance"]==kwargs.get("p_instance_id")
        if action=="release":
            if owned: self.leases.pop(key,None)
            return {"released":bool(owned)}
        if not current: return {"error_code":"stale_session_revision"}
        if action=="acquire":
            if live: return {"error_code":"session_owned"}
            self.leases[key]={"revision":revision,"id":kwargs["p_lease_id"],"instance":kwargs["p_instance_id"],"expiry":now+40,"checked":None}
            return {"acquired":True}
        if action in ("check","heartbeat"):
            if not (live and owned): return {"error_code":"session_fenced"}
            if action=="heartbeat":
                lease.update(expiry=now+45,checked=now,balance=kwargs["p_balance"],reconciliation=kwargs["p_reconciliation"])
            return {"owned":True}
        if action=="revoke":
            ctx["revision"]+=1
            self.leases.pop(key,None)
            return {"released":True}
        if action=="status":
            connected=bool(live and lease["checked"] and lease["checked"]>now-45)
            state="connected" if connected else "connecting" if live else "reauthorization_required" if lease and lease["revision"]==revision else "disconnected"
            return {"connected":connected,"state":state,"balance":lease["balance"] if connected else None,
                    "checked_at":iso(lease["checked"]) if connected else None,"expires_at":iso(lease["expiry"]) if live else None,
                    "reconciliation":lease["reconciliation"] if connected else "unavailable"}
        raise AssertionError(action)

    async def order_ledger(self, action, uid, aid, *, p_details, p_order_key=None):
        self.actions.append((action,uid,copy.deepcopy(p_details)))
        ctx = self.contexts[uid]
        if aid != ctx["selected_account_id"]:
            return {"error_code":"account_not_verified"}
        if action in ("request","submit","pending") and p_details["expected_revision"] != ctx["revision"]:
            return {"error_code":"stale_session_revision"}
        if action in ("request","submit","pending"):
            lease=self.leases.get((uid,aid))
            if not lease or lease["revision"]!=ctx["revision"] or lease["expiry"]<=time.time()+self.lease_time_offset or lease["id"]!=p_details["lease_id"] or lease["instance"]!=p_details["instance_id"] or lease["checked"] is None:
                return {"error_code":"session_fenced"}
        records = [row for (u,a,_),row in self.orders.items() if (u,a)==(uid,aid)]
        if action == "pending":
            return {"account_id":aid,"environment":ctx["accounts"][0]["account_type"],
                    "currency":"USD","revision":ctx["revision"],
                    "unresolved_submissions":sum(r["order_state"] in ("submitted","reconciliation_required") for r in records),
                    "orders":[copy.deepcopy(r) for r in records if r["order_state"] in ("open","submitted")]}
        key = (uid,aid,p_order_key)
        row = self.orders.get(key)
        if action == "request":
            if row:
                return {"state":row["order_state"],"duplicate":True}
            self.orders[key] = {"order_key":p_order_key,"market":p_details["market"],
                                "contract_type":p_details["contract_type"],"order_state":"requested"}
            return {"state":"requested","duplicate":False}
        if action == "submit":
            if (not row or row["order_state"]!="requested" or ctx["emergency_stopped_at"]
                or any(r["order_state"] in ("submitted","reconciliation_required") for r in records)):
                return {"error_code":"blocked"}
            row["order_state"]="submitted"
            return {"claim_acquired":True}
        if action == "acknowledge":
            if self.fail_ack:
                raise RuntimeError("fixture storage outage")
            row.update(order_state="open",contract_id=p_details["contract_id"],
                       accepted_stake=p_details["accepted_stake"],purchase_transaction_id=p_details["transaction_id"])
        elif action == "settle":
            row.update(order_state="settled",actual_payout=p_details["actual_payout"],settled_at=p_details["settled_at"])
        elif action == "ambiguous":
            row["order_state"]="reconciliation_required"
        return {"state":row["order_state"]}


class SocketFixture:
    def __init__(self, account_id, env, token, *, mismatch=False, fail_buy=False):
        self.account_id = account_id
        self.environment = env
        self.authorized = False
        self.read_only = True
        self.session_generation = 1
        self.websocket = self
        self.messages = []
        self.fail_buy=fail_buy
        self.mismatch=mismatch
        self.terminal=True
        self.invalid_statement=False
        self.counter=0

    async def connect_verified(self):
        self.authorized=True
        return True

    def is_connected(self):
        return self.authorized

    async def close(self):
        self.authorized=False

    def add_handler(self, *_):
        pass

    async def request(self, payload, **_):
        self.messages.append(payload)
        if "balance" in payload:
            return {"balance":{"currency":"EUR" if self.mismatch else "USD","balance":1000}}
        if "proposal" in payload:
            self.counter+=1
            return {"proposal":{"id":f"quote-{self.counter}","ask_price":1,"payout":2,
                                "underlying_symbol":payload["underlying_symbol"]}}
        if "buy" in payload:
            if self.fail_buy:
                raise TimeoutError("fixture ambiguous acknowledgement")
            return {"buy":{"contract_id":123,"transaction_id":456,"purchase_time":int(time.time()),
                           "buy_price":1,"payout":2}}
        if "proposal_open_contract" in payload:
            return {"proposal_open_contract":{"contract_id":123,"underlying_symbol":"R_100",
                "status":"won" if self.terminal else "open","buy_price":"1","sell_price":"2","profit":"1",
                "transaction_ids":{"buy":456,"sell":789}}}
        if "statement" in payload:
            return {"statement":{"transactions":[{"contract_id":999 if self.invalid_statement else 123,
                "transaction_id":789,"action_type":"sell","amount":2,"transaction_time":int(time.time())}]}}
        raise AssertionError("Unexpected broker request")


def intent(**overrides):
    now=time.time()
    value=QualifiedIntent(uuid4(),"demo-a",7,"USD","R_100","CALL","RISE",1,5,"t",
                          .8,5,"fixture-v1",now,now+15,True)
    return replace(value,**overrides)


@pytest.mark.asyncio
async def test_session_principal_revision_and_real_execution_lock():
    storage=LedgerFixture()
    made=[]
    def factory(*args):
        made.append(SocketFixture(*args))
        return made[-1]
    runtime=AccountRuntime(storage,connection_factory=factory,fixture_execution=True)
    with pytest.raises(RuntimeUnavailable):
        await runtime.attach("b","demo-a",7,"fixture")
    with pytest.raises(RuntimeUnavailable):
        await runtime.attach("a","demo-a",6,"fixture")
    assert made==[]
    await runtime.attach("a","demo-a",7,"fixture")
    assert (await runtime.status("a",storage.contexts["a"]))["broker_session_connected"]
    assert not (await runtime.status("b",storage.contexts["b"]))["broker_session_connected"]
    storage.contexts["a"]["revision"]+=1
    assert not (await runtime.status("a",storage.contexts["a"]))["broker_session_connected"]
    assert not made[0].authorized
    await runtime.attach("r","real-r",7,"fixture")
    with pytest.raises(RuntimeUnavailable):
        await runtime.execute_qualified("r",intent(account_id="real-r"))
    assert not any("buy" in message for message in made[-1].messages)
    assert all("token" not in repr(action) for action in storage.actions)
    await runtime.close()


@pytest.mark.asyncio
async def test_canonical_fixture_lifecycle_and_readonly_restart_reconciliation():
    storage=LedgerFixture()
    runtime=AccountRuntime(storage,connection_factory=SocketFixture,fixture_execution=True)
    await runtime.attach("a","demo-a",7,"fixture")
    order=intent()
    assert await runtime.execute_qualified("a",order)=={"order_key":str(order.order_key),"state":"open"}
    with pytest.raises(RuntimeUnavailable):
        await runtime.execute_qualified("a",order)
    assert sum("buy" in m for m in runtime._sessions["a"].connection.messages)==1
    await runtime.close()
    # Restart has no local adapter open-contract state. Reconcile from durable record.
    restarted=AccountRuntime(storage,connection_factory=SocketFixture)
    await restarted.attach("a","demo-a",7,"fixture")
    with pytest.raises(RuntimeUnavailable):
        await restarted.execute_qualified("a",intent())
    await restarted.reconcile("a")
    row=storage.orders[("a","demo-a",str(order.order_key))]
    assert row["order_state"]=="settled" and row["actual_payout"]==2
    assert all("buy" not in m for m in restarted._sessions["a"].connection.messages)
    await restarted.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("storage_outage",[False,True])
async def test_ambiguous_submission_remains_blocked_after_restart(storage_outage):
    storage=LedgerFixture()
    storage.fail_ack=storage_outage
    runtime=AccountRuntime(storage,connection_factory=lambda *a:SocketFixture(*a,fail_buy=not storage_outage),fixture_execution=True)
    await runtime.attach("a","demo-a",7,"fixture")
    order=intent()
    with pytest.raises((RuntimeError,TimeoutError)):
        await runtime.execute_qualified("a",order)
    assert storage.orders[("a","demo-a",str(order.order_key))]["order_state"]=="reconciliation_required"
    await runtime.close()
    restart=AccountRuntime(storage,connection_factory=SocketFixture,fixture_execution=True)
    await restart.attach("a","demo-a",7,"fixture")
    with pytest.raises(RuntimeUnavailable):
        await restart.execute_qualified("a",intent())
    assert not any("buy" in m for m in restart._sessions["a"].connection.messages)
    await restart.close()


@pytest.mark.asyncio
async def test_bad_evidence_does_not_settle_and_risk_stops_new_order():
    storage=LedgerFixture()
    runtime=AccountRuntime(storage,connection_factory=SocketFixture,fixture_execution=True)
    await runtime.attach("a","demo-a",7,"fixture")
    with pytest.raises(RuntimeUnavailable):
        await runtime.execute_qualified("a",intent(account_id="demo-b"))
    with pytest.raises(RuntimeUnavailable):
        await runtime.execute_qualified("a",intent(market_observed_at=time.time()-60))
    order=intent()
    await runtime.execute_qualified("a",order)
    runtime._sessions["a"].connection.invalid_statement=True
    await runtime.reconcile("a")
    assert storage.orders[("a","demo-a",str(order.order_key))]["order_state"]=="open"
    assert (await runtime.status("a",storage.contexts["a"]))["reconciliation_state"]=="attention_required"
    storage.contexts["a"]["emergency_stopped_at"]=iso(time.time())
    with pytest.raises(RuntimeUnavailable):
        await runtime.execute_qualified("a",intent())
    await runtime.close()


@pytest.mark.asyncio
async def test_account_changed_during_handshake_and_balance_mismatch():
    storage=LedgerFixture()
    class ChangeDuringHandshake(SocketFixture):
        async def connect_verified(self):
            storage.contexts["a"]["revision"] += 1
            return await super().connect_verified()
    runtime=AccountRuntime(storage,connection_factory=ChangeDuringHandshake)
    with pytest.raises(RuntimeUnavailable):
        await runtime.attach("a","demo-a",7,"fixture")
    assert not runtime._sessions
    runtime=AccountRuntime(storage,connection_factory=lambda *a:SocketFixture(*a,mismatch=True))
    with pytest.raises(RuntimeUnavailable):
        await runtime.attach("a","demo-a",8,"fixture")
    assert not runtime._sessions


@pytest.mark.asyncio
async def test_production_session_factory_never_inherits_shared_credentials(monkeypatch):
    monkeypatch.setenv("DERIV_API_TOKEN","server-shared-fixture")
    monkeypatch.setenv("DERIV_ACCOUNT_ID","server-shared-account")
    monkeypatch.setenv("DERIV_APP_ID","fixture-app")
    connection=DerivConnection.for_verified_account("demo-a","demo","customer-fixture")
    assert connection.read_only and connection.account_id=="demo-a" and connection.api_token=="customer-fixture"
    with pytest.raises(PermissionError):
        await connection.request({"buy":"fixture","price":1})
    async def handshake():
        connection.ws_url="not-a-secret-test"
        return False
    monkeypatch.setattr(connection,"connect",handshake)
    assert not await connection.connect_verified()
    assert connection.api_token is None and connection.ws_url is None


def test_session_route_only_authenticated_selected_readonly(monkeypatch):
    async def principal(header):
        return ("a",200) if header=="Bearer fixture-a" else (None,401)
    monkeypatch.setattr("security.runtime_access.verify_principal",principal)
    storage=LedgerFixture()
    runtime=AccountRuntime(storage,connection_factory=SocketFixture)
    app=FastAPI()
    setup_account_routes(app,storage,runtime)
    app.add_middleware(RuntimeAccessMiddleware)
    with TestClient(app) as client:
        body={"account_id":"demo-a","revision":7,"token":"fixture-credential"}
        assert client.post("/api/account-context/session",json=body).status_code==401
        auth={"Authorization":"Bearer fixture-a"}
        assert client.post("/api/account-context/session",json={**body,"account_id":"demo-b"},headers=auth).status_code==503
        response=client.post("/api/account-context/session",json=body,headers=auth)
        assert response.status_code==200 and response.headers["cache-control"]=="no-store"
        assert response.json()["broker_session_connected"] is True
        assert response.json()["execution_allowed"] is False
        assert "fixture-credential" not in response.text
        assert client.post("/api/trade",headers=auth).status_code==403
        assert client.post("/api/account-context/session/revoke",json={"account_id":"demo-a","revision":7}).status_code==401
        assert client.post("/api/account-context/session/revoke",json={"account_id":"demo-b","revision":7},headers=auth).status_code==503
        revoked=client.post("/api/account-context/session/revoke",json={"account_id":"demo-a","revision":7},headers=auth)
        assert revoked.status_code==200 and revoked.json()["revision"]==8 and revoked.json()["broker_session_connected"] is False
        assert client.post("/api/account-context/session",json=body,headers=auth).status_code==503
        assert client.post("/api/account-context/session",json={**body,"revision":8},headers=auth).status_code==200
        assert client.post("/api/account-context/disconnect",headers=auth).json()["broker_session_connected"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("url,accepted",[
    ("wss://api.derivws.com/trading/v1/options/ws/demo?otp=fixture",True),
    ("wss://api.derivws.com/trading/v1/options/ws/real?otp=fixture",False),
    ("wss://other.invalid/trading/v1/options/ws/demo?otp=fixture",False),
    ("wss://api.derivws.com/trading/v1/options/ws/demo?otp=one&otp=two",False),
])
async def test_exact_otp_scope_and_host(monkeypatch,url,accepted):
    monkeypatch.setenv("DERIV_APP_ID","fixture-app")
    connection=DerivConnection.for_verified_account("demo-a","demo","fixture")
    class Response:
        def raise_for_status(self): pass
        def json(self): return {"data":{"url":url}}
    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self,*_): pass
        async def post(self,path,**options):
            assert path=="https://api.derivws.com/trading/v1/options/accounts/demo-a/otp"
            assert options["headers"]["Authorization"]=="Bearer fixture"
            return Response()
    monkeypatch.setattr("httpx.AsyncClient",lambda **_:Client())
    if accepted:
        assert await connection._get_authenticated_ws_url()==url
    else:
        with pytest.raises(PermissionError):
            await connection._get_authenticated_ws_url()


@pytest.mark.asyncio
async def test_post_claim_account_revision_change_prevents_buy():
    storage=LedgerFixture()
    original=storage.order_ledger
    async def change_after_claim(action,*args,**kwargs):
        result=await original(action,*args,**kwargs)
        if action=="submit" and result.get("claim_acquired"):
            storage.contexts["a"]["revision"]+=1
        return result
    storage.order_ledger=change_after_claim
    runtime=AccountRuntime(storage,connection_factory=SocketFixture,fixture_execution=True)
    await runtime.attach("a","demo-a",7,"fixture")
    order=intent()
    with pytest.raises(RuntimeUnavailable):
        await runtime.execute_qualified("a",order)
    assert storage.orders[("a","demo-a",str(order.order_key))]["order_state"]=="reconciliation_required"
    assert not any("buy" in message for message in runtime._sessions["a"].connection.messages)
    await runtime.close()


@pytest.mark.asyncio
async def test_default_runtime_never_opens_external_session(monkeypatch):
    monkeypatch.delenv("SMARTPIP_BROKER_READONLY_SESSIONS_ENABLED",raising=False)
    monkeypatch.setenv("LIVE_TRADING_ENABLED","true")
    storage=LedgerFixture()
    runtime=AccountRuntime(storage)
    with pytest.raises(RuntimeUnavailable):
        await runtime.attach("a","demo-a",7,"fixture")
    assert storage.actions==[]
    with pytest.raises(RuntimeUnavailable):
        await runtime.execute_qualified("a",intent())


@pytest.mark.asyncio
async def test_two_instances_single_lease_remote_status_and_revocation():
    store=LedgerFixture()
    first=AccountRuntime(store,connection_factory=SocketFixture,fixture_execution=True)
    second=AccountRuntime(store,connection_factory=SocketFixture,fixture_execution=True)
    results=await asyncio.gather(first.attach("a","demo-a",7,"fixture-a"),second.attach("a","demo-a",7,"fixture-b"),return_exceptions=True)
    assert sum(isinstance(r,dict) for r in results)==1
    owner,other=(first,second) if first._sessions else (second,first)
    assert not other._sessions
    assert (await other.status("a",store.contexts["a"]))["broker_session_connected"] is True
    assert (await other.status("b",store.contexts["b"]))["broker_session_connected"] is False
    old=owner._sessions["a"]
    await other.revoke("a","demo-a",7)
    assert (await other.status("a",store.contexts["a"]))["broker_session_connected"] is False
    with pytest.raises(RuntimeUnavailable):
        await owner.execute_qualified("a",intent())
    assert not any("buy" in m for m in old.connection.messages)
    await other.attach("a","demo-a",8,"fresh-authorization")
    await owner.invalidate("a")
    assert (await other.status("a",store.contexts["a"]))["broker_session_connected"] is True
    await other.close()


@pytest.mark.asyncio
async def test_crash_expiry_fences_delayed_heartbeat_and_release():
    store=LedgerFixture()
    first=AccountRuntime(store,connection_factory=SocketFixture,fixture_execution=True)
    second=AccountRuntime(store,connection_factory=SocketFixture,fixture_execution=True)
    await first.attach("a","demo-a",7,"fixture-a")
    old=first._sessions["a"]
    # Model process death without graceful cleanup; only DB time advances.
    store.lease_time_offset=46
    assert (await second.status("a",store.contexts["a"]))["broker_session_state"]=="reauthorization_required"
    await second.attach("a","demo-a",7,"fresh-authorization")
    with pytest.raises(RuntimeUnavailable):
        await first._heartbeat(old)
    assert (await first.status("a",store.contexts["a"]))["broker_session_connected"] is True
    assert not old.connection.authorized
    await first.invalidate("a")
    assert (await second.status("a",store.contexts["a"]))["broker_session_connected"] is True
    await second.close()


@pytest.mark.asyncio
async def test_storage_outage_during_heartbeat_fails_closed():
    store=LedgerFixture()
    runtime=AccountRuntime(store,connection_factory=SocketFixture)
    await runtime.attach("a","demo-a",7,"fixture")
    socket=runtime._sessions["a"].connection
    original=store.broker_session
    async def outage(action,*args,**kwargs):
        if action=="heartbeat": raise RuntimeError("unavailable")
        return await original(action,*args,**kwargs)
    store.broker_session=outage
    await runtime.reconcile("a")
    assert not socket.authorized and not runtime._sessions
    assert (await runtime.status("a",store.contexts["a"]))["broker_session_connected"] is False


@pytest.mark.asyncio
async def test_lost_acquisition_response_releases_only_own_lease():
    store=LedgerFixture()
    original=store.broker_session
    made=[]
    def factory(*args):
        made.append(SocketFixture(*args))
        return made[-1]
    async def lost_response(action,*args,**kwargs):
        result=await original(action,*args,**kwargs)
        if action=="acquire" and result.get("acquired"):
            raise RuntimeError("acquire acknowledgement lost")
        return result
    store.broker_session=lost_response
    first=AccountRuntime(store,connection_factory=factory)
    with pytest.raises(RuntimeError,match="acquire acknowledgement lost"):
        await first.attach("a","demo-a",7,"unused-credential")
    assert not made and not store.leases and not first._sessions
    store.broker_session=original
    second=AccountRuntime(store,connection_factory=factory)
    await second.attach("a","demo-a",7,"fresh-authorization")
    assert len(made)==1
    await second.close()
