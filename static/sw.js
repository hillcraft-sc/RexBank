// Service worker for installing {{APP_NAME}} as an app.
//
// By default it stores nothing: every request goes to the network as usual, and when a
// page can't be loaded at all it shows a small "you're offline" page.
//
// Offline copy (off until a person turns it on from the page, per device): while it is
// on, the last home page that loaded is kept in this browser, and shown with a notice
// when the network is down. That copy holds balances and transactions, so signing out
// or turning the setting off deletes it at once. Only the home page is kept; every
// other page and every /api call always goes to the network.
//
// The copy also goes when the server says this device is signed out (the home page redirects to the
// sign-in page, or the person lands there), and it is never shown once it is older than MAX_AGE_MS,
// so a session that ended elsewhere can't leave readable money data behind for long.
const MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;
const CACHE = "rexbank-offline-v1";
const COPY = "/__copy";
const FLAG = "/__enabled";

const OFFLINE = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Offline · {{APP_NAME}}</title>
<style>body{margin:0;font:16px/1.5 system-ui,sans-serif;background:#0d0d0d;color:#fff;display:grid;place-items:center;min-height:100vh;text-align:center;padding:16px}
p{color:#c3c2b7}button{font:inherit;border-radius:8px;padding:8px 16px;border:0;background:#fff;color:#0d0d0d;font-weight:600;cursor:pointer}</style>
<div><h1>Can't reach {{APP_NAME}}</h1><p>Check your internet connection. If it's working, the server may be down.</p>
<button onclick="location.reload()">Try again</button></div>`;

const offlinePage = () => new Response(OFFLINE, { status: 503, headers: { "Content-Type": "text/html; charset=utf-8" } });

async function enabled() {
  if (!(await caches.has(CACHE))) return false;  // don't create an empty cache just to look
  const c = await caches.open(CACHE);
  return !!(await c.match(FLAG));
}

async function keepCopy(response) {
  // Only a normal, signed-in home page: not an error, not a redirect to the sign-in page.
  if (!response.ok || response.redirected || response.type !== "basic") return;
  const type = response.headers.get("Content-Type") || "";
  if (!type.includes("text/html")) return;
  const c = await caches.open(CACHE);
  const headers = new Headers(response.headers);
  headers.set("X-Saved-At", new Date().toISOString());
  const body = await response.clone().blob();
  await c.put(COPY, new Response(body, { status: 200, headers }));
}

async function dropCopy() {
  // Only the saved page: the setting stays on, so the next signed-in visit saves a fresh copy.
  if (!(await caches.has(CACHE))) return;
  const c = await caches.open(CACHE);
  if (c.delete) await c.delete(COPY);
  else await caches.delete(CACHE);
}

const isSignIn = (u) => u.origin === self.location.origin && u.pathname.startsWith("/auth/login");

async function savedCopy() {
  if (!(await caches.has(CACHE))) return null;
  const c = await caches.open(CACHE);
  const saved = await c.match(COPY);
  if (!saved || !(await c.match(FLAG))) return null;
  const at = saved.headers.get("X-Saved-At") || "";
  const age = Date.now() - Date.parse(at);
  if (!(age >= 0 && age <= MAX_AGE_MS)) { await dropCopy(); return null; }  // too old, or no readable date
  const text = (await saved.text()).replace("<head>", `<head><meta name="offline-copy" content="${at}">`);
  const headers = new Headers(saved.headers);
  headers.delete("Content-Length");
  return new Response(text, { status: 200, headers });
}

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("message", (event) => {
  const msg = event.data || {};
  if (msg.type !== "offline-copy") return;
  event.waitUntil((async () => {
    if (!msg.on) { await caches.delete(CACHE); return; }
    const c = await caches.open(CACHE);
    await c.put(FLAG, new Response("1"));
    try { await keepCopy(await fetch("/", { credentials: "same-origin" })); } catch (e) { /* kept on the next visit */ }
  })());
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.mode !== "navigate") return;  // everything else: the browser's normal handling
  const url = new URL(req.url);
  if (url.origin === self.location.origin && url.pathname === "/auth/logout" && req.method === "POST") {
    event.waitUntil(caches.delete(CACHE));  // signing out removes the saved copy
    return;
  }
  if (isSignIn(url)) event.waitUntil(dropCopy());  // landing on the sign-in page means this device is signed out
  const home = req.method === "GET" && url.origin === self.location.origin && url.pathname === "/";
  event.respondWith((async () => {
    try {
      const response = await fetch(req);
      if (response.redirected && response.url && isSignIn(new URL(response.url))) event.waitUntil(dropCopy());
      if (home && (await enabled())) event.waitUntil(keepCopy(response.clone()));
      return response;
    } catch (e) {
      return (home && (await savedCopy())) || offlinePage();
    }
  })());
});
