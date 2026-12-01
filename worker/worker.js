// Fixed public address for the AI Usage dashboard. The dashboard runs on Cresswell's Mac behind a
// Cloudflare quick tunnel whose address changes on every restart; the Mac writes the current one
// to KV ("origin") and this Worker forwards every request there. Holds no secret.
export default {
  async fetch(req, env) {
    const origin = await env.CFG.get("origin", { cacheTtl: 60 });
    if (!origin) return new Response("The dashboard is offline (its Mac is off or restarting). Try again in a minute.", { status: 503 });
    const u = new URL(req.url);
    const h = new Headers(req.headers);
    h.set("X-Forwarded-Host", u.host);
    h.set("X-Forwarded-Proto", "https");
    try {
      return await fetch(origin + u.pathname + u.search, {
        method: req.method, headers: h, redirect: "manual",
        body: req.method === "GET" || req.method === "HEAD" ? undefined : req.body,
      });
    } catch (e) {
      return new Response("The dashboard is offline (its Mac is off or restarting). Try again in a minute.", { status: 502 });
    }
  },
};
