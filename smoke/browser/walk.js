// Drives a real browser through the app (called by smoke/browser_walk.py) and prints one JSON result per line.
//   node walk.js BROWSER PORT COOKIE SERVER_PID
const { launch, sleep } = require("./cdp.js");
const [browser, port, cookie, serverPid] = process.argv.slice(2);
const base = `http://127.0.0.1:${port}`;
const say = (name, ok, detail = "") => console.log(JSON.stringify({ name, ok, detail }));
const noise = (e) => /Permissions-Policy|beforeinstallprompt/.test(e.text);
const problems = (b) => b.events.filter((e) => !noise(e) && /exception|log\.error|console\.error|http\.(4|5)/.test(e.kind)).map((e) => `${e.kind}: ${e.text.slice(0, 120)}`);
const badText = `(document.body.innerText.match(/\\[object[^\\]]*\\]|undefined|NaN|Infinity/g) || []).slice(0, 3).join(", ")`;
// Server file names and developer words have no place in what people read.
// The page shown in the dashboard's panel has loaded (and, given a check, shows what the check looks for).
const PANEL_MS = 30000;   // loading a page into the panel; a busy machine (the whole suite running) has needed more than 10 s
const panel = (path, check = "true") => `(() => { const f = document.getElementById('frame'), d = f && f.contentDocument;
  return !!(d && d.readyState === 'complete' && d.location.pathname === '${path}' && !document.getElementById('pane-frame').hidden && (${check})); })()`;
const techText = `(document.body.innerText.match(/\\b[\\w.-]+\\.toml\\b|\\bdata\\/|README|Claude Code|\\/finance-review/g) || []).slice(0, 3).join(", ")`;

(async () => {
  const b = await launch(browser);
  await b.cookie("rexbank_session", cookie);

  // every page loads without script errors, CSP violations or broken text
  for (const [path, mustHave] of [["/", "Good "], ["/banks", "Banks"], ["/settings", "Reminders and alerts"], ["/household", "Who can sign in"], ["/help", "Help"], ["/admin", "Server admin"], ["/welcome", "Your households"]]) {
    await b.goto(base + path, 500);
    const text = await b.eval("document.body.innerText");
    say(`page ${path} shows ${mustHave}`, text.includes(mustHave), text.slice(0, 80));
    say(`page ${path} has no errors`, problems(b).length === 0, problems(b).join(" | "));
    say(`page ${path} has no broken text`, (await b.eval(badText)) === "", await b.eval(badText));
    if (process.env.WALK_SHOTS && path === "/admin") await b.shot(process.env.WALK_SHOTS + "/admin.png");
  }

  // the signed-in person is shown at the top right; clicking the name opens the account menu
  await b.goto(base + "/");
  const um = JSON.parse(await b.eval(`(() => { const btn = document.getElementById('userbtn'), r = btn.getBoundingClientRect();
    const closed = document.getElementById('um-pop').hidden; btn.click();
    const items = [...document.querySelectorAll('#um-pop a, #um-pop button')].map(e => e.textContent.trim());
    const open = !document.getElementById('um-pop').hidden;
    return JSON.stringify({ top: r.top, right: innerWidth - r.right, name: document.getElementById('um-name').textContent, closed, open, items,
      inSide: !!document.querySelector('#side #session, #side #who') }); })()`));
  say("the signed-in person is at the top right", um.top < 80 && um.right < 80 && um.name === "Ann", JSON.stringify(um));
  say("the account menu is closed until the name is clicked, then lists the account pages",
    um.closed && um.open && ["Banks", "Household", "Settings", "Help", "Sign out"].every((x) => um.items.includes(x)) && !um.inSide, JSON.stringify(um));
  await b.eval(`document.getElementById('pg-settings').click(), true`);
  await b.waitFor(panel("/settings"), PANEL_MS);
  say("choosing from the account menu opens the page and closes the menu",
    (await b.eval(`location.hash + (document.getElementById('um-pop').hidden ? ' closed' : ' open') + (document.getElementById('usermenu').hidden ? ' gone' : '')`)) === "#settings closed");
  await b.eval(`document.getElementById('userbtn').click(), document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })), true`);
  say("Escape closes the account menu", await b.eval(`document.getElementById('um-pop').hidden && document.activeElement.id === 'userbtn'`));

  // someone in two households switches between them from the account menu
  const houses = async () => JSON.parse(await b.eval(`(document.getElementById('userbtn').click(),
    JSON.stringify([...document.querySelectorAll('.um-houses button')].map(e => ({ t: e.textContent.trim(), on: e.getAttribute('aria-current') === 'true' }))))`));
  const hs = await houses();
  say("the account menu lists the person's households, the current one marked",
    hs.length === 2 && hs.some((h) => h.on && h.t === "Ann's household") && hs.some((h) => !h.on && h.t === "Beach house"), JSON.stringify(hs));
  if (process.env.WALK_SHOTS) await b.shot(process.env.WALK_SHOTS + "/household-menu.png", false);
  const pick = (name) => b.eval(`[...document.querySelectorAll('.um-houses button')].find(e => e.textContent.includes(${JSON.stringify(name)})).click(), true`);
  await pick("Beach house");
  await b.waitFor(`document.readyState === 'complete' && typeof SESSION === 'object' && SESSION && SESSION.household && SESSION.household.name === 'Beach house'`, 15000).catch(() => {});
  const now = await b.eval(`(typeof SESSION === 'object' && SESSION && SESSION.household ? SESSION.household.name : '') + ' / ' + document.getElementById('whoname').textContent`);
  say("switching reloads the dashboard on the other household, and the menu names it", now.startsWith("Beach house /") && now.includes("Beach house", 14), now);
  say("the other household's dashboard has no errors", problems(b).length === 0, problems(b).join(" | "));
  await houses();
  await pick("Ann's household");
  await b.waitFor(`document.readyState === 'complete' && typeof SESSION === 'object' && SESSION && SESSION.household && SESSION.household.id === 1`, 15000).catch(() => {});
  say("and back", (await b.eval(`SESSION.household.name`)) === "Ann's household");

  // on a phone, the forecast and tax tables keep every column on screen (no sideways scrolling)
  await b.viewport(390, 844, true);
  for (const [tab, sel] of [["cashflow", "#fc-events"], ["taxes", "#tab-taxes .tablewrap"]]) {
    await b.goto(base + "/#" + tab, 600);
    await sleep(700);
    const w = await b.eval(`(() => { const e = document.querySelector(${JSON.stringify(sel)}); return e ? JSON.stringify([e.scrollWidth, e.clientWidth]) : "null"; })()`);
    const [sw, cw] = JSON.parse(w) || [0, 1];
    say(`on a phone, the ${tab} table fits the screen`, sw <= cw + 1, w);
  }
  await b.viewport(1280, 900, false);

  // filters can be cleared in one click, and the account list is alphabetical
  await b.goto(base + "/#transactions", 600);
  await sleep(500);
  const labels = JSON.parse(await b.eval(`JSON.stringify([...document.querySelectorAll('#account option')].slice(1).map((o) => o.textContent))`));
  say("the account list is alphabetical", labels.length > 1 && labels.every((l, i) => i === 0 || labels[i - 1].localeCompare(l, undefined, { sensitivity: "base", numeric: true }) <= 0), labels.join(" | "));
  const shown = () => b.eval(`JSON.stringify([...document.querySelectorAll('.clear-filters')].map((x) => !x.hidden))`);
  say("Clear filters is hidden when nothing is filtered", (await shown()) === "[false,false]", await shown());
  await b.eval(`(() => { const q = document.getElementById('q'); q.value = 'zzz'; q.dispatchEvent(new Event('input')); return true; })()`);
  say("Clear filters appears once something is filtered", (await shown()) === "[true,true]", await shown());
  await b.eval(`(() => { document.querySelector('#tab-transactions .clear-filters').click(); return true; })()`);
  say("Clear filters empties the search and hides itself", (await shown()) === "[false,false]" && (await b.eval(`document.getElementById('q').value === '' && state.q === ''`)) === true, await shown());

  // WALK_SHOTS=dir: a picture of every tab, view and page, on a laptop and on a phone, for looking over by eye
  if (process.env.WALK_SHOTS) {
    const dir = process.env.WALK_SHOTS;
    const targets = ["today", "kakeibo", "goals", "checkup", "spending", "transactions", "cashflow", "debt", "advisor", "ask", "taxes", "banks", "household", "settings", "subscriptions", "help"];
    for (const [w, h, mobile, tag] of [[1280, 900, false, "d"], [390, 844, true, "m"]]) {
      await b.viewport(w, h, mobile);
      for (const t of targets) {
        await b.goto(base + "/#" + t, 600);
        await sleep(900);
        const views = JSON.parse(await b.eval(`JSON.stringify([...document.querySelectorAll('#tab-${t} .subtabs button, #frame ~ * .subtabs button')].map(e => e.textContent))`).catch(() => "[]"));
        await b.shot(`${dir}/${tag}-${t}.png`, !!process.env.WALK_FULL);
        const inFrame = ["banks", "household", "settings", "subscriptions"].includes(t);
        const n = inFrame ? Number(await b.eval(`document.getElementById('frame') && document.getElementById('frame').contentDocument ? document.getElementById('frame').contentDocument.querySelectorAll('.subtabs button').length : 0`)) : views.length;
        for (let i = 1; i < n; i++) {
          await b.eval(inFrame ? `document.getElementById('frame').contentDocument.querySelectorAll('.subtabs button')[${i}].click(), true` : `document.querySelectorAll('#tab-${t} .subtabs button')[${i}].click(), true`);
          await sleep(900);
          await b.shot(`${dir}/${tag}-${t}-${i}.png`, false);
        }
      }
    }
    await b.viewport(1280, 900, false);
  }

  // Help in the panel: a contents link scrolls the dashboard to that section, and "Back to top" returns
  await b.goto(base + "/#help", 0);
  await b.waitFor(panel("/help"), PANEL_MS);
  const hd = `document.getElementById('frame').contentDocument`;
  await b.eval(`${hd}.querySelector('.toc a[href="#ask"]').click(), true`);
  await b.waitFor("scrollY > 0", 5000).catch(() => {}); await b.settled("scrollY");  // no jump: the checks below say so
  const jump = JSON.parse(await b.eval(`JSON.stringify({ y: scrollY, top: Math.round(document.getElementById('frame').getBoundingClientRect().top + ${hd}.getElementById('ask').getBoundingClientRect().top),
    toc: Math.round(document.getElementById('frame').getBoundingClientRect().top + ${hd}.querySelector('.toc-side').getBoundingClientRect().top), hash: location.hash })`));
  say("Help's contents jump to the section", jump.y > 0 && jump.top >= 0 && jump.top < 60 && jump.hash === "#help", JSON.stringify(jump));
  say("Help's contents stay in view while reading", jump.toc >= 0 && jump.toc < 60, JSON.stringify(jump));
  await b.eval(`${hd}.querySelector('#ask .top').click(), true`);
  await b.settled("scrollY");
  say("Back to top returns to the top", (await b.eval(`scrollY`)) === 0);

  // a link to a Help section (here from the Banks page, which has no Plaid keys on the test server) opens Help there
  await b.goto(base + "/#banks", 0);
  await b.waitFor(panel("/banks", `d.querySelector('a[href="/#help/admin"]')`), PANEL_MS);
  await b.eval(`document.getElementById('frame').contentDocument.querySelector('a[href="/#help/admin"]').click(), true`);
  await b.waitFor(panel("/help") + " && location.hash === '#help'", PANEL_MS); await b.settled("scrollY");
  const ha = JSON.parse(await b.eval(`JSON.stringify({ hash: location.hash, page: document.getElementById('frame').dataset.page,
    top: Math.round(document.getElementById('frame').getBoundingClientRect().top + ${hd}.getElementById('admin').getBoundingClientRect().top) })`));
  say("a link to a Help section opens Help at that section", ha.hash === "#help" && ha.page === "help" && ha.top >= 0 && ha.top < 60, JSON.stringify(ha));

  // every dashboard tab
  await b.goto(base + "/");
  const tabs = await b.eval(`[...document.querySelectorAll('[role=tab][id]')].map(e=>e.id)`);
  say("dashboard has its tabs", tabs.length >= 10, tabs.join(","));
  for (const id of tabs) {
    b.events.length = 0;
    await b.eval(`document.getElementById(${JSON.stringify(id)}).click(), true`);
    await b.waitFor(`!document.getElementById('tab-' + ${JSON.stringify(id)}.slice(7)).hidden`);
    await sleep(250);  // a tab that fetches its data (Kakeibo, Quarterly review) has a moment to report errors
    say(`tab ${id} has no errors`, problems(b).length === 0, problems(b).join(" | "));
    say(`tab ${id} has no broken text`, (await b.eval(badText)) === "", await b.eval(badText));
    say(`tab ${id} shows no file names or developer words`, (await b.eval(techText)) === "", await b.eval(techText));
  }

  // the views inside a page: each one opens, shows only its own section, and has no errors
  for (const id of tabs) {
    await b.eval(`document.getElementById(${JSON.stringify(id)}).click(), true`);
    await b.waitFor(`!document.getElementById('tab-' + ${JSON.stringify(id)}.slice(7)).hidden`);
    const views = await b.eval(`[...document.querySelectorAll('.tab:not([hidden]) .subtabs:not([hidden]) button')].map(e=>e.textContent)`);
    for (const [i, name] of views.entries()) {
      b.events.length = 0;
      await b.eval(`document.querySelectorAll('.tab:not([hidden]) .subtabs button')[${i}].click(), true`);
      await sleep(120);
      const shown = await b.eval(`[...document.querySelectorAll('.tab:not([hidden]) [data-sub]')].filter(e => !e.hidden && !e.classList.contains('sub-off')).map(e => e.dataset.sub)`);
      say(`${id} view "${name}" shows only its own section`, shown.length > 0 && shown.every((x) => x === name), shown.join(","));
      say(`${id} view "${name}" has no errors`, problems(b).length === 0, problems(b).join(" | "));
    }
  }

  // one plan: category limits sit in Kakeibo, not in Spending; Today shows the money routine, loaded from the server
  const subs = async (tab) => { await b.goto(base + "/#" + tab, 300); return b.eval(`[...document.querySelectorAll('#tab-${tab} .subtabs button')].map(e => e.textContent)`); };
  const kk = await subs("kakeibo"), sp = await subs("spending");
  say("Kakeibo has a Category limits view and Spending no longer has Budgets", kk.includes("Category limits") && !sp.includes("Budgets"), kk.join(",") + " | " + sp.join(","));
  // one list of tips: the Advisor tab has them all, with the monthly review as its second view; the Overview no longer repeats them
  say("Spending starts with the month-by-month view, and the old Overview address lands there", sp[0] === "Month by month", sp.join(","));
  await b.goto(base + "/#overview", 400);
  say("an old #overview link lands on Spending's month-by-month view", (await b.eval(`location.hash`)) === "#spending/month-by-month", await b.eval(`location.hash`));
  await b.goto(base + "/#transactions/tidy-up", 400);
  say("an old #transactions/tidy-up link lands on Fix categories", (await b.eval(`location.hash`)) === "#transactions/fix-categories", await b.eval(`location.hash`));
  const adv = await subs("advisor");
  const tipsShown = await b.eval(`!!document.querySelector('#tab-advisor #insights .insight, #tab-advisor #insights p') && !document.querySelector('#tab-advisor [data-sub="Tips"]').classList.contains('sub-off')`);
  say("Advisor has Tips first, then Money score and the Monthly review", adv[0] === "Tips" && adv.includes("Monthly review") && adv.includes("Money score") && tipsShown, adv.join(",") + " tips shown: " + tipsShown);
  await b.goto(base + "/#advisor/monthly-review", 300);
  const rev = await b.eval(`!document.querySelector('#tab-advisor [data-sub="Monthly review"]').classList.contains('sub-off') && !!document.getElementById('review').textContent.trim()`);
  say("#advisor/monthly-review opens the review", rev, String(rev));
  // the menu is grouped by what you are doing, and the plan is called the Month plan
  const groups = await b.eval(`[...document.querySelectorAll('#tabs .grp')].map(e => e.textContent).join(",")`);
  say("menu groups: Home, Plan, Track, Insights", groups === "Home,Plan,Track,Insights", groups);
  say("the Kakeibo tab is called Month plan", (await b.eval(`document.getElementById('tabbtn-kakeibo').textContent`)).includes("Month plan"));
  await b.goto(base + "/#today", 0);
  await b.waitFor(`document.querySelector('#routine .routine-steps li:not(.muted)')`, 10000).catch(() => {});
  const rt = await b.eval(`(document.getElementById('routine') || {}).innerText || ''`);
  say("Today shows the money routine with its steps", /Each week/i.test(rt) && /Plan the month/.test(rt) && /Quarterly review/.test(rt) && !/Couldn't load/.test(rt), rt.slice(0, 200));

  // pages in the main panel: their views switch in place, without scrolling the page or moving the menu
  const PATHS = { banks: "/banks", household: "/household", settings: "/settings" };
  for (const [id, views] of [["banks", 2], ["household", 6], ["settings", 5]]) {
    await b.goto(base + "/#" + id, 0);
    await b.waitFor(panel(PATHS[id], "d.querySelectorAll('.subtabs button').length"), PANEL_MS);
    const n = await b.eval(`document.getElementById('frame').contentDocument.querySelectorAll('.subtabs button').length`);
    say(`${id} panel page has ${views} views`, n === views, String(n));
    for (let i = 0; i < views; i++) {
      b.events.length = 0;
      await b.eval(`document.getElementById('frame').contentDocument.querySelectorAll('.subtabs button')[${i}].click(), true`);
      // the panel takes the view's height on its next resize check
      await b.waitFor(`(() => { const f = document.getElementById('frame'); return f.offsetHeight <= Math.max(Math.ceil(f.contentDocument.body.getBoundingClientRect().height) + 40, 480); })()`, 2000).catch(() => {});
      const st = await b.eval(`JSON.stringify({ y: window.scrollY, side: document.getElementById('side').getBoundingClientRect().top, shown: [...document.getElementById('frame').contentDocument.querySelectorAll('[data-view]:not(button)')].filter(e => !e.hidden).length,
        frame: document.getElementById('frame').offsetHeight, body: Math.ceil(document.getElementById('frame').contentDocument.body.getBoundingClientRect().height) })`);
      const r = JSON.parse(st);
      say(`${id} view ${i + 1}: page stays put and the menu stays on screen`, r.y === 0 && r.side >= 0 && r.shown === 1, st);
      // The panel follows the view's height both ways: no blank stretch left over from a longer view.
      say(`${id} view ${i + 1}: the panel fits the view`, r.frame <= Math.max(r.body + 40, 480), st);
      say(`${id} view ${i + 1} has no errors`, problems(b).length === 0, problems(b).join(" | "));
    }
  }
  say("Settings has no file names or developer words", (await b.eval(`(document.getElementById('frame').contentDocument.body.innerText.match(/\\.toml|README/g) || []).join()`)) === "");
  say("Settings has no welcome-guide link", !(await b.eval(`document.getElementById('frame').contentDocument.body.textContent.includes('Welcome guide')`)));
  // Household: what one person saves is what everyone (and the advisor) reads; it survives a reload.
  await b.goto(base + "/household", 0);
  await b.waitFor(`document.getElementById('h-updated') && document.getElementById('h-updated').textContent !== ''`);
  await b.eval(`document.getElementById('h-goals').value = 'Walk check goal\\nSecond goal', document.getElementById('h-save').click(), true`);
  await b.waitFor(`document.getElementById('h-msg').textContent === 'Saved.'`, 10000).catch(() => {});
  await b.goto(base + "/household", 0);
  await b.waitFor(`document.getElementById('h-goals').value !== ''`, 10000).catch(() => {});
  say("Household: saved goals come back after a reload", (await b.eval(`document.getElementById('h-goals').value`)) === "Walk check goal\nSecond goal",
    await b.eval(`document.getElementById('h-goals').value + ' | ' + document.getElementById('h-msg').textContent`));
  // the household's savings rule: off unless ticked, and it stays as chosen
  say("Household: the savings rule starts off", (await b.eval(`document.getElementById('h-savings-rule').checked`)) === false);
  await b.eval(`document.getElementById('h-savings-rule').checked = true, document.getElementById('h-save').click(), true`);
  await b.waitFor(`document.getElementById('h-msg').textContent === 'Saved.'`, 10000).catch(() => {});
  await b.goto(base + "/household", 0);
  await b.waitFor(`document.getElementById('h-goals').value !== ''`, 10000).catch(() => {});
  say("Household: the savings rule stays ticked after a reload", (await b.eval(`document.getElementById('h-savings-rule').checked`)) === true);
  say("Household: every person in the household has a profile", (await b.eval(`document.querySelectorAll('.person').length`)) >= 1);
  say("Household page has no file names or developer words", (await b.eval(`(document.body.innerText.match(/\\.toml|README/g) || []).join()`)) === "");
  say("Household page has no errors", problems(b).length === 0, problems(b).join(" | "));
  // Household: who is in the household is edited here now
  await b.goto(base + "/household", 0);
  await b.waitFor(`document.querySelectorAll('#names input').length > 0`, 10000).catch(() => {});
  say("Household: the names of the household are on the Members view", (await b.eval(`[...document.querySelectorAll('#names input')].map(i => i.value).filter(Boolean).length`)) >= 1);
  await b.waitFor(`document.querySelectorAll('#accounts .acct').length > 0`, 10000).catch(() => {});
  say("Household > Members also lists who can sign in, with the invitation form", (await b.eval(`document.querySelectorAll('#accounts .acct').length > 0 && !!document.getElementById('inv-go') && !document.getElementById('signin').hidden`)) === true);
  // Reminders and alerts: now part of Settings
  await b.goto(base + "/settings", 0);
  await b.waitFor(`document.getElementById('low') && document.getElementById('low').value !== ''`, 10000).catch(() => {});
  say("Settings > Reminders and alerts: the low-balance warning is here", (await b.eval(`document.getElementById('low').value`)) !== "");
  // Settings, AI: the switch and what each part needs are shown
  await b.goto(base + "/settings", 0);
  await b.waitFor(`document.getElementById('ai-state') && document.getElementById('ai-state').children.length >= 4`, 10000).catch(() => {});
  const ai = await b.eval(`document.getElementById('ai-state').innerText + ' | ' + document.getElementById('ai-without').textContent`);
  say("Settings, AI: shows each part's state and what works without AI", /Monthly written review/.test(ai) && /works without AI/.test(ai), ai.slice(0, 200));
  // Bank sign-ins happen at the top of the tab, then land back in the dashboard's panel with the result.
  await b.goto(base + "/banks?eb=ok", 0);
  await b.waitFor(panel("/banks", `/Bank connected/.test((d.getElementById('msg') || {}).textContent || '')`), 10000).catch(() => {});
  const eb = JSON.parse(await b.eval(`JSON.stringify({ path: location.pathname + location.search + location.hash,
    msg: (document.getElementById('frame') && document.getElementById('frame').contentDocument.getElementById('msg') || {}).textContent || "" })`));
  say("back from a bank's sign-in, the result shows in the panel", eb.path === "/#banks" && /Bank connected/.test(eb.msg), JSON.stringify(eb));
  await b.goto(base + "/#banks", 0);
  await b.waitFor(panel("/banks", "d.defaultView.openLink"), PANEL_MS);
  await b.eval(`window.__stayed = true, document.getElementById('frame').contentWindow.openLink(null, null), true`);
  await b.waitFor(`!window.__stayed && ` + panel("/banks", `/aren't set up/.test((d.getElementById('msg') || {}).textContent || '')`), 10000).catch(() => {});
  // No Plaid keys on the test server, so Link can't start: it must still come back to the panel and say why.
  const pl = JSON.parse(await b.eval(`JSON.stringify({ path: location.pathname + location.search + location.hash, reloaded: !window.__stayed,
    msg: (document.getElementById('frame') && document.getElementById('frame').contentDocument.getElementById('msg') || {}).textContent || "" })`));
  say("Plaid started from the panel runs at the top of the tab and comes back", pl.reloaded && pl.path === "/#banks" && /aren't set up/.test(pl.msg), JSON.stringify(pl));

  // on a phone nothing sticks out sideways
  await b.viewport(390, 844, true);
  for (const path of ["/#today", "/#kakeibo", "/#transactions", "/banks", "/reminders", "/household", "/users"]) {
    await b.goto(base + path, 400);
    const w = await b.eval("document.documentElement.scrollWidth");
    say(`phone ${path} fits the screen`, w <= 392, `scroll width ${w}`);
  }
  await b.viewport(1280, 1000, false);

  // keyboard: the first Tab stop is the skip link
  await b.goto(base + "/");
  await b.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Tab", code: "Tab", windowsVirtualKeyCode: 9 });
  say("first Tab is the skip link", /skip/i.test(await b.eval("document.activeElement.textContent")));

  // offline copy: on, saved, then with the server really down it opens with a notice; off deletes it
  await b.goto(base + "/");
  say("service worker registers", !!(await b.waitFor("navigator.serviceWorker.getRegistration().then(r => !!(r && r.active))", 10000).catch(() => false)));
  await b.eval(`(() => { const e = [...document.querySelectorAll('button')].find(x => /offline copy/i.test(x.textContent)); e && e.click(); return !!e; })()`);
  say("turning the offline copy on saves it", !!(await b.waitFor("caches.open('rexbank-offline-v1').then(c => c.match('/__copy')).then(r => !!r)", 10000).catch(() => false)));
  await b.goto(base + "/");
  process.kill(Number(serverPid));  // really offline
  await sleep(300);
  await b.send("Page.reload");
  await b.waitFor("document.querySelector('.offline-banner')", 10000).catch(() => {});
  const off = await b.eval(`({banner: !!document.querySelector('.offline-banner'), text: document.body.innerText.length})`);
  say("offline: the saved copy opens with a notice", off.banner && off.text > 300, JSON.stringify(off));
  await b.close();
})().catch((e) => { say("walk finished without crashing", false, String(e.message || e).slice(0, 200)); process.exit(0); });  // exiting closes the browser (cdp.js)
