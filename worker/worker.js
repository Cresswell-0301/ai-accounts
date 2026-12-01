// Fixed public address for the AI Usage dashboard.
//
// The dashboard runs on Cresswell's Mac behind a Cloudflare quick tunnel whose address changes on
// every restart; the Mac writes the current one to KV binding CFG, key "origin", and this Worker
// forwards every request there (adding X-Forwarded-Host / X-Forwarded-Proto so the dashboard can
// build links to the public address).
//
// When the Mac is offline the Worker degrades instead of erroring:
//   * the dashboard pages are served from a saved copy (KV key "snap") with an "offline" banner;
//   * teammates' POST /api/report calls are queued in KV ("q:<ms>-<hex>") and replayed by the
//     cron trigger once the Mac is back.
// The cron trigger (every 10 minutes, see wrangler.toml) also refreshes the saved copy.
//
// Holds no secret: the Authorization header of a queued report is stored only so the replay can
// present it to the dashboard, which is what checks it.

// ---------------------------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------------------------

const OFFLINE_TEXT = "The dashboard is offline (its Mac is off or restarting). Try again later.";
const ORIGIN_TIMEOUT_MS = 10000;

// Pages kept in the snapshot, and the request paths that map onto them.
const SNAPSHOT_PAGES = ["/", "/data.json", "/updates"];
const PAGE_ALIASES = {
  "/": "/",
  "/index.html": "/",
  "/data.json": "/data.json",
  "/updates": "/updates",
  "/updates/": "/updates",
};

const REPORT_PATH = "/api/report";
const MAX_REPORT_BYTES = 65536;
const QUEUE_PREFIX = "q:";
const MAX_QUEUE_KEYS = 5000; // refuse new reports once the queue holds this many
const REPLAY_PER_RUN = 500; // reports replayed per cron run (each costs one KV delete)

const KL_TIME = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Kuala_Lumpur",
  day: "numeric",
  month: "short",
  hour: "numeric",
  minute: "2-digit",
  hour12: true,
});

// ---------------------------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------------------------

/** Current tunnel URL from KV without a trailing slash, or "" when the Mac has not published one. */
async function getOrigin(env, cacheTtl) {
  const opts = cacheTtl ? { cacheTtl } : undefined;
  const origin = (await env.CFG.get("origin", opts)) || "";
  return origin.trim().replace(/\/+$/, "");
}

/** True for statuses that mean "the tunnel / Mac is not answering", not "the app said no". */
function isOfflineStatus(status) {
  return status === 502 || status === 503 || status === 504 || (status >= 520 && status <= 530);
}

/**
 * Fetches from the origin with a timeout. Returns { offline: true } when the fetch throws or the
 * status is an offline status, else { offline: false, res }.
 */
async function tryOrigin(url, init) {
  let res;
  try {
    res = await fetch(url, { ...init, redirect: "manual", signal: AbortSignal.timeout(ORIGIN_TIMEOUT_MS) });
  } catch (e) {
    return { offline: true };
  }
  if (isOfflineStatus(res.status)) return { offline: true };
  return { offline: false, res };
}

/** Request headers for the origin: the caller's own plus the public host / protocol. */
function forwardHeaders(source, publicHost) {
  const h = new Headers(source);
  if (publicHost) h.set("X-Forwarded-Host", publicHost);
  h.set("X-Forwarded-Proto", "https");
  return h;
}

function offlineResponse() {
  return new Response(OFFLINE_TEXT, {
    status: 503,
    headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
  });
}

function jsonResponse(status, obj) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
  });
}

/** Epoch ms -> "1 Dec, 10:05 pm" in Malaysia time (built from parts so the casing is fixed). */
function formatKlTime(ms) {
  const p = {};
  for (const part of KL_TIME.formatToParts(new Date(ms))) p[part.type] = part.value;
  return `${p.day} ${p.month}, ${p.hour}:${p.minute} ${(p.dayPeriod || "").toLowerCase()}`.trim();
}

/** Inserts the offline banner right after the opening <body ...> tag (or at the top if none). */
function addBanner(html, snapTime) {
  const banner =
    '<div id="offline-banner" style="position:sticky;top:0;z-index:9999;background:#d29922;color:#000;' +
    'padding:8px 14px;font:600 13px -apple-system,system-ui,sans-serif">' +
    `Cresswell's Mac is offline — showing figures from ${formatKlTime(snapTime)}. ` +
    "They update again when it is back.</div>";
  const m = /<body\b[^>]*>/i.exec(html);
  if (!m) return banner + html;
  const at = m.index + m[0].length;
  return html.slice(0, at) + banner + html.slice(at);
}

/** Serves a page from the saved snapshot, or the plain 503 when there is none. */
async function serveSnapshot(env, page, method) {
  let snap = null;
  try {
    snap = await env.CFG.get("snap", { type: "json" });
  } catch (e) {
    snap = null; // unreadable snapshot = no snapshot
  }
  const entry = snap && snap.pages && snap.pages[page];
  if (!entry || typeof entry.body !== "string") return offlineResponse();

  const ct = entry.ct || "text/plain; charset=utf-8";
  const body = ct.toLowerCase().includes("text/html") ? addBanner(entry.body, snap.t) : entry.body;
  return new Response(method === "HEAD" ? null : body, {
    status: 200,
    headers: { "Content-Type": ct, "X-Served-From": "snapshot", "Cache-Control": "no-store" },
  });
}

/** Counts queued reports, stopping as soon as `limit` is reached (bounded: limit/1000 list calls). */
async function queueAtLeast(env, limit) {
  let count = 0;
  let cursor;
  do {
    const page = await env.CFG.list({ prefix: QUEUE_PREFIX, limit: 1000, cursor });
    count += page.keys.length;
    if (count >= limit) return true;
    cursor = page.list_complete ? undefined : page.cursor;
  } while (cursor);
  return false;
}

function randomHex8() {
  const b = crypto.getRandomValues(new Uint8Array(4));
  return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
}

// ---------------------------------------------------------------------------------------------
// Request handlers
// ---------------------------------------------------------------------------------------------

/** POST /api/report: forward; when the Mac is offline, queue it for the cron to replay. */
async function handleReport(req, env, url, origin) {
  const text = await req.text(); // buffered so it can be sent now and/or stored for later
  if (origin) {
    const r = await tryOrigin(origin + url.pathname + url.search, {
      method: "POST",
      headers: forwardHeaders(req.headers, url.host),
      body: text,
    });
    if (!r.offline) return r.res;
  }

  // Offline: validate, then queue.
  if (new TextEncoder().encode(text).byteLength > MAX_REPORT_BYTES) {
    return jsonResponse(413, { ok: false, error: "report too large" });
  }
  const auth = req.headers.get("Authorization");
  if (!auth) return jsonResponse(401, { ok: false, error: "report key missing" });
  if (await queueAtLeast(env, MAX_QUEUE_KEYS)) {
    return jsonResponse(503, { ok: false, error: "dashboard offline and report queue full" });
  }

  const now = Date.now();
  const item = { auth, body: text, ct: req.headers.get("Content-Type") || "", t: now };
  await env.CFG.put(`${QUEUE_PREFIX}${now}-${randomHex8()}`, JSON.stringify(item));
  return jsonResponse(202, { ok: true, queued: true });
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    const origin = await getOrigin(env, 60);

    if (req.method === "POST" && url.pathname === REPORT_PATH) {
      return handleReport(req, env, url, origin);
    }

    const page = PAGE_ALIASES[url.pathname];
    const isPageRead = page !== undefined && (req.method === "GET" || req.method === "HEAD");

    if (origin) {
      const r = await tryOrigin(origin + url.pathname + url.search, {
        method: req.method,
        headers: forwardHeaders(req.headers, url.host),
        body: req.method === "GET" || req.method === "HEAD" ? undefined : req.body,
      });
      if (!r.offline) return r.res; // online: origin's response as-is
    }

    // Offline (no origin, fetch threw, or 502/503/504/520-530).
    return isPageRead ? serveSnapshot(env, page, req.method) : offlineResponse();
  },

  async scheduled(event, env, ctx) {
    ctx.waitUntil(runCron(env));
  },
};

// ---------------------------------------------------------------------------------------------
// Cron: refresh the snapshot, then replay queued reports
// ---------------------------------------------------------------------------------------------

async function runCron(env) {
  const origin = await getOrigin(env); // no edge cache: always the latest tunnel URL
  if (!origin) return; // Mac offline: nothing to snapshot, nowhere to replay

  // a. Snapshot. Saved only when all three pages answer 200, so a half-broken run never
  //    replaces a good copy.
  const pages = {};
  let allOk = true;
  let offline = false;
  for (const path of SNAPSHOT_PAGES) {
    const r = await tryOrigin(origin + path, {
      method: "GET",
      headers: forwardHeaders(undefined, env.PUBLIC_HOST),
    });
    if (r.offline) {
      offline = true;
      allOk = false;
      break;
    }
    if (r.res.status !== 200) {
      allOk = false;
      continue;
    }
    pages[path] = { body: await r.res.text(), ct: r.res.headers.get("Content-Type") || "" };
  }
  if (allOk) await env.CFG.put("snap", JSON.stringify({ t: Date.now(), pages }));
  if (offline) return; // replay would only fail too

  // b. Replay the queue, oldest first (keys are "q:<13-digit ms>-<hex>", so they sort by time).
  const { keys } = await env.CFG.list({ prefix: QUEUE_PREFIX, limit: REPLAY_PER_RUN });
  for (const { name } of keys) {
    let item;
    try {
      item = await env.CFG.get(name, { type: "json" });
    } catch (e) {
      await env.CFG.delete(name); // corrupt entry can never be replayed
      continue;
    }
    if (!item) continue; // already gone

    const h = forwardHeaders(undefined, env.PUBLIC_HOST);
    if (item.auth) h.set("Authorization", item.auth);
    if (item.ct) h.set("Content-Type", item.ct);
    const r = await tryOrigin(origin + REPORT_PATH, { method: "POST", headers: h, body: item.body || "" });
    if (r.offline) break; // Mac went away again: keep the rest for the next run
    // 2xx = delivered; 4xx = permanently rejected (e.g. bad key). Either way it is done.
    // Any other 5xx: keep it and retry next run.
    if (r.res.status < 500) await env.CFG.delete(name);
  }
}
