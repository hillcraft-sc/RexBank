// Runs static/sw.js against a small fake of the service-worker environment.
// Called by smoke/pwa.py:  node smoke/pwa_sw_test.js path/to/sw.js
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8").replace(/\{\{APP_NAME\}\}/g, "RexBank");

let failed = 0;
const check = (ok, name) => { console.log((ok ? "PASS " : "FAIL ") + name); if (!ok) failed++; };

// --- fakes ---
const stores = new Map();
const keyOf = (r) => (typeof r === "string" ? r : new URL(r.url).pathname);
class FakeCache {
  constructor() { this.m = new Map(); }
  async put(k, v) { this.m.set(keyOf(k), v); }
  async match(k) { const v = this.m.get(keyOf(k)); return v ? v.clone() : undefined; }
  async delete(k) { return this.m.delete(keyOf(k)); }
}
const caches = {
  async open(n) { if (!stores.has(n)) stores.set(n, new FakeCache()); return stores.get(n); },
  async has(n) { return stores.has(n); },
  async delete(n) { return stores.delete(n); },
};
const listeners = {};
let online = true, next = () => new Response("<html><head></head>home</html>", { headers: { "Content-Type": "text/html" } });
const realResponse = Response;
const self = {
  location: { origin: "https://app.example" },
  addEventListener: (t, f) => { listeners[t] = f; },
  skipWaiting() {}, clients: { claim() {} },
};
const fakeFetch = async (req) => {
  if (!online) throw new TypeError("offline");
  const r = next(req);
  // a response from the network is "basic" and not redirected
  const mark = (x, from) => {
    Object.defineProperty(x, "type", { value: "basic" });
    for (const p of ["redirected", "url"]) if (from && Object.getOwnPropertyDescriptor(from, p)) Object.defineProperty(x, p, { value: from[p] });
    const c = x.clone.bind(x); x.clone = () => mark(c(), x); return x;
  };
  return mark(r);  // a clone of a real network response is "basic" too
};
new Function("self", "caches", "fetch", "Response", "Headers", "URL", src)(self, caches, fakeFetch, Response, Headers, URL);

const pending = [];
async function navigate(path, method = "GET") {
  const req = new Request("https://app.example" + path, { method });
  Object.defineProperty(req, "mode", { value: "navigate" });
  let out;
  const event = { request: req, respondWith: (p) => { out = p; }, waitUntil: (p) => pending.push(p) };
  listeners.fetch(event);
  const res = out ? await out : null;
  await Promise.all(pending.splice(0));
  return res;
}
async function message(data) {
  const ps = [];
  listeners.message({ data, waitUntil: (p) => ps.push(p) });
  await Promise.all(ps);
}

(async () => {
  // off by default: nothing stored, offline shows the plain offline page
  let r = await navigate("/");
  check(r && r.status === 200, "online navigation passes through");
  check(!stores.has("rexbank-offline-v1"), "nothing is stored while the setting is off");
  online = false;
  r = await navigate("/");
  check(r.status === 503, "offline with no copy shows the offline page");
  online = true;

  // turn it on: the home page is kept immediately
  await message({ type: "offline-copy", on: true });
  const c = stores.get("rexbank-offline-v1");
  check(c && (await c.match("/__copy")), "turning it on keeps a copy of the home page");

  online = false;
  r = await navigate("/");
  const text = await r.text();
  check(r.status === 200 && text.includes("home"), "offline serves the saved copy");
  check(/<meta name="offline-copy" content="\d{4}-\d\d-\d\dT/.test(text), "the saved copy carries the time it was saved");
  r = await navigate("/banks");
  check(r.status === 503, "other pages are never served from the copy");
  r = await navigate("/", "POST");
  check(r.status === 503, "only GET of the home page uses the copy");
  online = true;

  // only a normal page is kept
  const redirectedTo = (path) => () => { const x = new Response("other", { status: 200, headers: { "Content-Type": "text/html" } });
    Object.defineProperty(x, "redirected", { value: true }); Object.defineProperty(x, "url", { value: "https://app.example" + path }); return x; };
  next = redirectedTo("/somewhere");
  await navigate("/");
  online = false;
  r = await navigate("/");
  check((await r.text()).includes("home"), "a redirect elsewhere does not replace the saved copy");
  online = true;
  next = () => new Response("oops", { status: 500, headers: { "Content-Type": "text/html" } });
  await navigate("/");
  online = false;
  r = await navigate("/");
  check((await r.text()).includes("home"), "an error page does not replace the saved copy");
  online = true;

  // F8: a server-side sign-out (the home page redirects to sign-in) deletes the copy but leaves the setting on
  online = true;
  next = redirectedTo("/auth/login?next=/");
  await navigate("/");
  const cs = stores.get("rexbank-offline-v1");
  check(cs && !(await cs.match("/__copy")) && !!(await cs.match("/__enabled")), "a redirect to sign-in deletes the copy and keeps the setting");
  online = false;
  r = await navigate("/");
  check(r.status === 503, "offline after a server-side sign-out shows no money data");
  online = true;
  next = () => new Response("<head></head>fresh", { headers: { "Content-Type": "text/html" } });
  await navigate("/");
  online = false;
  r = await navigate("/");
  check((await r.text()).includes("fresh"), "the next signed-in visit saves a new copy");
  online = true;
  await navigate("/auth/login");
  online = false;
  r = await navigate("/");
  check(r.status === 503, "landing on the sign-in page deletes the copy");
  online = true;

  // F8: a copy older than a week is not shown, and is deleted
  next = () => new Response("<head></head>old", { headers: { "Content-Type": "text/html" } });
  await navigate("/");
  const c2 = stores.get("rexbank-offline-v1");
  const saved = await c2.match("/__copy");
  const oldHeaders = new Headers(saved.headers); oldHeaders.set("X-Saved-At", new Date(Date.now() - 8 * 86400000).toISOString());
  await c2.put("/__copy", new Response(await saved.blob(), { headers: oldHeaders }));
  online = false;
  r = await navigate("/");
  check(r.status === 503 && !(await c2.match("/__copy")), "a copy older than 7 days is refused and deleted");
  online = true;
  await navigate("/");
  const fresh = new Headers((await c2.match("/__copy")).headers); fresh.set("X-Saved-At", new Date(Date.now() - 6 * 86400000).toISOString());
  await c2.put("/__copy", new Response("<head></head>sixdays", { headers: fresh }));
  online = false;
  r = await navigate("/");
  check((await r.text()).includes("sixdays"), "a copy under 7 days old is still shown");
  online = true;

  // signing out deletes it
  next = () => new Response("bye", { headers: { "Content-Type": "text/html" } });
  await navigate("/auth/logout", "POST");
  check(!stores.has("rexbank-offline-v1"), "signing out deletes the saved copy");
  online = false;
  r = await navigate("/");
  check(r.status === 503, "after sign-out offline shows the offline page again");
  online = true;

  // turning it off deletes it too
  next = () => new Response("<head></head>home2", { headers: { "Content-Type": "text/html" } });
  await message({ type: "offline-copy", on: true });
  check(!!stores.get("rexbank-offline-v1"), "back on");
  await message({ type: "offline-copy", on: false });
  check(!stores.has("rexbank-offline-v1"), "turning it off deletes the copy");

  console.log(failed ? `${failed} check(s) failed.` : "All checks passed.");
  process.exit(failed ? 1 : 0);
})();
