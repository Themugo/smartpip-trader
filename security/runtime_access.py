"""Fail-closed boundary for the shared, legacy single-operator runtime.

Customer account discovery uses a separate, verified principal and never the
server's legacy Deriv account. Default-deny covers future API paths as well.
"""
import os
from uuid import UUID

import httpx
from starlette.datastructures import Headers
from starlette.responses import JSONResponse


PUBLIC_READ = frozenset({"/api/health", "/api/readiness", "/api/markets", "/api/signals"})
CUSTOMER_PATHS = {
    ("GET", "/api/account-context"),
    ("GET", "/api/account-context/orders"),
    ("POST", "/api/account-context/discover"),
    ("POST", "/api/account-context/session"),
    ("POST", "/api/account-context/session/revoke"),
    ("POST", "/api/account-context/select"),
    ("POST", "/api/account-context/disconnect"),
    ("POST", "/api/account-context/risk"),
    ("POST", "/api/account-context/emergency-stop"),
    ("POST", "/api/account-context/reset-stop"),
}


async def verify_principal(authorization: str):
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > 16384:
        return None, 401
    url = os.getenv("SUPABASE_URL", "").rstrip("/")
    key = os.getenv("SUPABASE_ANON_KEY", "")
    if not url.startswith("https://") or not key:
        return None, 503
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
            response = await client.get(f"{url}/auth/v1/user", headers={
                "Authorization": f"Bearer {token}", "apikey": key,
            })
        if response.status_code in (401, 403):
            return None, 401
        response.raise_for_status()
        user = response.json()
        user_id = str(UUID(user["id"]))
        if user.get("role") != "authenticated":
            return None, 401
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None, 503
    return user_id, 200


class RuntimeAccessMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "").rstrip("/") or "/"
        method = scope.get("method", "GET")
        if kind == "http" and (method == "OPTIONS" or
                              (method == "GET" and path in PUBLIC_READ)):
            await self.app(scope, receive, send)
            return

        # All backend data/operations and legacy sockets are private by default.
        private = path.startswith("/api") or path.startswith("/ws") or kind == "websocket"
        if not private:
            await self.app(scope, receive, send)
            return

        principal, status = await verify_principal(Headers(scope=scope).get("authorization", ""))
        operators = {v.strip() for v in os.getenv("SMARTPIP_OPERATOR_USER_IDS", "").split(",") if v.strip()}
        customer = kind == "http" and (method, path) in CUSTOMER_PATHS
        if principal is None or (not customer and principal not in operators):
            if kind == "websocket":
                await send({"type": "websocket.close", "code": 4401 if principal is None else 4403})
            else:
                code = status if principal is None else 403
                await JSONResponse({"detail": "Authentication or permission required"}, status_code=code)(scope, receive, send)
            return

        # The legacy broker session cannot authorize customer execution, nor
        # can an operator bypass the RC4 release lock via shared settings.
        if not customer and kind == "http" and method not in ("GET", "HEAD", "OPTIONS") and path != "/api/stop":
            await JSONResponse(
                {"detail": "Shared runtime mutations are locked pending account-isolated certification"},
                status_code=423,
            )(scope, receive, send)
            return
        scope.setdefault("state", {})["smartpip_user_id"] = principal

        async def private_send(message):
            if message["type"] == "http.response.start":
                headers = [(key, value) for key, value in message.get("headers", [])
                           if key.lower() != b"cache-control"]
                message = {**message, "headers": headers + [(b"cache-control", b"no-store")]}
            await send(message)

        await self.app(scope, receive, private_send)
