#!/usr/bin/env python3
"""Personal finance data pull from Plaid (read-only).

Usage:
  fin.py [--env sandbox|production] link            # open local Link page to connect an account
  fin.py [--env ...] link --update INSTITUTION       # repair a connection whose login expired
  fin.py [--env ...] sync                            # pull accounts, transactions, card liabilities
  fin.py [--env ...] accounts                        # list linked accounts and balances
  fin.py [--env ...] summary [--days N]              # spending overview
  fin.py [--env ...] dashboard                       # build and open data/dashboard-<env>.html
  fin.py [--env ...] advisor-pack                    # the summary the review is given (advisor-pack.json)
  fin.py [--env ...] review                          # write this month's review now (the server's AI service)
  fin.py [--env ...] unlink ITEM_ID                  # revoke a connection at Plaid and forget it
  fin.py db-key | encrypt-db | rekey-db | db-backup OUT   # database encryption at rest (docs/encryption.md)
  fin.py [--env ...] rotate-key                      # re-encrypt bank tokens with the newest TOKEN_ENCRYPTION_KEY
  fin.py [--env ...] signout-all [--email ADDRESS]   # end all signed-in web sessions (or one person's)
  fin.py sandbox-seed                                # create a fake test item without Link
  fin.py demo-seed                                   # a made-up household to try the app (no bank needed)
  fin.py import-csv FILE --institution NAME --account NAME   # any bank's CSV export
  fin.py import-ofx FILE                             # an OFX/QFX download from a bank or card
"""

import argparse
import calendar
import contextlib
import json
import os
import re
import secrets
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import branding
import classify
import db
import insights
import notify
import profiles
import secretstore



def reviews_dir(env: str | None = None) -> Path:
    """The current household's monthly reviews (data/households/<id>/reviews)."""
    return db.household_dir(env or os.environ.get("PLAID_ENV", "production")) / "reviews"

LINK_PORT = 8765

from sources.plaid import (ApiException, create_link_token, linked_institution, make_client,
                           plaid_error, register_item, remove_item, sandbox_public_token, sync_all)


def cmd_link(args):
    client = make_client(args.env)
    update_token = update_label = None
    if args.update:
        conn = db.connect(args.env)
        item = conn.execute("SELECT * FROM items WHERE item_id = ? OR institution_name LIKE ?",
                            (args.update, f"%{args.update}%")).fetchall()
        conn.close()
        if len(item) != 1:
            sys.exit(f"--update must match exactly one linked item (matched {len(item)}).")
        update_label = item[0]["institution_name"]
        update_token = secretstore.get_token(args.env, item[0]["item_id"])
        if not update_token:
            sys.exit(f"No access token stored for {update_label}.")
    csrf = secrets.token_urlsafe(24)
    page = (
        (Path(__file__).parent / "link.html").read_text()
        .replace("{{ENV}}", args.env).replace("{{CSRF}}", csrf)
    )
    allowed_hosts = {f"127.0.0.1:{LINK_PORT}", f"localhost:{LINK_PORT}"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, status, body, ctype="application/json"):
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.headers.get("Host") not in allowed_hosts:
                return self._send(403, {"error": "bad host"})
            if self.path == "/":
                return self._send(200, page, "text/html; charset=utf-8")
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if (self.headers.get("Host") not in allowed_hosts
                    or self.headers.get("X-CSRF") != csrf):
                return self._send(403, {"error": "forbidden"})
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            try:
                if self.path == "/api/link_token":
                    return self._send(200, {"link_token": create_link_token(client, "local-user", update_token)})
                if self.path == "/api/exchange" and update_token:
                    print(f"  reconnected {update_label}")
                    return self._send(200, {"institution": update_label, "accounts": "existing"})
                if self.path == "/api/exchange":
                    conn = db.connect(args.env)
                    try:
                        dup = linked_institution(conn, (body.get("institution") or {}).get("institution_id"))
                        if dup:
                            return self._send(409, {"error": f"{dup['institution_name']} is already linked. "
                                                             f"Use: fin.py link --update instead."})
                        name, n, _ = register_item(client, conn, args.env, body["public_token"])
                    finally:
                        conn.close()
                    print(f"  linked {name} ({n} account(s))")
                    return self._send(200, {"institution": name, "accounts": n})
                self._send(404, {"error": "not found"})
            except ApiException as e:
                err = plaid_error(e)
                print(f"  Plaid error: {err.get('error_code')}: {err.get('error_message')}")
                self._send(502, {"error": err.get("error_message") or err.get("error_code")})

    server = ThreadingHTTPServer(("127.0.0.1", LINK_PORT), Handler)
    url = f"http://127.0.0.1:{LINK_PORT}/"
    print(f"Link page ({args.env}): {url}\nPress Ctrl+C when you're done linking accounts.")
    threading.Timer(0.5, webbrowser.open, (url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped. Run `fin.py sync` to pull data.")


def cmd_sandbox_seed(args):
    client = make_client("sandbox")
    conn = db.connect("sandbox")
    public_token = sandbox_public_token(client)
    name, n, _ = register_item(client, conn, "sandbox", public_token)
    print(f"Seeded sandbox item: {name} ({n} account(s))")


def cmd_sync(args):
    conn = db.connect(args.env)
    if not conn.execute("SELECT 1 FROM items LIMIT 1").fetchone():
        sys.exit(f"No linked items in {args.env}. Run `fin.py --env {args.env} link` first.")
    conn.close()
    failed = sync_all(args.env)
    for label, code in failed:
        if code == "ITEM_LOGIN_REQUIRED":
            print(f"  {label} needs you to log in again: fin.py --env {args.env} link --update \"{label}\"")
    if failed:
        sys.exit("Sync failed for: " + ", ".join(label for label, _ in failed))


# --- reports ----------------------------------------------------------------

def local_time(utc: str | None) -> str:
    """'YYYY-MM-DD HH:MM:SS' from SQLite's datetime('now') (UTC) as local time, e.g. '2026-10-07 07:02 EDT'."""
    if not utc:
        return "never"
    import datetime
    import settings
    t = datetime.datetime.fromtimestamp(calendar.timegm(time.strptime(utc[:19], "%Y-%m-%d %H:%M:%S")), settings.zone())
    return t.strftime("%Y-%m-%d %H:%M %Z")


def money(x):
    if x is None:
        return ""
    return f"-${-x:,.2f}" if x < 0 else f"${x:,.2f}"


def cmd_accounts(args):
    conn = db.connect(args.env)
    rows = conn.execute(
        """SELECT i.institution_name, a.name, a.mask, a.type, a.subtype,
                  a.balance_current, a.balance_available, a.balance_limit,
                  c.next_payment_due_date, c.minimum_payment_amount, c.last_statement_balance
           FROM accounts a JOIN items i USING (item_id)
           LEFT JOIN credit_liabilities c USING (account_id)
           ORDER BY i.institution_name, a.type, a.name"""
    ).fetchall()
    if not rows:
        sys.exit("No accounts yet.")
    for r in rows:
        line = (f"{r['institution_name']:<24} {r['name'][:28]:<28} ••{r['mask'] or '----'} "
                f"{r['subtype'] or r['type']:<12} {money(r['balance_current']):>13}")
        if r["type"] == "credit":
            if r["balance_limit"]:
                line += f"  limit {money(r['balance_limit'])}"
            if r["next_payment_due_date"]:
                line += (f"  due {r['next_payment_due_date']}"
                         f" (stmt {money(r['last_statement_balance'])},"
                         f" min {money(r['minimum_payment_amount'])})")
        print(line)


def cmd_summary(args):
    conn = db.connect(args.env)
    since = time.strftime("%Y-%m-%d", time.localtime(time.time() - args.days * 86400))
    txns = [t for t in classify.classify(conn) if not t["pending"] and t["date"] >= since]

    income = -sum(t["amount"] for t in txns if t["flow"] == "income")
    spend = [t for t in txns if t["flow"] == "spend"]
    debt = sum(t["amount"] for t in spend if t["group"] in classify.DEBT_GROUPS)
    everyday = sum(t["amount"] for t in spend) - debt

    def totals(key):
        out = {}
        for t in spend:
            k = key(t)
            n, v = out.get(k, (0, 0.0))
            out[k] = (n + 1, v + t["amount"])
        return sorted(out.items(), key=lambda kv: -kv[1][1])

    print(f"Last {args.days} days ({args.env})")
    print(f"  Income:            {money(income)}")
    print(f"  Everyday spending: {money(everyday)}")
    print(f"  Debt payments:     {money(debt)}")
    print(f"  Net:               {money(income - everyday - debt)}\n")
    print("By category:")
    for k, (n, v) in totals(lambda t: t["group"]):
        print(f"  {k:<32} {money(v):>12}  ({n})")
    print("\nTop merchants:")
    for k, (n, v) in totals(display_name)[:10]:
        print(f"  {k[:32]:<32} {money(v):>12}  ({n})")


def display_name(t) -> str:
    """The household's custom name if they renamed it, else the original name."""
    return t.get("custom_name") or classify.original_name(t)


def card_member(owner: str | None) -> str | None:
    """'BLAIR A SMITH 2010' -> 'Blair ··2010' (Amex sets this per card)."""
    if not owner:
        return None
    parts = owner.split()
    last4 = parts[-1] if parts[-1].isdigit() else ""
    return f"{parts[0].title()} ··{last4}" if last4 else parts[0].title()


def markdown_to_html(md: str) -> str:
    """Small Markdown subset for advisor reviews: headings, paragraphs, lists,
    tables, **bold**, *italic*, `code`. Input is escaped first."""
    import html as h

    def inline(text):
        text = h.escape(text)
        text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
        text = re.sub(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"<em>\1</em>", text)
        return re.sub(r"`(.+?)`", r"<code>\1</code>", text)

    out, para, lst, table = [], [], None, []

    def flush():
        nonlocal para, lst, table
        if para:
            out.append("<p>" + inline(" ".join(para)) + "</p>"); para = []
        if lst:
            out.append(f"<{lst[0]}>" + "".join(f"<li>{inline(i)}</li>" for i in lst[1]) + f"</{lst[0]}>"); lst = None
        if table:
            rows = [[c.strip() for c in r.strip().strip("|").split("|")] for r in table
                    if not re.fullmatch(r"\|?[\s:|-]+\|?", r.strip())]
            if rows:
                head = "".join(f"<th>{inline(c)}</th>" for c in rows[0])
                body = "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in rows[1:])
                out.append(f"<div class='tablewrap'><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")
            table = []

    for line in md.splitlines():
        if not line.strip():
            flush(); continue
        if line.lstrip().startswith("|"):
            if para or lst: flush()
            table.append(line); continue
        if table: flush()
        if m := re.match(r"^(#{1,4})\s+(.*)", line):
            flush(); lvl = min(len(m.group(1)) + 1, 4)
            out.append(f"<h{lvl}>{inline(m.group(2))}</h{lvl}>"); continue
        if m := re.match(r"^\s*(?:[-*]|(\d+)\.)\s+(.*)", line):
            kind = "ol" if m.group(1) else "ul"
            if para: flush()
            if lst and lst[0] != kind: flush()
            lst = lst or (kind, [])
            lst[1].append(m.group(2)); continue
        if lst and line.startswith("  "):
            lst[1][-1] += " " + line.strip(); continue
        if lst: flush()
        para.append(line.strip())
    flush()
    return "\n".join(out)


def latest_review(env: str | None = None) -> dict | None:
    folder = reviews_dir(env)
    files = sorted(folder.glob("*.md")) if folder.exists() else []
    if not files:
        return None
    f = files[-1]
    text = f.read_text()
    # html for the web page; the Markdown itself for the apps, which draw it natively.
    return {"file": f.name, "html": markdown_to_html(text), "markdown": text,
            "written": time.strftime("%Y-%m-%d", time.localtime(f.stat().st_mtime))}


def chat_last_synced(conn) -> dict:
    """Last successful sync per institution (UTC); same shape as the chat overview."""
    import chat
    return chat.last_synced(conn)


def _month_plan_pack(conn) -> dict:
    """Last full month's plan against what happened, and what the household wrote about it, for the review."""
    import kakeibo
    today = insights.date.today()
    last = insights.full_months_back(1, today)[0][:7]
    st = kakeibo.status(conn, classify.classify(conn), last, today)
    return {"month": last, "had_plan": st["plan"] is not None, "came_in": st["income_actual"], "save_first": st["savings_target"],
            "spent": st["spent"], "kept": st["saved_so_far"],
            "buckets": [{k: b[k] for k in ("bucket", "spent", "target", "limits")} for b in st["buckets"]],
            "written": kakeibo.written(conn, [last, today.isoformat()[:7]])}


def advisor_pack(conn, env: str) -> dict:
    """A compact, aggregated summary of the household for the monthly review (review.py)."""
    import_old_files(conn, env)
    advice = insights.build(conn, display_name)
    accounts = [dict(r) for r in conn.execute(
        """SELECT i.institution_name, a.name, a.mask, a.type, a.subtype, a.balance_current, a.balance_limit,
                  c.last_statement_balance, c.next_payment_due_date, c.aprs
           FROM accounts a JOIN items i USING (item_id) LEFT JOIN credit_liabilities c USING (account_id)""")]
    for a in accounts:
        a["aprs"] = json.loads(a["aprs"]) if a["aprs"] else None
    for r in advice["recurring"]:
        r["owner"] = card_member(r["owner"])
    # The 40 largest individual spending items of the last 3 months, for context.
    since = insights.full_months_back(3, insights.date.today())[0]
    big = sorted((t for t in classify.classify(conn)
                  if t["flow"] == "spend" and not t["pending"] and t["date"] >= since),
                 key=lambda t: -t["amount"])[:40]
    pack = {
        **advice,
        "last_synced_at": chat_last_synced(conn),
        "net_worth": {k: v for k, v in __import__("balances").net_worth(conn).items() if k != "positions"},
        "cash_forecast": __import__("forecast").build(conn),
        "budgets": __import__("budgets").status(conn, classify.classify(conn)),
        "goals": [{k: v for k, v in g.items() if k not in ("history", "accounts")} for g in
                  __import__("goals").status(conn, classify.classify(conn), advice["essentials_per_month"],
                                             advice["loans"])["goals"]],
        "accounts": accounts,
        "largest_recent_spending": [{"date": t["date"], "merchant": display_name(t), "amount": t["amount"],
                                     "group": t["group"], "card_member": card_member(t["account_owner"])} for t in big],
        "previous_reviews": [f.name for f in sorted(reviews_dir(env).glob("*.md"))] if reviews_dir(env).exists() else [],
        "month_plan": _month_plan_pack(conn),
        "notes": [
            "Plaid sign convention was normalized: income/everyday/debt are positive dollar amounts per month.",
            "'everyday' excludes mortgage and loan payments ('debt'). Work-reimbursed expenses and transfers "
            "between own accounts are excluded from both. Venmo/PayPal paybacks reduce everyday spending.",
            "monthly[].by_group holds per-category spending; negative 'Reimbursements' nets against the rest.",
            "monthly[]." + profiles.savings_note(conn),
        ],
    }
    return pack


def cmd_advisor_pack(args):
    """Write the review's summary to the household's folder, to see what the AI is given."""
    conn = db.connect(args.env)
    out = db.household_dir(args.env) / "advisor-pack.json"
    out.write_text(json.dumps(advisor_pack(conn, args.env), indent=1, default=str))
    conn.close()
    print(f"Wrote {out}")


def cmd_review(args):
    """Write this month's review now with the server's AI service (as the monthly job does)."""
    import review
    path = review.write(args.env)
    print(f"Wrote {path}")


def script_json(value) -> str:
    """JSON safe to place inside a <script> element. Every "<" becomes \\u003c, so
    no text (transaction names, custom names, notes) can close the element
    ("</script>") or switch the HTML parser into comment mode ("<!--<script").
    json.dumps's ASCII escaping already covers U+2028/U+2029."""
    return json.dumps(value, separators=(",", ":")).replace("<", "\\u003c")


API_VERSION = 2  # 2: households (role is per household, X-Household);  bump when a field the apps read changes meaning or goes away; adding fields doesn't need it


def import_old_files(conn, env: str = "production") -> None:
    """Move household.toml, profile.toml, loans.toml and advisor-feedback.md (in the household's folder) into the
    database, once (profiles.import_files). Problems are logged, not fatal: the file stays and is tried again."""
    done, problems = profiles.import_files(conn, db.household_dir(env), env=env)
    if done:
        print("[profiles] moved into the database: " + ", ".join(done), flush=True)
    for p in problems:
        print(f"[profiles] couldn't import {p}", flush=True)


def build_payload(env: str) -> dict | None:
    """Everything the dashboard and the apps show, as plain data. None if there's no data yet."""
    conn = db.connect(env)
    try:
        import_old_files(conn, env)
        return _payload(conn, env)
    finally:
        conn.close()


def _payload(conn, env: str) -> dict | None:
    txns = classify.classify(conn)
    if not txns:
        return None
    accounts = [dict(r) for r in conn.execute(
        """SELECT a.account_id, i.institution_name, a.name, a.mask, a.type, a.subtype,
                  a.balance_current, a.balance_limit, c.last_statement_balance,
                  c.minimum_payment_amount, c.next_payment_due_date, c.is_overdue
           FROM accounts a JOIN items i USING (item_id)
           LEFT JOIN credit_liabilities c USING (account_id)
           ORDER BY a.type = 'loan', a.type = 'credit', i.institution_name, a.name""")]
    coverage = [dict(r) for r in conn.execute(
        """SELECT i.institution_name AS label, MIN(t.date) AS start,
                  json_group_array(DISTINCT a.account_id) AS ids
           FROM transactions t JOIN accounts a USING (account_id) JOIN items i USING (item_id)
           GROUP BY i.item_id""")]
    for c in coverage:
        c["ids"] = json.loads(c["ids"])
    synced = conn.execute("SELECT MAX(last_synced_at) FROM items").fetchone()[0]
    advice = insights.build(conn, display_name)
    for r in advice["recurring"]:
        r["owner"] = card_member(r["owner"])
    review = latest_review(env)
    import balances, forecast
    worth = balances.net_worth(conn)
    worth.pop("positions", None)
    fc = forecast.build(conn)
    if fc and fc["below_threshold"]:
        advice["insights"].insert(0, {
            "id": "forecast_low", "severity": "action", "impact": None,
            "title": f"Checking may dip to {money(fc['low']['balance'])} around {fc['low']['date']}",
            "detail": f"Projected from paychecks, recurring bills, card autopays and typical spending (Cash flow tab). "
                      f"That's below your {money(fc['threshold'])} buffer: consider moving money from savings ahead of it."})

    import budgets
    bud = budgets.status(conn, txns)
    over = [b for b in bud["budgets"] if b["state"] in ("over", "pace")]
    if over:
        advice["insights"].insert(0, {
            "id": "budgets", "severity": "watch", "impact": None,
            "title": ", ".join(b["category"] for b in over[:3]) + (" and more" if len(over) > 3 else "")
                     + (" is" if len(over) == 1 else " are") + " over or on pace to exceed this month's budget",
            "detail": "; ".join(f"{b['category']}: {money(b['spent'])} of {money(b['budget'])}"
                                + (f", on pace for {money(b['projected'])}" if b["state"] == "pace" else "")
                                for b in over) + ". Details on the Spending tab."})

    import goals as goals_mod, taxes
    import score as score_mod, savings_plan
    import retirement
    goal_status = goals_mod.status(conn, txns, advice["essentials_per_month"], advice["loans"],
                                   own_buffer=advice.get("own_buffer"))
    for g in goal_status["goals"]:
        if g["state"] == "behind" and g["kind"] != "payment":
            advice["insights"].insert(0, {
                "id": f"goal_{g['id']}", "severity": "watch", "impact": None,
                "title": f"Goal “{g['name']}” is behind pace",
                "detail": (f"At the recent pace it lands around {g['projected']}, after the {g['target_date']} target"
                           + (f"; it needs about {money(g['needed_per_month'])}/month." if g.get("needed_per_month") else ".")
                           + " Details on the Goals tab.")})
        elif g["state"] == "behind":
            advice["insights"].insert(0, {
                "id": f"goal_{g['id']}", "severity": "watch", "impact": None,
                "title": f"Last month's “{g['name']}” payment came up short",
                "detail": f"Payments to {g['payee']} were below the {money(g['target'])} monthly goal. Details on the Goals tab."})

    used_by, auto_members = classify.account_users(conn), classify.accounts_with_card_members(conn)
    now = time.localtime()
    payload = {
        "api_version": API_VERSION,
        "env": env,
        "today": time.strftime("%Y-%m-%d", now),
        "generated": time.strftime("%Y-%m-%d %H:%M", now),
        "synced": local_time(synced),
        "coverage": coverage,
        "accounts": [{
            "id": a["account_id"], "inst": a["institution_name"], "name": a["name"],
            "mask": a["mask"], "type": a["type"], "subtype": a["subtype"],
            "balance": a["balance_current"], "limit": a["balance_limit"],
            "stmt": a["last_statement_balance"], "min": a["minimum_payment_amount"],
            "due": a["next_payment_due_date"], "overdue": bool(a["is_overdue"]),
            # Who uses it: per charge when the card reports card members, else the setting.
            "used_by": "card" if a["account_id"] in auto_members else used_by.get(a["account_id"], classify.SHARED),
        } for a in accounts],
        "people": classify.household(conn),
        "txns": [{
            "id": t["transaction_id"], "a": t["account_id"], "d": t["date"],
            "n": display_name(t), "raw": t["name"] or "", "amt": round(t["amount"], 2),
            **({"on": t["original_name"]} if t.get("custom_name") else {}),
            **({"rid": t["rule_id"], "rs": t["rule_scope"], "rc": t["rule_category"] or ""} if t.get("rule_id") else {}),
            **({"og": t["original_group"]} if t.get("original_group") else {}),
            "g": t["group"], "f": t["flow"], "p": bool(t["pending"]),
            "o": card_member(t["account_owner"]), "u": t["spent_by"],
            **({"s": 1} if t.get("from_savings") else {}),
            # Split parts: the original transaction, part number, part count, full amount, note.
            **({"sp": t["split_of"], "spi": t["split_index"], "spn": t["split_count"], "spt": round(t["split_total"], 2),
                "sn": t["split_note"]} if t.get("split_of") else {}),
            **({"ss": 1} if t.get("split_stale") else {}),
        } for t in txns],
        "insights": advice["insights"],
        "loans": advice["loans"],
        "recurring": advice["recurring"],
        "review": review,
        "net_worth": worth,
        "forecast": fc,
        "budgets": bud,
        "score": score_mod.compute(conn, advice, fc, bud),
        "savings_plan": savings_plan.build(goal_status["goals"], *savings_plan.default_capacity(conn, advice), forecast=fc,
                                          focus=savings_plan.focus_on(conn)),
        "goals": goal_status,
        "retirement": retirement.build(conn, [dict(a) for a in accounts], spend_per_year(advice)),
        "taxes": taxes.summary(txns) if taxes.enabled() else None,
    }
    return payload


def spend_per_year(advice: dict) -> float | None:
    """What the household spends in a year (everyday plus debt payments, last 12 months), for comparing with
    retirement income."""
    s = advice["summary"]
    v = (s["everyday"]["last12"] + s["debt"]["last12"]) * 12
    return round(v, 2) if v > 0 else None


def ui_tokens() -> str:
    """The design tokens from static/ui.css (light, dark, and the theme switch), the one place they are kept."""
    css = (Path(__file__).parent / "static" / "ui.css").read_text()
    m = re.search(r"/\* tokens: start \*/\n(.*?)/\* tokens: end \*/", css, re.S)
    if not m:
        raise ValueError("static/ui.css has no tokens block")
    return m.group(1)


def dashboard_template() -> str:
    """dashboard.html with the shared design tokens filled in (everything but the data)."""
    return (Path(__file__).parent / "dashboard.html").read_text().replace("/*__TOKENS__*/", ui_tokens(), 1)


def build_dashboard(env: str) -> Path | None:
    """Write the current household's dashboard-<env>.html and the same data as dashboard-<env>.json (what
    GET /api/dashboard serves to the apps), in its folder. Returns None if there's no data (any more): then an
    older dashboard is removed, so the household looks as it did before it had data (removing the demo data)."""
    payload = build_payload(env)
    out = db.household_dir(env) / f"dashboard-{env}.html"
    if payload is None:
        for path in (out, out.with_suffix(".json")):
            path.unlink(missing_ok=True)
        return None
    template = dashboard_template()
    for path, text in ((out.with_suffix(".json"), json.dumps(payload, separators=(",", ":"), ensure_ascii=False)),
                       (out, template.replace("/*__DATA__*/null", script_json(payload)))):
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text)
        tmp.replace(path)  # atomic, so the web server never serves a half-written file
    return out


def cmd_dashboard(args):
    out = build_dashboard(args.env)
    if not out:
        sys.exit("No transactions yet. Run `fin.py sync` first.")
    print(f"Wrote {out}")
    if not args.no_open:
        webbrowser.open(out.as_uri())


def cmd_export_for_server(args):
    """Package production data for the container: a copy of the database with
    the Keychain access tokens encrypted inside it (the household profiles and loans
    live in it too), the reviews, and a server.env with the Plaid keys and freshly generated secrets. Prints no secrets."""
    import os
    import shutil
    import sqlite3
    from cryptography.fernet import Fernet
    import keychain

    out = Path(args.out)
    if out.exists():
        sys.exit(f"{out} already exists; pick a new folder.")
    data = out / "data"
    data.mkdir(parents=True)
    os.chmod(out, 0o700)

    src = sqlite3.connect(db.household_path("production", db.household_id("production")))
    dst = sqlite3.connect(data / "finances-production.db")
    src.backup(dst)  # consistent snapshot even if a sync is running
    src.close()
    dst.close()
    conn = sqlite3.connect(data / "finances-production.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(db.SCHEMA)
    if "last_error" not in {r[1] for r in conn.execute("PRAGMA table_info(items)")}:
        conn.execute("ALTER TABLE items ADD COLUMN last_error TEXT")

    key = Fernet.generate_key()
    fernet = Fernet(key)
    moved = missing = 0
    for item in conn.execute("SELECT item_id, institution_name FROM items").fetchall():
        token = keychain.get_token("production", item["item_id"])
        if token:
            secretstore.store_encrypted(conn, item["item_id"], token, fernet)
            moved += 1
        else:
            print(f"  no Keychain token for {item['institution_name']}; it will need relinking")
            missing += 1
    conn.close()

    folder = db.household_dir("production")
    for name in ("household.toml", "loans.toml", "profile.toml", "advisor-feedback.md"):   # not imported yet
        if (folder / name).exists():
            shutil.copy2(folder / name, data / name)
    if reviews_dir("production").exists():
        shutil.copytree(reviews_dir("production"), data / "reviews")

    client_id, secret = keychain.api_keys("production")
    filled = {
        "PLAID_CLIENT_ID": client_id, "PLAID_SECRET_PRODUCTION": secret,
        "TOKEN_ENCRYPTION_KEY": key.decode(), "SESSION_SECRET": secrets.token_hex(32),
    }
    lines = []
    for line in (Path(__file__).parent / ".env.example").read_text().splitlines():
        name = line.removeprefix("# ").split("=", 1)[0]   # the example leaves most settings commented out
        lines.append(f"{name}={filled[name]}" if name in filled and "=" in line else line)
    env_file = out / "server.env"
    env_file.touch(mode=0o600)
    env_file.write_text("\n".join(lines) + "\n")
    print(f"Wrote {out}: {moved} encrypted bank connection(s)" + (f", {missing} missing" if missing else "")
          + ", reviews, and server.env (Plaid keys and generated secrets filled in).")


def cmd_db_key(args):
    """Print a new random database key (for DB_KEY)."""
    print(secrets.token_hex(32))


def _table_counts(conn) -> dict:
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
    return {n: conn.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in sorted(names)}


def _databases(env: str) -> list[tuple[Path, str]]:
    """Every database file of this install for `env`: (path, key name) for the server and each household."""
    import households
    found = [(db.server_path(env), f"server:{env}")]
    for hid in households.ids(env):
        found.append((db.household_path(env, hid), f"household:{db.folder_name(env, hid)}"))
    return found


@contextlib.contextmanager
def _without_key():
    """Run with encryption off (DB_KEY and DB_KEY_FILE hidden), for reading still-plain files."""
    saved = {k: os.environ.pop(k) for k in ("DB_KEY", "DB_KEY_FILE") if k in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)


def _encrypt_file(path: Path, key: str) -> tuple[Path, dict]:
    """Encrypt one plain file into path.encrypting and check it; returns (that file, table counts)."""
    driver = db.sqlcipher()
    new = path.with_name(path.name + ".encrypting")
    if new.exists():
        sys.exit(f"{new.name} is left over from an earlier try; delete it and run again.")
    plain = driver.connect(str(path))
    try:
        version = plain.execute("PRAGMA user_version").fetchone()[0]
        before = _table_counts(plain)
        plain.execute(f"ATTACH DATABASE '{new}' AS enc KEY \"x'{key}'\"")
        plain.execute("SELECT sqlcipher_export('enc')")
        plain.execute(f"PRAGMA enc.user_version = {int(version)}")
        plain.execute("DETACH DATABASE enc")
    finally:
        plain.close()
    check = db.open_encrypted(new, key)
    try:
        result = check.execute("PRAGMA integrity_check").fetchone()[0]
        after = _table_counts(check)
    finally:
        check.close()
    if result != "ok" or after != before:
        new.unlink(missing_ok=True)
        sys.exit(f"The encrypted copy of {path.name} did not match (integrity: {result}); nothing was changed.")
    return new, after


def cmd_encrypt_db(args):
    """Encrypt every plain database of the install (the server's and each household's) with keys derived from DB_KEY.
    Stop the app first."""
    import datetime
    import shutil
    if not db.db_key():
        sys.exit("Set DB_KEY (or DB_KEY_FILE) first. `fin.py db-key` makes a key; keep a copy apart from this machine.")
    if db.is_plain_file(db.server_path(args.env)) is False:   # done before (or a new household since): list with the key
        files = _databases(args.env)
    else:
        with _without_key():   # still plain: find them (and finish an older install's move) without the key
            files = _databases(args.env)
    done = 0
    for path, keyname in files:
        key = db.key_for(keyname)
        state = db.is_plain_file(path)
        shown = path.relative_to(db.DATA_DIR)
        if state is None:
            continue
        if state is False:
            db.open_encrypted(path, key).close()   # already encrypted: check it opens with its key
            print(f"{shown}: already encrypted with this key.")
            continue
        new, after = _encrypt_file(path, key)
        kept = path.with_name(f"{path.name}.plain-{datetime.date.today():%Y%m%d}")
        shutil.move(path, kept)
        os.chmod(kept, 0o600)
        shutil.move(new, path)
        os.chmod(path, 0o600)
        done += 1
        print(f"Encrypted {shown}: {len(after)} tables, {sum(after.values())} rows, integrity ok. "
              f"The old PLAIN file is kept beside it as {kept.name}.")
    if done:
        print("Start the app and check it works, then delete the *.plain-* files (and any old backups of the plain")
        print("databases) so no readable copy remains.")


def cmd_rekey_db(args):
    """Change the master key: DB_KEY is the current one, DB_KEY_NEW the new one. Every database is re-encrypted under
    its key derived from the new one. Stop the app first."""
    key = db.db_key()
    new = (os.environ.get("DB_KEY_NEW") or "").strip().lower()
    if not key or not re.fullmatch(r"[0-9a-f]{64}", new):
        sys.exit("Set DB_KEY to the current key and DB_KEY_NEW to the new one (64 hex characters; `fin.py db-key`).")
    files = _databases(args.env)
    for path, keyname in files:   # every file opens with the current key before anything changes
        db.open_encrypted(path, db.derived_key(key, keyname)).close()
    for path, keyname in files:
        conn = db.open_encrypted(path, db.derived_key(key, keyname))
        try:
            conn.execute(f"PRAGMA rekey = \"x'{db.derived_key(new, keyname)}'\"")
        finally:
            conn.close()
        db.open_encrypted(path, db.derived_key(new, keyname)).close()
        print(f"{path.relative_to(db.DATA_DIR)}: re-encrypted.")
    print("Every database now opens with the new key. Put it in DB_KEY (and your password manager), then restart.")
    print("Backups made before this still need the old key.")


def cmd_db_backup(args):
    """Write consistent, integrity-checked copies (used by scripts/backup.sh). With --all, OUT is a new folder that
    gets the server database and every household's, in the same layout as data/; otherwise OUT is one file: the
    household's (--household, or the only one) or, with --server, the server's. Prints "ok" last when all are sound."""
    import households
    if args.all:
        out = Path(args.out)
        if out.exists():
            sys.exit(f"{out} already exists")
        (out / "households").mkdir(parents=True)
        results = [db.backup_to(args.env, out / db.server_path(args.env).name, "server")]
        for hid in households.ids(args.env):
            folder = out / "households" / db.folder_name(args.env, hid)
            folder.mkdir()
            results.append(db.backup_to(args.env, folder / f"finances-{args.env}.db", hid))
        bad = [r for r in results if r != "ok"]
        print(f"{len(results)} database(s) copied")
        print(bad[0] if bad else "ok")
        sys.exit(1 if bad else 0)
    result = db.backup_to(args.env, args.out, "server" if args.server else None)
    print(result)
    sys.exit(0 if result == "ok" else 1)


def cmd_households(args):
    """List the install's households (id, name, people, last sync). No money data."""
    import households
    sconn = db.server(args.env)
    try:
        for h in households.all_households(sconn):
            people = households.members(sconn, h["id"])
            print(f"{h['id']:>4}  {h['name']}  ({len(people)} {'person' if len(people) == 1 else 'people'}; "
                  f"last sync {h['last_sync'] or 'never'})")
    finally:
        sconn.close()


def cmd_make_admin(args):
    """Make someone who has signed in an admin (or, with --remove, not one)."""
    import households
    sconn = db.server(args.env)
    try:
        row = sconn.execute("SELECT sub FROM users WHERE lower(email) = lower(?)", (args.email,)).fetchone()
        if not row:
            sys.exit(f"Nobody with {args.email} has signed in yet. They can sign in first, or set ADMIN_EMAILS.")
        try:
            households.set_admin(sconn, row[0], not args.remove)
        except households.HouseholdError as e:
            sys.exit(str(e))
    finally:
        sconn.close()
    print(f"{args.email} is {'no longer' if args.remove else 'now'} an admin.")


def cmd_rotate_key(args):
    """Re-encrypt stored bank tokens with the first key in TOKEN_ENCRYPTION_KEY (see .env.example)."""
    import audit
    done, bad = secretstore.rotate_tokens(args.env)
    print(f"Re-encrypted {done} bank token(s) with the newest key." + (f" {bad} could not be read with any listed key and were left unchanged." if bad else ""))
    if bad:
        print("Keep the old key in TOKEN_ENCRYPTION_KEY (after the new one, comma-separated) until this reports 0.")
    elif done:
        print("You can now remove the old key from TOKEN_ENCRYPTION_KEY and restart.")
    audit.record(args.env, "key_rotated", detail=f"{done} token(s) re-encrypted, {bad} unreadable", background=False)
    sys.exit(1 if bad else 0)


def cmd_signout_all(args):
    """End every signed-in web session (or one person's): everyone must sign in again."""
    import websessions
    import audit
    n = websessions.end_all(args.env, args.email)
    import apitokens
    conn = db.server(args.env)
    try:
        n += apitokens.revoke_all(conn, email=args.email)
    finally:
        conn.close()
    print(f"Ended {n} session(s)" + (f" for {args.email}" if args.email else "") + ".")
    audit.record(args.env, "signed_out_everyone", args.email, detail=f"{n} session(s) ended from the server",
                 alert=(f"{branding.APP_NAME}: everyone signed out", f"All {branding.APP_NAME} sign-ins{' for ' + args.email if args.email else ''} "
                        "were ended from the server.", "default", "lock"), background=False)


class UnlinkError(Exception):
    """A bank couldn't be removed; the message is for the person."""


def unlink_item(env: str, item_id: str, email: str | None = None, ip: str = "", force: bool = False,
                background: bool = True) -> str:
    """Remove one bank from the current household: a Plaid bank is disconnected at Plaid first (so Plaid stops
    counting it), then its accounts and transactions are deleted. Returns the bank's name. If Plaid can't be told,
    nothing is removed (UnlinkError), unless force (deleting a whole household): then it's logged and removed anyway."""
    import audit
    conn = db.connect(env)
    try:
        item = conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone()
    finally:
        conn.close()
    if not item:
        raise UnlinkError("That bank is no longer here.")
    name = item["institution_name"] or "Bank"
    plaid = not item_id.startswith("manual-")
    token = secretstore.get_token(env, item_id) if plaid else None
    if token:
        problem = None
        try:
            remove_item(make_client(env), token)
        except SystemExit:
            problem = "Plaid isn't set up on this server any more, so it can't be told to stop. Add Plaid's keys again first."
        except ApiException as e:
            if plaid_error(e).get("error_code") not in ("ITEM_NOT_FOUND", "INVALID_ACCESS_TOKEN"):   # already gone at Plaid
                problem = "Plaid didn't confirm the disconnection; try again in a moment."
        except Exception:
            problem = "Couldn't reach Plaid; try again in a moment."
        if problem and not force:
            raise UnlinkError(problem)
        if problem:
            print(f"[plaid] removing {item_id}: {problem}", flush=True)
        secretstore.delete_token(env, item_id)
    conn = db.connect(env)
    try:
        with conn:
            conn.execute("""DELETE FROM txn_splits WHERE transaction_id IN (SELECT transaction_id FROM transactions
                            WHERE account_id IN (SELECT account_id FROM accounts WHERE item_id = ?))""", (item_id,))
            conn.execute("DELETE FROM account_users WHERE account_id IN (SELECT account_id FROM accounts WHERE item_id = ?)",
                         (item_id,))
            conn.execute("""DELETE FROM transactions WHERE account_id IN
                            (SELECT account_id FROM accounts WHERE item_id = ?)""", (item_id,))
            conn.execute("""DELETE FROM credit_liabilities WHERE account_id IN
                            (SELECT account_id FROM accounts WHERE item_id = ?)""", (item_id,))
            conn.execute("DELETE FROM accounts WHERE item_id = ?", (item_id,))
            conn.execute("DELETE FROM items WHERE item_id = ?", (item_id,))
    finally:
        conn.close()
    what = "disconnected" if plaid else "removed"
    audit.record(env, "bank_removed", email, detail=name, ip=ip, background=background,
                 alert=(f"Bank removed from {branding.APP_NAME}", f"{name} was {what}, with its accounts and transactions.",
                        "high", "bank"))
    return name


def cmd_unlink(args):
    try:
        name = unlink_item(args.env, args.item_id, background=False)
    except UnlinkError as e:
        sys.exit(str(e) if "no longer here" not in str(e) else "Unknown item_id. See `fin.py accounts`.")
    print(f"Unlinked {name}.")


def cmd_demo_seed(args):
    from sources import demo
    conn = db.connect(args.env)
    out = demo.seed(conn)
    conn.close()
    print(f"Demo household ready: {out['accounts']} accounts, {out['rows']} transactions, "
          f"{out['first_date']} to {out['last_date']}.")
    build_dashboard(args.env)


def cmd_import_csv(args):
    from sources import base, csv_import
    text = Path(args.file).read_text(encoding="utf-8-sig", errors="replace")
    conn = db.connect(args.env)
    try:
        headers, rows = csv_import.read(text)
        prof = csv_import.find_profile(conn, headers)
        mapping = prof[1] if prof else csv_import.guess_mapping(headers, rows)
        if not mapping:
            sys.exit("Couldn't tell which column is which. Columns found: " + ", ".join(headers))
        if args.spend_sign:
            mapping.spend_sign = args.spend_sign
        stmt = csv_import.parse(text, mapping, args.institution, args.account, args.type, args.subtype)
        out = base.store(conn, stmt, "csv")
        if args.save_profile:
            csv_import.save_profile(conn, args.save_profile, headers, mapping)
    except base.SourceError as e:
        sys.exit(str(e))
    finally:
        conn.close()
    print(f"{out['account']}: {out['rows']} rows ({out['added']} new, {out['updated']} already there), "
          f"{out['first_date']} to {out['last_date']}.")
    build_dashboard(args.env)


def cmd_import_ofx(args):
    from sources import base, ofx
    text = Path(args.file).read_text(encoding="utf-8", errors="replace")
    conn = db.connect(args.env)
    try:
        for stmt in ofx.parse(text):
            out = base.store(conn, stmt, "ofx")
            print(f"{out['account']}: {out['rows']} rows ({out['added']} new, {out['updated']} already there), "
                  f"{out['first_date']} to {out['last_date']}.")
    except base.SourceError as e:
        sys.exit(str(e))
    finally:
        conn.close()
    build_dashboard(args.env)


def main():
    import autokeys
    autokeys.ensure()   # the same keys the server made for itself (data/keys.json), for syncs and imports from here
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--env", choices=["sandbox", "production"], default="sandbox")
    p.add_argument("--household", type=int, metavar="ID",
                   help="which household to work on (needed when the install has several; `households` lists them)")
    sub = p.add_subparsers(dest="cmd", required=True)
    lk = sub.add_parser("link")
    lk.add_argument("--update", metavar="INSTITUTION",
                    help="repair an existing connection (e.g. --update 'American Express') instead of adding one")
    lk.set_defaults(fn=cmd_link)
    sub.add_parser("sandbox-seed").set_defaults(fn=cmd_sandbox_seed)
    sub.add_parser("demo-seed", help="replace any demo data with a made-up household").set_defaults(fn=cmd_demo_seed)
    ic = sub.add_parser("import-csv", help="import a bank's CSV export")
    ic.add_argument("file")
    ic.add_argument("--institution", required=True)
    ic.add_argument("--account", required=True, help="name for the account, e.g. 'Everyday checking'")
    ic.add_argument("--type", default="depository", choices=["depository", "credit", "loan", "investment"])
    ic.add_argument("--subtype", default="checking")
    ic.add_argument("--spend-sign", choices=["negative", "positive"],
                    help="sign of spending in the amount column (default: guessed from the file)")
    ic.add_argument("--save-profile", metavar="NAME", help="remember this column layout for next time")
    ic.set_defaults(fn=cmd_import_csv)
    io_ = sub.add_parser("import-ofx", help="import an OFX or QFX download")
    io_.add_argument("file")
    io_.set_defaults(fn=cmd_import_ofx)
    sub.add_parser("sync").set_defaults(fn=cmd_sync)
    sub.add_parser("accounts").set_defaults(fn=cmd_accounts)
    s = sub.add_parser("summary")
    s.add_argument("--days", type=int, default=30)
    s.set_defaults(fn=cmd_summary)
    sub.add_parser("advisor-pack", help="write the summary the monthly review is given").set_defaults(fn=cmd_advisor_pack)
    sub.add_parser("review", help="write this month's review now, with the server's AI service").set_defaults(fn=cmd_review)
    ex = sub.add_parser("export-for-server", help="package production data + secrets for the container")
    ex.add_argument("--out", required=True)
    ex.set_defaults(fn=cmd_export_for_server)
    d = sub.add_parser("dashboard")
    d.add_argument("--no-open", action="store_true", help="write the file without opening a browser")
    d.set_defaults(fn=cmd_dashboard)
    sub.add_parser("db-key", help="print a new random database encryption key").set_defaults(fn=cmd_db_key)
    sub.add_parser("encrypt-db", help="encrypt the plain database with DB_KEY (stop the app first)").set_defaults(fn=cmd_encrypt_db)
    sub.add_parser("rekey-db", help="change the database key (DB_KEY -> DB_KEY_NEW; stop the app first)").set_defaults(fn=cmd_rekey_db)
    bk = sub.add_parser("db-backup", help="write integrity-checked copies of the databases to OUT")
    bk.add_argument("out")
    bk.add_argument("--all", action="store_true", help="OUT is a new folder for the server database and every household's")
    bk.add_argument("--server", action="store_true", help="copy the server database instead of a household's")
    bk.set_defaults(fn=cmd_db_backup)
    sub.add_parser("households", help="list the households on this install").set_defaults(fn=cmd_households)
    ma = sub.add_parser("make-admin", help="make someone who has signed in an admin")
    ma.add_argument("email")
    ma.add_argument("--remove", action="store_true", help="take admin away instead")
    ma.set_defaults(fn=cmd_make_admin)
    sub.add_parser("rotate-key", help="re-encrypt stored bank tokens with the newest TOKEN_ENCRYPTION_KEY").set_defaults(fn=cmd_rotate_key)
    so = sub.add_parser("signout-all", help="end every signed-in web session (or one person's with --email)")
    so.add_argument("--email")
    so.set_defaults(fn=cmd_signout_all)
    u = sub.add_parser("unlink")
    u.add_argument("item_id")
    u.set_defaults(fn=cmd_unlink)
    args = p.parse_args()
    if args.household is None:
        args.fn(args)
        return
    import households
    if args.household not in households.ids(args.env):
        sys.exit(f"There's no household {args.household} on this install (`fin.py --env {args.env} households`).")
    with db.use_household(args.household):
        args.fn(args)


if __name__ == "__main__":
    main()
