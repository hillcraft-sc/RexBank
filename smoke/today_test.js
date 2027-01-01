// Runs renderToday() from dashboard.html against a tiny fake DOM and the DATA of a built
// dashboard. Called by smoke/today.py:  node smoke/today_test.js dashboard.html [today-override]
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
const data = JSON.parse(/const DATA = (.*?);\n/s.exec(html)[1]);
const src = html.slice(html.indexOf("function renderToday()"), html.indexOf("// ---------- Kakeibo")).replace(/\{\{LOCALE\}\}/g, "en-US");  // the server fills this in
const helper = (name) => { const m = new RegExp("const " + name + " = [\\s\\S]*?\\n};?\\n").exec(html) || new RegExp("const " + name + " = .*\\n").exec(html); return m[0]; };

let failed = 0;
const check = (ok, name) => { console.log((ok ? "PASS " : "FAIL ") + name); if (!ok) failed++; };

class N {
  constructor(tag) { this.tag = tag; this.kids = []; this.attrs = {}; this._text = ""; this.className = ""; this.style = {}; }
  setAttribute(k, v) { this.attrs[k] = v; }
  // like a real DOM: a string becomes text, a node is added, and anything else (an array!) is turned into text
  append(...c) { for (const x of c) this.kids.push(x instanceof N ? x : { text: () => String(x) }); }
  replaceChildren(...c) { this.kids = []; this.append(...c); }
  addEventListener() {}
  set textContent(v) { this._text = v; }
  text() { return this._text + this.kids.map((k) => k.text()).join(" "); }
}
const nodes = { "today-body": new N("div") };
const document = { createElement: (t) => new N(t), createElementNS: (ns, t) => new N(t) };
const SESSION = { chat: true, server: true };
const fmt = (x) => "$" + Math.round(x).toLocaleString("en-US");
const body = `
${helper("el")}
${helper("scoreRing")}
${helper("niceName")}
const $ = (id) => nodes[id];
const money = (x, cents) => (x < 0 ? "-" : "") + fmt(Math.abs(x));
const isPosted = (t) => !t.p;
const addMonths = (k, n) => { const [y, m] = k.split("-").map(Number); const d = new Date(y, m - 1 + n, 1); return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0"); };
const kkDay = (iso) => new Date(iso + "T12:00").toLocaleString("en-US", { month: "short", day: "numeric" });
${src}
return renderToday;`;
// A pretend server for the money routine card: one week waiting for words, no plan, last quarter's check-up built.
const today = data.today;
let server = {
  "/api/kakeibo": { plan: null, reflections: { weeks: [{ start: "2000-01-03", end: "2000-01-09", due: true, saved: null },
                                                       { start: today, end: today, due: false, saved: null }] } },
  "/api/audits": { next: "2000-Q4", reports: [{ quarter: "2000-Q4" }] },
};
const fetch = async (url) => ({ ok: true, json: async () => server[url] });
const make = (DATA, session) => new Function("document", "nodes", "fmt", "DATA", "SESSION", "fetch", body)(document, nodes, fmt, DATA, session, fetch);
const settle = () => new Promise((r) => setTimeout(r, 0));

(async () => {
make(data, SESSION)();
await settle();
let t = nodes["today-body"].text();
check(!/\[object|undefined|NaN/.test(t), "no [object ...], undefined or NaN text anywhere on the tab");
if (data.score && data.score.score != null) check(t.includes(String(data.score.score)) && t.includes(data.score.verdict), "the money score tile shows the score and its verdict");
check(/Money score/.test(t) && /(Strong|Good|Fair|Needs|Weak|Not yet)/.test(t), "the score card has a verdict");
check(t.includes("Money score") && t.includes("Spent this month so far") && t.includes("Checking, next"), "shows the three tiles");
check(t.includes("Needs your attention") && t.includes("Coming up this week") && t.includes("This month"), "shows the three lists");
check(/Ask a question/.test(t), "quick links follow the session");
check(t.includes("Your money routine") && /A week is waiting for a few words/.test(t) && t.includes("Make the plan"),
      "the money routine shows a week waiting for its reflection and a month without a plan");
check(t.includes("October to December 2000 is ready") && t.includes("Open it"), "the routine shows the quarter's check-up is ready");
server["/api/kakeibo"] = { plan: { income: 4000, savings_target: 300 }, reflections: { weeks: [{ start: "2000-01-03", end: "2000-01-09", due: true, saved: { improve: "x" } }] } };
server["/api/audits"] = { next: "2001-Q1", reports: [{ quarter: "2000-Q4" }] };
make(data, SESSION)();
await settle();
t = nodes["today-body"].text();
check(t.includes("This month's plan is set: save $300 first") && t.includes("Reflect") && !/waiting for a few words/.test(t),
      "with the plan made and the weeks reflected on, the routine says so");
check(t.includes("January to March 2001 hasn't been built yet") && t.includes("Build it"), "and offers to build a check-up not made yet");
check(!/\[object|undefined|NaN/.test(t), "no [object ...], undefined or NaN text in the routine");
const mtd = data.txns.filter((x) => !x.p && x.f === "spend" && x.d.startsWith(data.today.slice(0, 7))).reduce((a, x) => a + x.amt, 0);
check(t.includes(fmt(mtd)), "month-to-date spending matches the transactions (" + fmt(mtd) + ")");

// an overdue card and a low forecast come up as needing attention
const d2 = JSON.parse(JSON.stringify(data));
d2.accounts.push({ id: "x", inst: "Test Bank", name: "Visa", type: "credit", overdue: true, min: 35, due: null });
d2.forecast.below_threshold = true;
d2.insights = [{ severity: "action", title: "Checking may dip low", detail: "Details here" }];
make(d2, { chat: false, server: false })();
t = nodes["today-body"].text();
check(t.includes("Test Bank Visa is overdue") && t.includes("Checking may dip low"), "overdue cards and action insights are listed");
check(!/Ask a question/.test(t) && !/money routine/.test(t), "no Ask link or money routine when the server doesn't offer them");

// nothing to report, and no optional data at all
const d3 = JSON.parse(JSON.stringify(data));
d3.insights = []; d3.accounts.forEach((a) => { a.overdue = false; a.due = null; }); d3.forecast = null; d3.score = null; d3.savings_plan = null; d3.budgets = null;
make(d3, null)();
t = nodes["today-body"].text();
check(t.includes("Nothing needs action right now.") && t.includes("No forecast") && t.includes("Not yet"), "copes with missing score, forecast, budgets and plan");

console.log(failed ? `${failed} check(s) failed.` : "All checks passed.");
process.exit(failed ? 1 : 0);
})();
