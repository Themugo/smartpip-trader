import "jsr:@supabase/functions-js/edge-runtime.d.ts";

const corsHeaders = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Authorization, X-Client-Info, Apikey",
};

function getSupabaseClient(_req: Request) {
  const url = Deno.env.get("SUPABASE_URL")!;
  const key = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!;
  return { url, key };
}

async function supabaseQuery(url: string, key: string, path: string, method: string, body?: unknown) {
  const res = await fetch(`${url}/rest/v1/${path}`, {
    method,
    headers: {
      "Authorization": `Bearer ${key}`,
      "apikey": key,
      "Content-Type": "application/json",
      "Prefer": method === "POST" ? "return=representation" : "",
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    throw new Error("Database query failed");
  }
  return res.status === 204 ? null : await res.json();
}

// Minimal shape of the Supabase Auth user object actually consumed here
// (the full response has many more fields — see Supabase's GoTrue
// /user endpoint docs for the complete shape).
interface SupabaseAuthUser {
  id?: string;
  email?: string;
}

async function verifyUser(req: Request): Promise<{ user: SupabaseAuthUser; token: string } | null> {
  const authHeader = req.headers.get("Authorization");
  if (!authHeader) return null;

  const token = /^Bearer ([^\s]+)$/i.exec(authHeader)?.[1];
  if (!token) return null;

  // Verify the JWT by calling Supabase auth.getUser
  const supabaseUrl = Deno.env.get("SUPABASE_URL")!;
  const res = await fetch(`${supabaseUrl}/auth/v1/user`, {
    headers: {
      "Authorization": `Bearer ${token}`,
      "apikey": Deno.env.get("SUPABASE_ANON_KEY")!,
    },
  });

  if (!res.ok) return null;

  const user = await res.json();
  if (typeof user.id !== "string" || user.role !== "authenticated") return null;
  return { user, token };
}

Deno.serve(async (req: Request) => {
  if (req.method === "OPTIONS") {
    return new Response(null, { status: 200, headers: corsHeaders });
  }

  try {
    const { url, key } = getSupabaseClient(req);
    const path = new URL(req.url).pathname;
    const segments = path.split("/").filter(Boolean);
    const route = segments[segments.length - 1] || "";

    // Verify user for protected endpoints
    const auth = await verifyUser(req);
    // userEmail can be used for audit logging in the future


    // GET /trading-api/health (public)
    if (req.method === "GET" && route === "health") {
      return new Response(JSON.stringify({ status: "healthy", timestamp: new Date().toISOString() }), {
        status: 200, headers: { ...corsHeaders, "Content-Type": "application/json" }
      });
    }

    // Require auth for all other endpoints
    if (!auth) {
      return new Response(JSON.stringify({ error: "Unauthorized — invalid or missing token" }), {
        status: 401, headers: { ...corsHeaders, "Content-Type": "application/json" }
      });
    }

    // The legacy rows are global, not customer-owned. Never use service-role
    // access for ordinary customer sessions; the per-user Supabase tables have RLS.
    const operators = new Set((Deno.env.get("SMARTPIP_OPERATOR_USER_IDS") || "").split(",").map((id) => id.trim()).filter(Boolean));
    if (!auth.user.id || !operators.has(auth.user.id)) {
      return new Response(JSON.stringify({ error: "Operator permission required" }), {
        status: 403, headers: { ...corsHeaders, "Content-Type": "application/json" }
      });
    }
    if (req.method !== "GET") {
      return new Response(JSON.stringify({ error: "Shared trading records are read-only pending reconciliation" }), {
        status: 423, headers: { ...corsHeaders, "Content-Type": "application/json" }
      });
    }

    // GET /trading-api/trades
    if (req.method === "GET" && route === "trades") {
      const data = await supabaseQuery(url, key, "trades?owner_id=is.null&order=entry_time.desc&limit=100", "GET");
      return new Response(JSON.stringify(data), {
        status: 200, headers: { ...corsHeaders, "Content-Type": "application/json" }
      });
    }

    // GET /trading-api/statistics
    if (req.method === "GET" && route === "statistics") {
      const data = await supabaseQuery(url, key, "trade_statistics?id=eq.1", "GET");
      return new Response(JSON.stringify(data?.[0] || {}), {
        status: 200, headers: { ...corsHeaders, "Content-Type": "application/json" }
      });
    }

    // GET /trading-api/settings
    if (req.method === "GET" && route === "settings") {
      const data = await supabaseQuery(url, key, "system_settings?id=eq.1", "GET");
      return new Response(JSON.stringify(data?.[0] || {}), {
        status: 200, headers: { ...corsHeaders, "Content-Type": "application/json" }
      });
    }

    // GET /trading-api/audit
    if (req.method === "GET" && route === "audit") {
      const data = await supabaseQuery(url, key, "audit_log?order=timestamp.desc&limit=200", "GET");
      return new Response(JSON.stringify(data), {
        status: 200, headers: { ...corsHeaders, "Content-Type": "application/json" }
      });
    }

    return new Response(JSON.stringify({ error: "Not found" }), {
      status: 404, headers: { ...corsHeaders, "Content-Type": "application/json" }
    });

  } catch {
    return new Response(JSON.stringify({ error: "Internal server error" }), {
      status: 500, headers: { ...corsHeaders, "Content-Type": "application/json" }
    });
  }
});
