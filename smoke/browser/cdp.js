// Minimal Chrome DevTools driver for smoke/browser_walk.py (Node 22+ has a global WebSocket). Any Chromium-based browser.
const { spawn } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function launch(browserPath, port = 0) {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "wt-profile-"));
  const proc = spawn(browserPath, [`--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, "--headless=new", "--no-first-run",
    "--no-default-browser-check", "--disable-extensions", "--window-size=1280,1000", "--force-device-scale-factor=1", ...(process.env.CI ? ["--no-sandbox"] : []), "about:blank"], { stdio: "ignore" });
  // Port 0 lets the browser pick a free port (no collisions); it reports it in DevToolsActivePort.
  let exited = null; proc.on("exit", (c) => { exited = c; });
  let page;
  for (let i = 0; i < 150 && !page; i++) {
    if (exited !== null) throw new Error(`the browser exited at start (code ${exited})`);
    try {
      const actual = fs.readFileSync(path.join(profile, "DevToolsActivePort"), "utf8").split("\n")[0];
      page = (await (await fetch(`http://127.0.0.1:${actual}/json`)).json()).find((t) => t.type === "page");
    } catch (e) { /* not up yet */ }
    if (!page) await sleep(200);
  }
  if (!page) throw new Error("the browser did not open a debugging port within 30 seconds");
  // The browser goes when this script does, however it ends (a time limit, a crash), so none is left running.
  const stop = () => { try { proc.kill(); } catch (e) { /* gone */ } };
  process.on("exit", stop);
  for (const sig of ["SIGTERM", "SIGINT"]) process.on(sig, () => { stop(); process.exit(1); });
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
  let id = 0; const pending = new Map(); const listeners = [];
  ws.onmessage = (m) => {
    const msg = JSON.parse(m.data);
    if (msg.id && pending.has(msg.id)) { const { res, rej } = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
    else listeners.forEach((f) => f(msg));
  };
  // Every command has its own limit, so a stuck step fails at once and says which one, instead of using up
  // the whole run's time.
  const send = (method, params = {}, ms = 20000) => new Promise((res, rej) => {
    const i = ++id;
    const t = setTimeout(() => { pending.delete(i); rej(new Error(`${method} got no answer in ${ms / 1000}s`)); }, ms);
    pending.set(i, { res: (v) => { clearTimeout(t); res(v); }, rej: (e) => { clearTimeout(t); rej(e); } });
    ws.send(JSON.stringify({ id: i, method, params }));
  });
  const loads = [];  // resolvers waiting for the next page load
  const events = [];
  listeners.push((msg) => {
    if (msg.method === "Runtime.consoleAPICalled") events.push({ kind: "console." + msg.params.type, text: msg.params.args.map((a) => a.value ?? a.description ?? "").join(" ") });
    else if (msg.method === "Runtime.exceptionThrown") events.push({ kind: "exception", text: (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text || "").split("\n")[0] });
    else if (msg.method === "Log.entryAdded") events.push({ kind: "log." + msg.params.entry.level, text: msg.params.entry.text + " " + (msg.params.entry.url || "") });
    else if (msg.method === "Page.javascriptDialogOpening") { events.push({ kind: "dialog", text: msg.params.message.slice(0, 80) }); send("Page.handleJavaScriptDialog", { accept: true }); }
    else if (msg.method === "Network.responseReceived" && msg.params.response.status >= 400) events.push({ kind: "http." + msg.params.response.status, text: msg.params.response.url });
    else if (msg.method === "Page.loadEventFired") loads.splice(0).forEach((f) => f());
  });
  for (const d of ["Page", "Runtime", "Log", "Network"]) await send(d + ".enable");
  const api = {
    send, events, proc,
    async cookie(name, value, host = "127.0.0.1") { await send("Network.setCookie", { name, value, domain: host, path: "/", httpOnly: true, sameSite: "Lax" }); },
    // Open a page and wait for it to load (a change of #hash only has nothing to load), then let its own
    // scripts finish their first requests for `settle` ms.
    async goto(url, settle = 300) {
      events.length = 0;
      const loaded = new Promise((r) => { loads.push(r); setTimeout(r, 15000); });
      const nav = await send("Page.navigate", { url });
      if (nav.loaderId) await loaded; else loads.length = 0;
      await sleep(settle);
    },
    async eval(expr) { const r = await send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true }); if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || "eval failed"); return r.result.value; },
    // Wait until `expr` is truthy (checked every 50 ms; a page that is mid-reload just counts as not yet).
    // Returns its value, or throws naming what it waited for.
    async waitFor(expr, ms = 10000, what = expr.slice(0, 80)) {
      const end = Date.now() + ms;
      for (;;) {
        try { const v = await api.eval(expr); if (v) return v; } catch (e) { /* the page is changing */ }
        if (Date.now() > end) throw new Error(`waited ${ms / 1000}s for: ${what}`);
        await sleep(50);
      }
    },
    // Wait until `expr` gives the same answer three checks in a row (a smooth scroll has stopped, say).
    async settled(expr, ms = 8000) {
      const end = Date.now() + ms; let last, same = 0;
      while (Date.now() < end && same < 3) { const v = JSON.stringify(await api.eval(expr)); same = v === last ? same + 1 : 0; last = v; await sleep(100); }
      return JSON.parse(last);
    },
    async shot(file, full = true) {
      let params = { format: "png" };
      if (full) { const m = await send("Page.getLayoutMetrics"); const h = Math.min(Math.ceil(m.cssContentSize.height), 4000); params.clip = { x: 0, y: 0, width: 1280, height: h, scale: 1 }; params.captureBeyondViewport = true; }
      const r = await send("Page.captureScreenshot", params); fs.writeFileSync(file, Buffer.from(r.data, "base64")); return file;
    },
    async viewport(w, h, mobile = false) { await send("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: 1, mobile }); },
    async click(sel) { return api.eval(`(()=>{const e=document.querySelector(${JSON.stringify(sel)}); if(!e) return false; e.click(); return true})()`); },
    async close() { try { await send("Browser.close"); } catch (e) { /* closing */ } ws.close(); proc.kill(); },
  };
  return api;
}
module.exports = { launch, sleep };
